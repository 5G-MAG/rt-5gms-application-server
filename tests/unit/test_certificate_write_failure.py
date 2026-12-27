# A Server Certificate bundle that cannot be written (a disk that is full, a quota) is answered with a ProblemDetails document and status 500, as the other
# failures of the AS at M3 are, and the state is the one before the operation: the bundle in use stays, and a bundle that was never there is not made.
# License: 5G-MAG Public License (v1.0)
import asyncio
import contextlib
import logging
import os
import resource
import tempfile
import unittest

from rt_5gms_as.context import Context
from rt_5gms_as.exceptions import NoProblemException, ProblemException
from rt_5gms_as.server import M3Server

from tests.unit.nginx_rig import CONFIG
from tests.unit.pem_support import HAVE_OPENSSL, certificate_and_key
from tests.unit.test_reload_failure import FakeProxy, request


@contextlib.contextmanager
def disk_full(size=16):
    # a write beyond the size limit of the process fails with EFBIG after the first bytes, as a disk that fills up does (Python ignores SIGXFSZ)
    soft, hard = resource.getrlimit(resource.RLIMIT_FSIZE)
    resource.setrlimit(resource.RLIMIT_FSIZE, (size, hard))
    try:
        yield
    finally:
        resource.setrlimit(resource.RLIMIT_FSIZE, (soft, hard))


@unittest.skipUnless(HAVE_OPENSSL, 'no openssl program')
class WriteFailure(unittest.TestCase):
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
        self.old = ''.join(certificate_and_key(cn='old.example.net'))
        self.new = ''.join(certificate_and_key(cn='new.example.net'))

    def outcome(self, call, name, bundle):
        with self.assertRaises((ProblemException, NoProblemException)) as caught:
            asyncio.run(call(name, bundle, request=request('/certificates/' + name, 'application/x-pem-file')))
        return caught.exception

    def test_a_creation_that_cannot_be_written_is_500_with_a_problem_details_body_and_nothing_is_kept(self):
        with disk_full():
            problem = self.outcome(self.server.create_server_certificate, 'k-new', self.new)
        self.assertEqual(problem.status_code, 500)
        self.assertEqual(problem.object['status'], 500)
        self.assertEqual(problem.object['title'], 'Internal Server Error')
        self.assertIn('Server Certificate', problem.object['detail'])
        self.assertEqual(problem.object['instance'], '/certificates/k-new')
        self.assertFalse(self.ctx.haveCertificate('k-new'))
        self.assertEqual(os.listdir(os.path.join(self.dir.name, 'as', 'certificates')), [])
        # the identifier is free: the AF can try again
        self.assertEqual(self.outcome(self.server.create_server_certificate, 'k-new', self.new).status_code, 201)

    def test_a_replacement_that_cannot_be_written_is_500_with_a_problem_details_body_and_the_bundle_in_use_stays(self):
        self.ctx.addCertificate('k-old', self.old)
        with disk_full():
            problem = self.outcome(self.server.replace_server_certificate, 'k-old', self.new)
        self.assertEqual(problem.status_code, 500)
        self.assertEqual(problem.object['status'], 500)
        self.assertIn('Server Certificate', problem.object['detail'])
        self.assertEqual(self.ctx.certificateContents('k-old'), self.old)
        # the web proxy was not asked to reload for a bundle that was not written
        self.assertEqual(self.proxy.reloads, 0)
        self.assertEqual(self.outcome(self.server.replace_server_certificate, 'k-old', self.new).status_code, 200)
        self.assertEqual(self.ctx.certificateContents('k-old'), self.new)

    def test_a_bundle_that_the_web_proxy_cannot_use_is_put_back_and_the_answer_is_still_500_when_the_put_back_cannot_be_written(self):
        self.ctx.addCertificate('k-old', self.old)
        self.proxy.results = [False]
        real = self.ctx.updateCertificate
        calls = []

        def update(cert_id, contents):
            calls.append(contents)
            if len(calls) == 2:
                raise OSError(28, 'No space left on device')
            return real(cert_id, contents)
        self.ctx.updateCertificate = update
        problem = self.outcome(self.server.replace_server_certificate, 'k-old', self.new)
        self.assertEqual((problem.status_code, problem.object['status']), (500, 500))
        self.assertEqual(calls, [self.new, self.old])


if __name__ == '__main__':
    unittest.main()
