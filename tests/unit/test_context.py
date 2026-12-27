# Unit tests of the Context of the 5GMS Application Server: the identifiers of destroyed resources.
# License: 5G-MAG Public License (v1.0)
import contextlib
import logging
import os
import resource
import tempfile
import unittest

from rt_5gms_as.context import Context
from rt_5gms_as.openapi_5g.models.application_server_content_hosting_configuration import ApplicationServerContentHostingConfiguration as CHC

CONFIG = '''[DEFAULT]
log_dir = {d}/log
run_dir = {d}/run
[5gms_as]
cache_dir = {d}/as/cache
docroot = {d}/as/docroots
certificates_cache = {d}/as/certificates
m3_listen = 127.0.0.1
m3_port = 7777
'''

def chc(external_service_id='com.example.t', session='provisioning-session-x'):
    # TS 26.512 V19.3.0 clause 9.4.3: the Content Hosting Configuration of TS 26.510 clause 8.8.3.1 with externalServiceId
    return CHC.model_validate({
        'name': 'test', 'externalServiceId': external_service_id,
        'ingestConfiguration': {'mode': 'PULL', 'protocol': 'urn:3gpp:5gms:content-protocol:http-pull', 'baseURL': 'http://origin.example.net/media/'},
        'distributionConfigurations': [{'distributionId': 'd1', 'canonicalDomainName': 'as.example.net',
                                        'baseURL': 'http://as.example.net/m4d/%s/' % session,
                                        'entryPoint': {'relativePath': 'manifest.mpd', 'contentType': 'application/dash+xml'}}]})

def new_context(config):
    ctx = Context(config)
    ctx.setAppLog(logging.getLogger('test'))
    return ctx

class DestroyedIdentifiers(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.config = os.path.join(self.dir.name, 'as.conf')
        with open(self.config, 'w') as fh:
            fh.write(CONFIG.format(d=self.dir.name))

    def tearDown(self):
        self.dir.cleanup()

    def test_destroyed_configuration_is_remembered_after_a_restart(self):
        # clause 4.5.4.6: "Any subsequent attempt to recreate a Content Hosting Configuration resource with the same resource identifier shall fail"
        ctx = new_context(self.config)
        ctx.addContentHostingConfiguration('chc-1', chc())
        self.assertTrue(ctx.haveContentHostingConfiguration('chc-1'))
        self.assertFalse(ctx.wasContentHostingConfigurationDestroyed('chc-1'))
        self.assertTrue(ctx.deleteContentHostingConfiguration('chc-1'))
        self.assertTrue(ctx.wasContentHostingConfigurationDestroyed('chc-1'))
        restarted = new_context(self.config)
        self.assertFalse(restarted.haveContentHostingConfiguration('chc-1'))
        self.assertTrue(restarted.wasContentHostingConfigurationDestroyed('chc-1'))
        self.assertFalse(restarted.wasContentHostingConfigurationDestroyed('chc-2'))

    def test_rolled_back_creation_leaves_no_trace(self):
        ctx = new_context(self.config)
        ctx.addContentHostingConfiguration('chc-1', chc())
        ctx.deleteContentHostingConfiguration('chc-1')
        ctx.forgetDestroyedContentHostingConfiguration('chc-1')
        self.assertFalse(new_context(self.config).wasContentHostingConfigurationDestroyed('chc-1'))

    def test_file_is_private_and_a_broken_file_stops_the_start(self):
        ctx = new_context(self.config)
        ctx.addContentHostingConfiguration('chc-1', chc())
        ctx.deleteContentHostingConfiguration('chc-1')
        name = os.path.join(self.dir.name, 'as', 'destroyed-resources.json')
        self.assertTrue(os.path.isfile(name))
        self.assertEqual(os.stat(name).st_mode & 0o777, 0o600)
        with open(name, 'w') as fh:
            fh.write('{broken')
        with self.assertRaises(Context.ConfigError):
            Context(self.config)

class CertificateFile(unittest.TestCase):
    def test_the_bundle_with_the_private_key_can_be_read_by_its_owner_only(self):
        # TS 26.512 V19.3.0 clause 4.5.2.3: the bundle includes the private key; the file is private whatever the umask or an earlier mode was
        with tempfile.TemporaryDirectory() as d:
            config = os.path.join(d, 'as.conf')
            with open(config, 'w') as fh:
                fh.write(CONFIG.format(d=d))
            ctx = new_context(config)
            old_umask = os.umask(0o002)
            try:
                ctx.addCertificate('cert-1', 'bundle')
                name = ctx.getCertificateFilename('cert-1')
                self.assertEqual(os.stat(name).st_mode & 0o777, 0o600)
                os.chmod(name, 0o664)
                self.assertTrue(ctx.updateCertificate('cert-1', 'other bundle'))
                self.assertEqual(os.stat(name).st_mode & 0o777, 0o600)
            finally:
                os.umask(old_umask)


class CertificateWrite(unittest.TestCase):
    '''A bundle that cannot be written to the end (a disk that is full, a quota) leaves the bundle that is in use as it was'''
    OLD = 'old bundle, with a private key that the web proxy uses at its next reload\n' * 4
    NEW = 'new bundle, which is longer than the file size limit that a failing write has\n' * 4

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        config = os.path.join(self.dir.name, 'as.conf')
        with open(config, 'w') as fh:
            fh.write(CONFIG.format(d=self.dir.name))
        self.config = config
        self.ctx = new_context(config)
        self.directory = os.path.join(self.dir.name, 'as', 'certificates')

    @staticmethod
    @contextlib.contextmanager
    def disk_full(size=16):
        # a write beyond the size limit of the process fails with EFBIG after the first bytes, as a disk that fills up does (Python ignores SIGXFSZ)
        soft, hard = resource.getrlimit(resource.RLIMIT_FSIZE)
        resource.setrlimit(resource.RLIMIT_FSIZE, (size, hard))
        try:
            yield
        finally:
            resource.setrlimit(resource.RLIMIT_FSIZE, (soft, hard))

    def test_a_replacement_that_cannot_be_written_leaves_the_bundle_in_use(self):
        self.ctx.addCertificate('cert-1', self.OLD)
        with self.disk_full():
            with self.assertRaises(OSError):
                self.ctx.updateCertificate('cert-1', self.NEW)
        self.assertEqual(self.ctx.certificateContents('cert-1'), self.OLD)
        self.assertEqual(new_context(self.config).certificateContents('cert-1'), self.OLD)
        self.assertEqual(os.listdir(self.directory), ['cert-1'])

    def test_a_creation_that_cannot_be_written_leaves_no_certificate_and_no_file(self):
        with self.disk_full():
            with self.assertRaises(OSError):
                self.ctx.addCertificate('cert-1', self.NEW)
        self.assertFalse(self.ctx.haveCertificate('cert-1'))
        self.assertEqual(os.listdir(self.directory), [])
        self.assertEqual(list(new_context(self.config).getCertificateIds()), [])

    def test_a_file_that_a_stopped_write_left_is_not_a_certificate(self):
        # the name of a resource identifier never starts with a dot (encode_resource_id)
        self.ctx.addCertificate('cert-1', self.OLD)
        with open(os.path.join(self.directory, '.tmp-cert-1'), 'w') as fh:
            fh.write('half of a bundle')
        self.assertEqual(list(new_context(self.config).getCertificateIds()), ['cert-1'])

    def test_the_replacement_is_written_with_the_mode_of_the_private_key_and_no_file_is_left(self):
        self.ctx.addCertificate('cert-1', self.OLD)
        self.assertTrue(self.ctx.updateCertificate('cert-1', self.NEW))
        self.assertEqual(self.ctx.certificateContents('cert-1'), self.NEW)
        self.assertEqual(os.listdir(self.directory), ['cert-1'])
        self.assertEqual(os.stat(os.path.join(self.directory, 'cert-1')).st_mode & 0o777, 0o600)


if __name__ == '__main__':
    unittest.main()
