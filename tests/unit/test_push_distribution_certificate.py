# Tests of the certificate of a distribution configuration of mode PUSH (TS 26.510 V19.2.0 table 8.8.3.1-1, certificateId): this AS presents it as a client
# certificate to the downstream AS, to whose ingest baseURL (http or https) it pushes every object. The proxy is not started: what the AS gives the web proxy
# to realise is read from the configuration it writes.
# License: 5G-MAG Public License (v1.0)
import asyncio
import json
import logging
import os
import tempfile
import unittest
from unittest import mock

from rt_5gms_as.context import Context
from rt_5gms_as.openapi_5g.models.application_server_content_hosting_configuration import ApplicationServerContentHostingConfiguration as CHC
from rt_5gms_as.proxies.openresty import OpenRestyWebProxy

from tests.unit.nginx_rig import CONFIG, chc_dict
from tests.unit.test_reload_failure import PEM, bare_proxy

IF1 = 'http://dashif.org/ingest/v1.2/interface-1'


class PushDistributionCertificate(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        config = os.path.join(self.dir.name, 'as.conf')
        with open(config, 'w') as fh:
            fh.write(CONFIG.format(d=self.dir.name, port=18080, extra=''))
        self.ctx = Context(config)
        self.ctx.setAppLog(logging.getLogger('test'))
        self.ctx.addCertificate('cert1', PEM)

    def add(self, name='c1', **distribution):
        chc = chc_dict(1, ingest={'mode': 'PUSH', 'protocol': IF1, 'baseURL': 'http://ingest.example.net/live1/'})
        chc['distributionConfigurations'].append(dict({'distributionId': 'to-down', 'mode': 'PUSH', 'baseURL': 'http://down.example.net/in/'}, **distribution))
        return self.ctx.addContentHostingConfiguration(name, CHC.model_validate(chc))

    def written(self):
        '''The distributions that the ingest endpoint of the written configuration has'''
        real = os.path.isfile
        with mock.patch('os.path.isfile', side_effect=lambda name: True if name.endswith('mime.types') else real(name)):
            self.assertTrue(asyncio.run(bare_proxy(OpenRestyWebProxy, self.ctx).writeConfiguration()))
        with open(os.path.join(self.dir.name, 'nginx.conf')) as fh:
            text = fh.read()
        start = text.index('pushingest.cfg("c1:/live1/", [==[') + len('pushingest.cfg("c1:/live1/", [==[')
        return text, json.loads(text[start:text.index(']==]', start)])['distributions']

    def test_a_distribution_of_mode_push_to_an_https_ingest_base_url_is_accepted_a8e53626bba9(self):
        # table 8.8.3.1-1 certificateId: "In the case of push-based content distribution to a downstream Media AS (content distribution mode is set to PUSH),
        # the referenced certificate shall be presented as a client certificate to the downstream Media AS at reference point M10."
        self.add(baseURL='https://down.example.net/in/', certificateId='cert1')
        self.assertTrue(self.ctx.haveContentHostingConfiguration('c1'))

    def test_the_certificate_file_goes_to_the_push_distribution_that_names_it_a8e53626bba9(self):
        self.add(baseURL='https://down.example.net/in/', certificateId='cert1')
        text, distributions = self.written()
        certificate = self.ctx.getCertificateFilename('cert1')
        pushed = [d for d in distributions if 'url' in d]
        self.assertEqual(pushed, [{'url': 'https://down.example.net/in/', 'rules': [], 'cert': certificate}])
        # it is a client certificate: this AS does not serve any host with it for a distribution of mode PUSH
        self.assertNotIn('ssl_certificate', text)
        self.assertNotIn('listen 443', text)

    def test_without_a_certificate_the_push_distribution_has_none_a8e53626bba9(self):
        self.add(baseURL='https://down.example.net/in/')
        self.assertEqual([d for d in self.written()[1] if 'url' in d], [{'url': 'https://down.example.net/in/', 'rules': []}])

    def test_a_certificate_of_a_push_distribution_by_http_is_not_used_a8e53626bba9(self):
        # no TLS: nothing is presented
        self.add(baseURL='http://down.example.net/in/', certificateId='cert1')
        self.assertEqual([d for d in self.written()[1] if 'url' in d], [{'url': 'http://down.example.net/in/', 'rules': []}])

    def test_a_certificate_that_is_not_there_is_400_a8e53626bba9(self):
        with self.assertRaises(Context.ValueError):
            self.add(baseURL='https://down.example.net/in/', certificateId='nothere')

    def test_a_certificate_that_a_push_distribution_uses_is_not_destroyed_a8e53626bba9(self):
        self.add(baseURL='https://down.example.net/in/', certificateId='cert1')
        with self.assertRaises(Context.ConfigError):
            self.ctx.deleteCertificate('cert1')

    def test_a_scheme_that_is_not_http_or_https_is_400(self):
        with self.assertRaises(Context.ValueError):
            self.add(baseURL='ftp://down.example.net/in/')


if __name__ == '__main__':
    unittest.main()
