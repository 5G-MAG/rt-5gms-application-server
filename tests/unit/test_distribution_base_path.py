# The path of a distribution baseURL is written as the prefix of a location of the web proxy, which matches it against the request path after it has merged
# the repeated slashes: a path with an empty segment ("/m4d//ps1/") is a location that no request can reach, and the configuration that has it is accepted
# and serves nothing. It is answered with 400 (Context.ValueError). The dot segments of a path are resolved by the type of the baseURL before the check
# ("/m4d/../ps1/" is "/ps1/"), so the location is the one that the resolved URL names; a baseURL that still has them is refused too.
# License: 5G-MAG Public License (v1.0)
import asyncio
import http.client
import logging
import os
import subprocess
import tempfile
import time
import unittest

from rt_5gms_as.context import Context
from rt_5gms_as.exceptions import NoProblemException, ProblemException
from rt_5gms_as.openapi_5g.models.application_server_content_hosting_configuration import ApplicationServerContentHostingConfiguration as CHC
from rt_5gms_as.server import M3Server

from tests.unit.nginx_rig import CONFIG, HAVE_NGINX, OPENRESTY, Origin, Proxy, chc_dict, free_port
from tests.unit.test_conflicting_locations import WritingProxy, chc_at
from tests.unit.test_reload_failure import bare_proxy, request

BASE_URL = 'distributionConfigurations[0].baseURL'


class Paths(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        for sub in ('log', 'run', 'temp'):
            os.makedirs(os.path.join(self.dir.name, sub))
        config = os.path.join(self.dir.name, 'as.conf')
        with open(config, 'w') as fh:
            fh.write(CONFIG.format(d=self.dir.name, port=8080, extra=''))
        self.ctx = Context(config)
        self.ctx.setAppLog(logging.getLogger('test'))

    def refused(self, chc):
        with self.assertRaises(Context.ValueError) as caught:
            self.ctx.addContentHostingConfiguration('c1', chc)
        self.assertEqual(caught.exception.args[1], BASE_URL)
        self.assertFalse(self.ctx.haveContentHostingConfiguration('c1'))

    def test_a_path_with_an_empty_segment_is_refused(self):
        for prefix in ('/m4d//ps1/', '/m4d/ps1//', '//m4d/ps1/', '/m4d///ps1/'):
            with self.subTest(prefix=prefix):
                self.refused(CHC.model_validate(chc_at(prefix)))

    def test_a_path_with_a_dot_segment_that_the_type_of_the_baseurl_did_not_resolve_is_refused(self):
        for prefix in ('/m4d/../ps1/', '/m4d/./ps1/', '/m4d/ps1/..', '/./m4d/ps1/'):
            with self.subTest(prefix=prefix):
                chc = CHC.model_validate(chc_at('/m4d/ps1/'))
                chc.distribution_configurations[0].base_url = 'http://as.example.net' + prefix
                self.refused(chc)

    def test_the_type_of_the_baseurl_resolves_the_dot_segments_and_the_configuration_is_kept_at_the_resolved_path(self):
        for prefix, resolved in (('/m4d/../ps1/', '/ps1/'), ('/m4d/./ps1/', '/m4d/ps1/'), ('/m4d/%2e%2e/ps1/', '/ps1/'), ('/../ps1/', '/ps1/')):
            with self.subTest(prefix=prefix):
                chc = CHC.model_validate(chc_at(prefix))
                self.assertEqual(str(chc.distribution_configurations[0].base_url), 'http://as.example.net' + resolved)
                self.ctx.addContentHostingConfiguration('c1', chc)
                self.ctx.deleteContentHostingConfiguration('c1')
                self.ctx.forgetDestroyedContentHostingConfiguration('c1')

    def test_plain_paths_are_still_accepted(self):
        for index, prefix in enumerate(('/', '/m4d/ps1/', '/m4d/ps1', '/m4d/v1.0/', '/m4d/.hidden/', '/m4d/..x/', '/m4d/a..b/')):
            with self.subTest(prefix=prefix):
                self.ctx.addContentHostingConfiguration('c%d' % index, CHC.model_validate(chc_at(prefix, host='h%d.example.net' % index)))

    def test_a_baseurl_without_a_path_is_the_root(self):
        chc = CHC.model_validate(chc_at(''))
        self.assertEqual(str(chc.distribution_configurations[0].base_url), 'http://as.example.net/')
        self.ctx.addContentHostingConfiguration('c1', chc)

    def test_the_path_of_a_distribution_that_pushes_is_not_the_one_of_a_location(self):
        # the baseURL of a distribution of mode PUSH is the ingest baseURL of the downstream AS (not a location of this web proxy): it is checked by its own rule
        chc = chc_dict(1, ingest={'mode': 'PUSH', 'protocol': 'http://dashif.org/ingest/v1.2/interface-2', 'baseURL': 'http://ingest.example.net/live1/'})
        chc['distributionConfigurations'].append({'distributionId': 'd2', 'mode': 'PUSH', 'baseURL': 'http://downstream.example.net/ingest/'})
        self.ctx.addContentHostingConfiguration('c1', CHC.model_validate(chc))


@unittest.skipUnless(HAVE_NGINX, 'no openresty binary (its mime.types is needed to write the configuration)')
class M3(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        for sub in ('log', 'run', 'temp'):
            os.makedirs(os.path.join(self.dir.name, sub))
        config = os.path.join(self.dir.name, 'as.conf')
        with open(config, 'w') as fh:
            fh.write(CONFIG.format(d=self.dir.name, port=8080, extra=''))
        self.ctx = Context(config)
        self.ctx.setAppLog(logging.getLogger('test'))
        self.ctx.setWebProxy(bare_proxy(WritingProxy, self.ctx))
        self.server = M3Server()
        self.server.setContext(self.ctx)

    def outcome(self, call, name, chc):
        with self.assertRaises((ProblemException, NoProblemException)) as caught:
            asyncio.run(call(name, CHC.model_validate(chc), request=request('/content-hosting-configurations/' + name, 'application/json')))
        return caught.exception.status_code

    def test_the_creation_and_the_replacement_with_an_empty_segment_are_400_and_the_stored_configuration_stays(self):
        self.assertEqual(self.outcome(self.server.create_content_hosting_configuration, 'c1', chc_at('/m4d//ps1/')), 400)
        self.assertFalse(self.ctx.haveContentHostingConfiguration('c1'))
        self.assertEqual(self.outcome(self.server.create_content_hosting_configuration, 'c1', chc_at('/m4d/ps1/')), 201)
        self.assertEqual(self.outcome(self.server.replace_content_hosting_configuration, 'c1', chc_at('/m4d/ps1//')), 400)
        stored, = self.ctx.contentHostingConfigurations()
        self.assertEqual(str(stored.distribution_configurations[0].base_url), 'http://as.example.net/m4d/ps1/')
        # what is stored can still be written as the configuration of the web proxy
        self.assertTrue(asyncio.run(self.ctx.webProxy().writeConfiguration()))


@unittest.skipUnless(HAVE_NGINX, 'no openresty binary')
class WebProxy(unittest.TestCase):
    '''What the web proxy (a real OpenResty) does with the locations, which is the reason for the refusal'''
    def requests_to(self, locations, paths):
        '''The statuses of requests to a server that has a location for each of the given paths, each answering with its own status'''
        with tempfile.TemporaryDirectory() as directory:
            for sub in ('log', 'temp'):
                os.makedirs(os.path.join(directory, sub))
            port = free_port()
            with open(os.path.join(directory, 'nginx.conf'), 'w') as fh:
                fh.write('worker_processes 1;\npid %s/nginx.pid;\nevents {}\nhttp {\n access_log off;\n' % directory)
                fh.write(' server {\n  listen 127.0.0.1:%d;\n' % port)
                for status, location in locations:
                    fh.write('  location %s { return %d; }\n' % (location, status))
                fh.write(' }\n}\n')
            process = subprocess.Popen([OPENRESTY, '-p', directory + '/', '-e', os.path.join(directory, 'log', 'error.log'), '-c', os.path.join(directory, 'nginx.conf'),
                                        '-g', 'daemon off;'], stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
            try:
                deadline = time.time() + 10
                while True:
                    self.assertIsNone(process.poll(), process.stdout.read().decode() if process.poll() is not None else '')
                    try:
                        http.client.HTTPConnection('127.0.0.1', port, timeout=1).connect()
                        break
                    except OSError:
                        self.assertLess(time.time(), deadline, 'nginx did not listen')
                        time.sleep(0.05)
                statuses = {}
                for path in paths:
                    connection = http.client.HTTPConnection('127.0.0.1', port, timeout=5)
                    connection.request('GET', path)
                    statuses[path] = connection.getresponse().status
                    connection.close()
                return statuses
            finally:
                process.terminate()
                process.wait(5)
                process.stdout.close()

    def test_a_location_with_an_empty_segment_is_reached_by_no_request_path(self):
        # the request path is merged ("/m4d//ps1/x" is looked up as "/m4d/ps1/x"), so the location that was written with the empty segment never matches
        statuses = self.requests_to([(204, '/m4d//ps1/'), (404, '/')], ['/m4d//ps1/seg.m4s', '/m4d/ps1/seg.m4s'])
        self.assertEqual(statuses, {'/m4d//ps1/seg.m4s': 404, '/m4d/ps1/seg.m4s': 404})

    def test_a_location_of_plain_segments_is_reached(self):
        statuses = self.requests_to([(204, '/m4d/ps1/'), (404, '/')], ['/m4d/ps1/seg.m4s', '/m4d//ps1/seg.m4s'])
        self.assertEqual(statuses, {'/m4d/ps1/seg.m4s': 204, '/m4d//ps1/seg.m4s': 204})

    def serve(self, prefix, requests):
        origin = Origin()
        self.addCleanup(origin.stop)
        origin.routes = {'/media/seg.m4s': origin.answer(200, {}, b'segment')}
        proxy = Proxy({'c1': chc_dict(origin.port, prefix=prefix)})
        self.addCleanup(proxy.stop)
        return {path: proxy.get('as.example.net', path)[0] for path in requests}

    def test_a_distribution_whose_baseurl_has_dot_segments_is_served_at_the_resolved_path(self):
        self.assertEqual(self.serve('/m4d/../ps1/', ['/ps1/seg.m4s', '/m4d/ps1/seg.m4s']), {'/ps1/seg.m4s': 200, '/m4d/ps1/seg.m4s': 404})
        self.assertEqual(self.serve('/m4d/./ps1/', ['/m4d/ps1/seg.m4s']), {'/m4d/ps1/seg.m4s': 200})

    def test_a_distribution_of_plain_segments_is_served_where_the_baseurl_says(self):
        self.assertEqual(self.serve('/m4d/ps1/', ['/m4d/ps1/seg.m4s']), {'/m4d/ps1/seg.m4s': 200})


if __name__ == '__main__':
    unittest.main()
