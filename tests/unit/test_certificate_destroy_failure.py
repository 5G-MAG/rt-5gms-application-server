# A Server Certificate that cannot be destroyed (the file cannot be removed, or the record of the destroyed identifiers cannot be written) is answered at M3
# with a ProblemDetails document and status 500, as the other failures of the AS are, and the state is the one before the operation: the certificate is still
# there, is not recorded as destroyed (also after a restart) and can be destroyed once the failure is gone.
# License: 5G-MAG Public License (v1.0)
import asyncio
import logging
import os
import tempfile
import unittest
from unittest import mock

from rt_5gms_as.context import Context
from rt_5gms_as.exceptions import NoProblemException, ProblemException
from rt_5gms_as.server import M3Server

from tests.unit.nginx_rig import CONFIG
from tests.unit.test_certificate_write_failure import disk_full
from tests.unit.test_reload_failure import FakeProxy, PEM, request


class DestroyFailure(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        for sub in ('log', 'run', 'temp'):
            os.makedirs(os.path.join(self.dir.name, sub))
        self.config = os.path.join(self.dir.name, 'as.conf')
        with open(self.config, 'w') as fh:
            fh.write(CONFIG.format(d=self.dir.name, port=18083, extra=''))
        self.ctx = Context(self.config)
        self.ctx.setAppLog(logging.getLogger('test'))
        self.ctx.setWebProxy(FakeProxy([True]))
        self.server = M3Server()
        self.server.setContext(self.ctx)
        self.ctx.addCertificate('k1', PEM)

    def destroy(self, name='k1'):
        with self.assertRaises((ProblemException, NoProblemException)) as caught:
            asyncio.run(self.server.destroy_server_certificate(name, request=request('/certificates/' + name)))
        return caught.exception

    def assertProblem(self, problem):
        self.assertEqual(problem.status_code, 500)
        self.assertEqual(problem.object['status'], 500)
        self.assertEqual(problem.object['title'], 'Internal Server Error')
        self.assertIn('Server Certificate', problem.object['detail'])
        self.assertEqual(problem.object['instance'], '/certificates/k1')

    def assertStillThere(self):
        self.assertTrue(self.ctx.haveCertificate('k1'))
        self.assertTrue(os.path.isfile(self.ctx.getCertificateFilename('k1')))
        self.assertEqual(self.ctx.certificateContents('k1'), PEM)
        self.assertFalse(self.ctx.wasCertificateDestroyed('k1'))
        # also for the AS that starts again on the same files
        restarted = Context(self.config)
        self.assertTrue(restarted.haveCertificate('k1'))
        self.assertFalse(restarted.wasCertificateDestroyed('k1'))

    def assertCanBeDestroyed(self):
        self.assertEqual(self.destroy().status_code, 204)
        self.assertFalse(self.ctx.haveCertificate('k1'))
        self.assertTrue(self.ctx.wasCertificateDestroyed('k1'))
        self.assertTrue(Context(self.config).wasCertificateDestroyed('k1'))
        self.assertEqual(self.destroy().status_code, 410)

    def test_a_file_that_cannot_be_removed_is_500_with_a_problem_details_body_and_the_certificate_is_still_there(self):
        with mock.patch('rt_5gms_as.context.os.remove', side_effect=OSError(13, 'Permission denied')):
            problem = self.destroy()
        self.assertProblem(problem)
        self.assertStillThere()
        self.assertCanBeDestroyed()

    def test_a_record_of_the_destroyed_identifiers_that_cannot_be_written_is_500_with_a_problem_details_body_and_the_certificate_is_still_there(self):
        # an identifier that is destroyed cannot be used again, also after a restart: a destruction that cannot be recorded is not done
        with disk_full(2):
            problem = self.destroy()
        self.assertProblem(problem)
        self.assertStillThere()
        self.assertCanBeDestroyed()


if __name__ == '__main__':
    unittest.main()
