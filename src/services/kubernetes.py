import os
import ssl

import urllib3
from kubernetes import client, config, watch
from kubernetes.client.api_client import ApiClient
from kubernetes.client.exceptions import ApiException
from kubernetes.config.config_exception import ConfigException

from utils.unwrap import unwrap

from .events import EventProcessor, EventType


class KubernetesService:
    def __init__(self):
        self._skip_tls_verify = os.getenv("SKIP_TLS_VERIFY", "false").lower() == "true"
        self._disable_x509_strict = (
            os.getenv("DISABLE_X509_STRICT_VERIFICATION", "false").lower() == "true"
        )

        try:
            config.load_incluster_config()
        except ConfigException:
            config.load_kube_config()

        if self._skip_tls_verify:
            configuration = client.Configuration.get_default_copy()
            configuration.verify_ssl = False
            client.Configuration.set_default(configuration)

        self.api = client.NetworkingV1Api(api_client=self.api_client())
        self.service = EventProcessor()

    def api_client(self):
        api_client = ApiClient()

        if not self._skip_tls_verify and self._disable_x509_strict:
            # @see https://github.com/kubernetes-client/python/issues/2394#issuecomment-3460128887
            # Relax strict verification for legacy root CAs on Python 3.13+.
            ctx = ssl.create_default_context()
            ctx.verify_flags &= ~ssl.VERIFY_X509_STRICT

            pool_args = api_client.rest_client.pool_manager.connection_pool_kw.copy()
            pool_args["ssl_context"] = ctx
            api_client.rest_client.pool_manager = urllib3.PoolManager(
                num_pools=4,
                **pool_args,
            )

        return api_client

    def start(self, callback):
        assert callback is not None
        resource_version = None

        while True:
            try:
                if resource_version is None:
                    ingress_list = self.api.list_ingress_for_all_namespaces()
                    modified = self.service.process_k8s_ingress_list(ingress_list.items)
                    callback(self.service.redirects_for_clients(modified))

                    resource_version = unwrap(ingress_list.metadata).resource_version

                w = watch.Watch()
                for event in w.stream(
                    self.api.list_ingress_for_all_namespaces,
                    resource_version=resource_version,
                ):
                    modified = self.service.process_k8s_event(
                        event["object"], EventType(event["type"])
                    )
                    callback(self.service.redirects_for_clients(modified))
            except ApiException as err:
                if err.status == 410:
                    print(
                        "ERROR: The requested resource version is no longer available."
                    )
                    resource_version = None
                else:
                    raise

            except urllib3.exceptions.ProtocolError:
                print("Lost connection to the k8s API server. Reconnecting...")
