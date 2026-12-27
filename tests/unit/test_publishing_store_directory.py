# Tests that the store of a contribution by push exists when the web proxy starts: nginx makes the temporary directory below it (one level, no parents), so
# the AS makes the store, whether the egest is by pull or by push (TS 26.512 V19.3.0 clauses 10.4.2, 8.5 and 8.6). Found by running the rig tests on
# a real OpenResty. The web proxy is not started here: what the AS leaves on disk for it is read.
# License: 5G-MAG Public License (v1.0)
import asyncio
import logging
import os
import tempfile
import unittest
from unittest import mock

from rt_5gms_as.context import Context
from rt_5gms_as.openapi_5g.models.application_server_content_publishing_configuration import ApplicationServerContentPublishingConfiguration as CPC
from rt_5gms_as.proxies.openresty import OpenRestyWebProxy
from rt_5gms_as.utils import encode_resource_id

from tests.unit.nginx_rig import CONFIG
from tests.unit.test_content_publishing import cpc_dict
from tests.unit.test_reload_failure import bare_proxy

IF1 = 'http://dashif.org/ingest/v1.2/interface-1'
BUILD = 'nginx version: openresty/1.27.1.1\nconfigure arguments: --with-http_ssl_module --with-threads'


class PublishingStoreDirectory(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        config = os.path.join(self.dir.name, 'as.conf')
        with open(config, 'w') as fh:
            fh.write(CONFIG.format(d=self.dir.name, port=18080, extra=''))
        self.ctx = Context(config)
        self.ctx.setAppLog(logging.getLogger('test'))

    def store_after_writing(self, **changes):
        self.ctx.addContentPublishingConfiguration('p1', CPC.model_validate(cpc_dict(**changes)))
        proxy = bare_proxy(OpenRestyWebProxy, self.ctx)
        real = os.path.isfile
        with mock.patch('os.path.isfile', side_effect=lambda name: True if name.endswith('mime.types') else real(name)), \
                mock.patch.object(OpenRestyWebProxy, '_nginxBuildOptions', return_value=BUILD):
            self.assertTrue(asyncio.run(proxy.writeConfiguration()))
        return os.path.join(self.ctx.publishingDir(), encode_resource_id('p1'))

    def test_the_store_of_a_contribution_by_push_exists_when_the_egest_is_by_pull(self):
        self.assertTrue(os.path.isdir(self.store_after_writing()))

    def test_the_store_of_a_contribution_by_push_exists_when_the_egest_is_by_push(self):
        store = self.store_after_writing(egestConfiguration={'mode': 'PUSH', 'protocol': IF1, 'baseURL': 'http://127.0.0.1:9/ap/up1/'})
        self.assertTrue(os.path.isdir(store))


if __name__ == '__main__':
    unittest.main()
