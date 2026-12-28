# A Content Preparation Template that cannot be written, or removed (a disk that is full, a quota, a directory that cannot be written) is answered at M3 with
# a ProblemDetails document and status 500 as the other failures of the AS are, and the state is the one before the operation: the template in use stays,
# one that was never there is not made, and one that cannot be removed is not recorded as destroyed.
# License: 5G-MAG Public License (v1.0)
import asyncio
import logging
import os
import tempfile
import types
import unittest
from unittest import mock

from rt_5gms_as.app import M3_PATH_PREFIX
from rt_5gms_as.context import Context
from rt_5gms_as.exceptions import NoProblemException, ProblemException
from rt_5gms_as.server import M3Server
from rt_5gms_as.templates import TemplateStore

from tests.unit.nginx_rig import CONFIG
from tests.unit.test_certificate_write_failure import disk_full
from tests.unit.test_reload_failure import FakeProxy

OLD = (b'<old/>' * 3, 'text/plain')
NEW = (b'<new template with a body that is longer than the size limit of a failing write/>' * 2, 'application/xml')


def request(path, body=b'', media_type=None):
    async def read():
        return body
    headers = {'content-type': media_type} if media_type else {}
    return types.SimpleNamespace(url=types.SimpleNamespace(path=M3_PATH_PREFIX + path), headers=headers, body=read)


class TemplateHandlers(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        for sub in ('log', 'run', 'temp'):
            os.makedirs(os.path.join(self.dir.name, sub))
        self.config = os.path.join(self.dir.name, 'as.conf')
        with open(self.config, 'w') as fh:
            fh.write(CONFIG.format(d=self.dir.name, port=18082, extra=''))
        self.ctx = Context(self.config)
        self.ctx.setAppLog(logging.getLogger('test'))
        self.proxy = FakeProxy([True])
        self.ctx.setWebProxy(self.proxy)
        self.server = M3Server()
        self.server.setContext(self.ctx)
        self.store = self.ctx.contentPreparationTemplates()

    def outcome(self, call, name, *args, body=b'', media_type=None):
        with self.assertRaises((ProblemException, NoProblemException)) as caught:
            asyncio.run(call(name, *args, request=request('/content-preparation-templates/' + name, body, media_type)))
        return caught.exception

    def create(self, name, template):
        return self.outcome(self.server.create_content_preparation_template, name, template[0], body=template[0], media_type=template[1])

    def replace(self, name, template):
        return self.outcome(self.server.replace_content_preparation_template, name, template[0], body=template[0], media_type=template[1])

    def destroy(self, name):
        return self.outcome(self.server.destroy_content_preparation_template, name)

    def assertProblem(self, problem, instance):
        self.assertEqual(problem.status_code, 500)
        self.assertEqual(problem.object['status'], 500)
        self.assertEqual(problem.object['title'], 'Internal Server Error')
        self.assertIn('Content Preparation Template', problem.object['detail'])
        self.assertEqual(problem.object['instance'], instance)

    def test_a_creation_that_cannot_be_written_is_500_with_a_problem_details_body_and_nothing_is_kept(self):
        with disk_full():
            problem = self.create('t1', NEW)
        self.assertProblem(problem, '/content-preparation-templates/t1')
        self.assertFalse(self.store.have('t1'))
        self.assertFalse(self.store.wasDestroyed('t1'))
        # the identifier is free: the AF can try again
        self.assertEqual(self.create('t1', NEW).status_code, 201)
        self.assertEqual(self.store.get('t1'), NEW)

    def test_a_replacement_that_cannot_be_written_is_500_with_a_problem_details_body_and_the_template_in_use_stays(self):
        self.store.put('t1', *OLD)
        with disk_full():
            problem = self.replace('t1', NEW)
        self.assertProblem(problem, '/content-preparation-templates/t1')
        self.assertEqual(self.store.get('t1'), OLD)
        self.assertEqual(self.proxy.reloads, 0)
        self.assertEqual(self.replace('t1', NEW).status_code, 200)
        self.assertEqual(self.store.get('t1'), NEW)

    def test_a_template_that_the_web_proxy_cannot_use_is_put_back_and_the_answer_is_still_500_when_the_put_back_cannot_be_written(self):
        self.store.put('t1', *OLD)
        self.proxy.results = [False]
        real = self.store.put
        calls = []

        def put(template_id, body, media_type):
            calls.append(body)
            if len(calls) == 2:
                raise OSError(28, 'No space left on device')
            return real(template_id, body, media_type)
        self.store.put = put
        with mock.patch.object(self.ctx, 'isContentPreparationTemplateInUse', return_value=True):
            problem = self.replace('t1', NEW)
        self.assertProblem(problem, '/content-preparation-templates/t1')
        self.assertEqual(calls, [NEW[0], OLD[0]])
        # the web proxy was told to reload again, with the template that is stored
        self.assertEqual(self.proxy.reloads, 2)

    def test_a_template_that_cannot_be_removed_is_500_with_a_problem_details_body_and_is_neither_gone_nor_recorded_as_destroyed(self):
        self.store.put('t1', *OLD)
        with mock.patch('rt_5gms_as.templates.os.remove', side_effect=OSError(13, 'Permission denied')):
            problem = self.destroy('t1')
        self.assertProblem(problem, '/content-preparation-templates/t1')
        self.assertEqual(self.store.get('t1'), OLD)
        self.assertFalse(self.store.wasDestroyed('t1'))
        # also after a restart
        self.assertFalse(TemplateStore(os.path.dirname(self.store._TemplateStore__bodies)).wasDestroyed('t1'))
        self.assertEqual(self.destroy('t1').status_code, 204)
        self.assertEqual(self.destroy('t1').status_code, 410)

    def test_a_destruction_that_cannot_be_recorded_is_500_with_a_problem_details_body_and_the_template_stays(self):
        self.store.put('t1', *OLD)
        # the record of the destroyed identifiers (the identifier cannot be used again, also after a restart) is written before the template is removed
        with disk_full(2):
            problem = self.destroy('t1')
        self.assertProblem(problem, '/content-preparation-templates/t1')
        self.assertEqual(self.store.get('t1'), OLD)
        self.assertFalse(self.store.wasDestroyed('t1'))
        self.assertEqual(self.destroy('t1').status_code, 204)
        self.assertFalse(self.store.have('t1'))
        self.assertTrue(TemplateStore(os.path.dirname(self.store._TemplateStore__bodies)).wasDestroyed('t1'))


if __name__ == '__main__':
    unittest.main()
