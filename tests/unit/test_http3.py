# Tests of the HTTP/3 endpoints of the AS at reference point M4 (TS 26.512 V19.3.0 clause 6.2.1.2): offered for the service locations that have a certificate
# when the option http3 is set and the web proxy has the module for it. The proxy is not started: what the AS writes for it is read.
# License: 5G-MAG Public License (v1.0)
import asyncio
import logging
import os
import tempfile
import unittest
from unittest import mock

from rt_5gms_as.context import Context
from rt_5gms_as.openapi_5g.models.application_server_content_hosting_configuration import ApplicationServerContentHostingConfiguration as CHC
from rt_5gms_as.proxies.openresty import OpenRestyServerConfig, OpenRestyWebProxy

from tests.unit.nginx_rig import CONFIG, chc_dict
from tests.unit.test_reload_failure import PEM, bare_proxy

NGINX_WITH_QUIC = 'nginx version: openresty/1.27.1.1\nconfigure arguments: --with-http_ssl_module --with-http_v3_module --with-threads'
NGINX_WITHOUT_QUIC = 'nginx version: openresty/1.27.1.1\nconfigure arguments: --with-http_ssl_module --with-threads'


class Http3(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)

    def context(self, option=''):
        config = os.path.join(self.dir.name, 'as.conf')
        with open(config, 'w') as fh:
            fh.write(CONFIG.format(d=self.dir.name, port=18080, extra=option))
        ctx = Context(config)
        ctx.setAppLog(logging.getLogger('test'))
        ctx.addCertificate('cert1', PEM)
        return ctx

    def server_text(self, ctx, certificate=True, http3=True):
        server = OpenRestyServerConfig(ctx, {'as.example.net'}, False, ctx.getCertificateFilename('cert1') if certificate else None)
        server.http3 = http3
        return asyncio.run(server.config(0))

    def test_a_service_location_with_a_certificate_has_quic_listeners_and_advertises_them_3b3c79d43a79(self):
        # clause 6.2.1.2: "Implementations of the 5GMS AS should expose HTTP/3 [60] endpoints at reference point M4."
        text = self.server_text(self.context())
        self.assertIn('listen 443 quic;', text)
        self.assertIn('listen [::]:443 quic;', text)
        self.assertIn('add_header Alt-Svc \'h3=":443"; ma=86400\' always;', text)
        # the TCP listeners stay
        self.assertIn('listen 443 ssl;', text)

    def test_without_the_option_or_a_certificate_nothing_changes_3b3c79d43a79(self):
        ctx = self.context()
        self.assertNotIn('quic', self.server_text(ctx, http3=False))
        self.assertNotIn('Alt-Svc', self.server_text(ctx, http3=False))
        # QUIC needs TLS: a service location by http has no endpoint
        self.assertNotIn('quic', self.server_text(ctx, certificate=False))

    def option(self, value):
        return self.context('http3 = %s\n' % value)

    def test_the_option_and_the_module_make_the_endpoints_3b3c79d43a79(self):
        for option, build, expected in (('true', NGINX_WITH_QUIC, True), ('true', NGINX_WITHOUT_QUIC, False), ('true', None, False),
                                        ('false', NGINX_WITH_QUIC, False)):
            with self.subTest(option=option, module=build is not None and 'v3' in build):
                proxy = bare_proxy(OpenRestyWebProxy, self.option(option))
                with mock.patch.object(OpenRestyWebProxy, '_nginxBuildOptions', return_value=build):
                    self.assertEqual(proxy._http3Enabled(), expected)

    def test_it_is_off_by_default_3b3c79d43a79(self):
        proxy = bare_proxy(OpenRestyWebProxy, self.context())
        with mock.patch.object(OpenRestyWebProxy, '_nginxBuildOptions', return_value=NGINX_WITH_QUIC):
            self.assertFalse(proxy._http3Enabled())

    def test_the_written_configuration_has_the_endpoints_of_the_servers_with_a_certificate_3b3c79d43a79(self):
        ctx = self.option('true')
        chc = chc_dict(1, dist={'certificateId': 'cert1'})
        ctx.addContentHostingConfiguration('c1', CHC.model_validate(chc))
        real = os.path.isfile
        for build, expected in ((NGINX_WITH_QUIC, True), (NGINX_WITHOUT_QUIC, False)):
            with self.subTest(module=expected), mock.patch('os.path.isfile', side_effect=lambda name: True if name.endswith('mime.types') else real(name)), \
                    mock.patch.object(OpenRestyWebProxy, '_nginxBuildOptions', return_value=build):
                self.assertTrue(asyncio.run(bare_proxy(OpenRestyWebProxy, ctx).writeConfiguration()))
                with open(os.path.join(self.dir.name, 'nginx.conf')) as fh:
                    self.assertEqual('listen 443 quic;' in fh.read(), expected)


if __name__ == '__main__':
    unittest.main()
