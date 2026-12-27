# The PEM bundle of a Server Certificate (TS 26.512 clauses 4.5.2.3 and 4.5.2.5: "a PEM-formatted X.509 certificate bundle that includes the private key") has to
# be one that the web proxy can use: the certificate (the first one is the one that is presented), a private key that belongs to it and that is not encrypted.
# The structural check let through a bundle of blocks that only look like a certificate and a key, or a key of another certificate, and the web proxy refused
# it at the reload, which was answered with 500 (and for a creation, which does not reload, the bundle was kept and refused at a later reload).
# License: 5G-MAG Public License (v1.0)
import asyncio
import logging
import os
import subprocess
import tempfile
import unittest

from rt_5gms_as.context import Context
from rt_5gms_as.exceptions import NoProblemException, ProblemException
from rt_5gms_as.proxies.openresty import OpenRestyWebProxy
from rt_5gms_as.server import M3Server

from tests.unit.nginx_rig import CONFIG, HAVE_NGINX, OPENRESTY, chc_dict, free_port
from tests.unit.pem_support import HAVE_OPENSSL, certificate_and_key
from tests.unit.test_reload_failure import FakeProxy, PEM, request
from rt_5gms_as.openapi_5g.models.application_server_content_hosting_configuration import ApplicationServerContentHostingConfiguration as CHC


@unittest.skipUnless(HAVE_OPENSSL, 'no openssl program')
class Bundle(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        for sub in ('log', 'run', 'temp'):
            os.makedirs(os.path.join(self.dir.name, sub))
        config = os.path.join(self.dir.name, 'as.conf')
        with open(config, 'w') as fh:
            fh.write(CONFIG.format(d=self.dir.name, port=18081, extra=''))
        self.ctx = Context(config)
        self.ctx.setAppLog(logging.getLogger('test'))
        self.proxy = FakeProxy([True])
        self.ctx.setWebProxy(self.proxy)
        self.server = M3Server()
        self.server.setContext(self.ctx)

    def outcome(self, call, *args, **kwargs):
        with self.assertRaises((ProblemException, NoProblemException)) as caught:
            asyncio.run(call(*args, **kwargs))
        return caught.exception

    def create(self, name, bundle):
        return self.outcome(self.server.create_server_certificate, name, bundle, request=request('/certificates/' + name, 'application/x-pem-file'))

    def replace(self, name, bundle):
        return self.outcome(self.server.replace_server_certificate, name, bundle, request=request('/certificates/' + name, 'application/x-pem-file'))

    def refused(self, bundle):
        '''The status of the creation and of the replacement of a bundle (the replacement of a certificate that exists), and that nothing is kept'''
        created = self.create('k-new', bundle)
        self.assertFalse(self.ctx.haveCertificate('k-new'))
        self.assertFalse(self.ctx.wasCertificateDestroyed('k-new'))
        self.ctx.addCertificate('k-old', self.good())
        replaced = self.replace('k-old', bundle)
        self.assertEqual(self.ctx.certificateContents('k-old'), self.good())
        self.assertEqual(self.proxy.reloads, 0)
        self.assertEqual([created.status_code, replaced.status_code], [400, 400])
        return created

    def good(self):
        cert, key = certificate_and_key()
        return cert + key

    def test_a_certificate_with_its_own_key_is_accepted_whatever_the_kind_of_key(self):
        for kind in ('prime256v1', 'secp384r1', 'rsa', 'ed25519'):
            with self.subTest(kind=kind):
                cert, key = certificate_and_key(kind)
                self.assertEqual(self.create('k-' + kind, cert + key).status_code, 201)
                # the key can come first
                self.assertEqual(self.create('k2-' + kind, key + cert).status_code, 201)
                self.assertEqual(self.replace('k2-' + kind, cert + key).status_code, 200)

    def test_a_chain_is_accepted_when_the_key_is_the_one_of_the_first_certificate(self):
        cert, key = certificate_and_key()
        ca, _ = certificate_and_key('secp384r1', cn='ca.example.net')
        self.assertEqual(self.create('k1', cert + ca + key).status_code, 201)

    def test_a_key_of_another_certificate_is_refused_with_400(self):
        cert, _ = certificate_and_key()
        _, other_key = certificate_and_key('secp384r1')
        problem = self.refused(cert + other_key)
        self.assertEqual(problem.invalid_params[0]['param'], 'body')
        self.assertIn('private key', problem.invalid_params[0]['reason'])

    def test_a_key_of_the_second_certificate_only_is_refused_because_the_first_is_the_one_that_is_presented(self):
        cert, _ = certificate_and_key()
        ca, ca_key = certificate_and_key('secp384r1', cn='ca.example.net')
        self.refused(cert + ca + ca_key)

    def test_blocks_that_only_look_like_a_certificate_and_a_key_are_refused_with_400(self):
        # the structural check of before: a block of base64 whose first octet is 0x30 passed for either
        self.refused(PEM)

    def test_a_certificate_that_is_cut_short_is_refused_with_400(self):
        cert, key = certificate_and_key()
        lines = cert.splitlines()
        self.refused('\n'.join(lines[:2] + lines[-1:]) + '\n' + key)

    def test_a_key_that_is_cut_short_is_refused_with_400(self):
        cert, key = certificate_and_key()
        lines = key.splitlines()
        self.refused(cert + '\n'.join(lines[:2] + lines[-1:]) + '\n')

    def test_a_key_that_is_encrypted_is_refused_with_400(self):
        # the web proxy has no passphrase for it
        cert, key = certificate_and_key(passphrase='secret')
        self.assertIn('ENCRYPTED PRIVATE KEY', key)
        problem = self.refused(cert + key)
        self.assertIn('encrypted', problem.invalid_params[0]['reason'])

    def test_a_bundle_without_the_key_or_without_the_certificate_is_still_refused_with_400(self):
        cert, key = certificate_and_key()
        self.refused(cert)
        self.refused(key)
        self.refused('not a PEM bundle')

    def test_the_text_between_the_blocks_does_not_matter(self):
        cert, key = certificate_and_key()
        self.assertEqual(self.create('k1', 'subject=CN = as\n' + cert + '\nsome text\n' + key).status_code, 201)


@unittest.skipUnless(HAVE_OPENSSL and HAVE_NGINX, 'no openssl program or openresty binary')
class WebProxyAgrees(unittest.TestCase):
    '''What the check accepts is what the web proxy can use, and what it refuses is what the web proxy refuses at the reload (nginx -t reads the files)'''
    def nginx_test(self, bundle):
        with tempfile.TemporaryDirectory() as directory:
            for sub in ('log', 'run', 'temp'):
                os.makedirs(os.path.join(directory, sub))
            config = os.path.join(directory, 'as.conf')
            with open(config, 'w') as fh:
                fh.write(CONFIG.format(d=directory, port=free_port(), extra='https_port = %d' % free_port()))
            ctx = Context(config)
            ctx.setAppLog(logging.getLogger('test'))
            ctx.addCertificate('k1', bundle)
            ctx.addContentHostingConfiguration('c1', CHC.model_validate(chc_dict(1, dist={'certificateId': 'k1'})))
            asyncio.run(OpenRestyWebProxy(ctx).writeConfiguration())
            done = subprocess.run([OPENRESTY, '-t', '-p', directory + '/', '-e', os.path.join(directory, 'log', 'test.log'), '-c', os.path.join(directory, 'nginx.conf')],
                                  capture_output=True, text=True)
            return done.returncode, done.stderr

    def accepted_by_the_check(self, bundle):
        with tempfile.TemporaryDirectory() as directory:
            config = os.path.join(directory, 'as.conf')
            with open(config, 'w') as fh:
                fh.write(CONFIG.format(d=directory, port=18083, extra=''))
            ctx = Context(config)
            ctx.setAppLog(logging.getLogger('test'))
            ctx.setWebProxy(FakeProxy([True]))
            server = M3Server()
            server.setContext(ctx)
            with self.assertRaises((ProblemException, NoProblemException)) as caught:
                asyncio.run(server.create_server_certificate('k1', bundle, request=request('/certificates/k1', 'application/x-pem-file')))
            return caught.exception.status_code == 201

    def test_the_check_and_the_web_proxy_agree(self):
        cert, key = certificate_and_key()
        _, other_key = certificate_and_key('secp384r1')
        ca, ca_key = certificate_and_key('secp384r1', cn='ca.example.net')
        for name, bundle, usable in (('own key', cert + key, True), ('key first', key + cert, True), ('chain', cert + ca + key, True),
                                     ('another key', cert + other_key, False), ('chain with the key of the second', cert + ca + ca_key, False),
                                     ('looks like one', PEM, False)):
            with self.subTest(bundle=name):
                code, output = self.nginx_test(bundle)
                self.assertEqual(code == 0, usable, output)
                self.assertEqual(self.accepted_by_the_check(bundle), usable)


if __name__ == '__main__':
    unittest.main()
