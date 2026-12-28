# A Content Hosting Configuration whose destruction cannot be recorded (the record of the destroyed identifiers cannot be written) is answered at M3 with a
# ProblemDetails document and status 500, as the other failures of the AS are, and the state is the one before the operation: the configuration is still there and is
# served, its identifier is not recorded as destroyed (also after a restart), and it can be destroyed once the failure is gone.
# License: 5G-MAG Public License (v1.0)
import asyncio
import logging
import os
import tempfile
import unittest

from rt_5gms_as.context import Context
from rt_5gms_as.exceptions import NoProblemException, ProblemException
from rt_5gms_as.openapi_5g.models.application_server_content_hosting_configuration import ApplicationServerContentHostingConfiguration as CHC
from rt_5gms_as.server import M3Server

from tests.unit.nginx_rig import CONFIG, chc_dict
from tests.unit.test_certificate_write_failure import disk_full
from tests.unit.test_reload_failure import FakeProxy, request

PATH = '/content-hosting-configurations/c1'
DELIVERY = {'d1': {'state': 'PROVISIONED'}}


class DestroyFailure(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        for sub in ('log', 'run', 'temp'):
            os.makedirs(os.path.join(self.dir.name, sub))
        self.config = os.path.join(self.dir.name, 'as.conf')
        with open(self.config, 'w') as fh:
            fh.write(CONFIG.format(d=self.dir.name, port=18084, extra=''))
        self.ctx = Context(self.config)
        self.ctx.setAppLog(logging.getLogger('test'))
        self.proxy = FakeProxy([True])
        self.ctx.setWebProxy(self.proxy)
        self.server = M3Server()
        self.server.setContext(self.ctx)
        self.ctx.addContentHostingConfiguration('c1', CHC.model_validate(chc_dict(1)))
        self.ctx.setMbsDelivery('c1', DELIVERY)

    def destroy(self):
        with self.assertRaises((ProblemException, NoProblemException)) as caught:
            asyncio.run(self.server.destroy_content_hosting_configuration('c1', request=request('/content-hosting-configurations/c1')))
        return caught.exception

    def test_a_record_of_the_destroyed_identifiers_that_cannot_be_written_is_500_with_a_problem_details_body_and_the_configuration_is_still_there(self):
        # an identifier that is destroyed cannot be used again, also after a restart: a destruction that cannot be recorded is not done
        with disk_full(2):
            problem = self.destroy()
        self.assertEqual(problem.status_code, 500)
        self.assertEqual(problem.object['status'], 500)
        self.assertEqual(problem.object['title'], 'Internal Server Error')
        self.assertIn('Content Hosting Configuration', problem.object['detail'])
        self.assertEqual(problem.object['instance'], PATH)
        # the state is the one before the operation
        self.assertTrue(self.ctx.haveContentHostingConfiguration('c1'))
        self.assertFalse(self.ctx.wasContentHostingConfigurationDestroyed('c1'))
        self.assertEqual(self.ctx.mbsDelivery('c1'), DELIVERY)
        self.assertFalse(Context(self.config).wasContentHostingConfigurationDestroyed('c1'))
        self.assertEqual(self.proxy.reloads, 0)
        # and the destruction is done once the failure is gone
        self.assertEqual(self.destroy().status_code, 204)
        self.assertFalse(self.ctx.haveContentHostingConfiguration('c1'))
        self.assertTrue(self.ctx.wasContentHostingConfigurationDestroyed('c1'))
        self.assertTrue(Context(self.config).wasContentHostingConfigurationDestroyed('c1'))
        self.assertEqual(self.destroy().status_code, 410)

    def test_a_configuration_that_is_taken_back_after_the_web_proxy_could_not_realise_it_is_removed_without_a_record_also_when_no_record_can_be_written(self):
        # the rollback of a creation leaves no trace (the identifier can be used again): it records nothing, so a record that cannot be written does not stop it
        with disk_full(2):
            self.assertTrue(self.ctx.deleteContentHostingConfiguration('c1', record=False))
        self.assertFalse(self.ctx.haveContentHostingConfiguration('c1'))
        self.assertFalse(self.ctx.wasContentHostingConfigurationDestroyed('c1'))
        self.assertFalse(Context(self.config).wasContentHostingConfigurationDestroyed('c1'))


if __name__ == '__main__':
    unittest.main()
