# A percent-encoded character in the path of a distribution baseURL: the web proxy matches a location against the decoded request path, so the path is
# decoded where it becomes the location (as the path of a push ingest baseURL and of an egest baseURL are), and the decoded path is the one that is checked
# for what a web proxy configuration could take for syntax, for an empty or a dot segment and for a conflict with the location of another distribution.
# License: 5G-MAG Public License (v1.0)
import logging
import os
import tempfile
import time
import unittest

from rt_5gms_as.context import Context
from rt_5gms_as.openapi_5g.models.application_server_content_hosting_configuration import ApplicationServerContentHostingConfiguration as CHC

from tests.unit.nginx_rig import CONFIG, HAVE_NGINX, Origin, Proxy, chc_dict
from tests.unit.test_conflicting_locations import chc_at
from tests.unit.test_push_ingest import IF2, INGEST, M4D, push_chc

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

    def refused(self, prefix, name='c1', host='as.example.net'):
        with self.assertRaises(Context.ValueError) as caught:
            self.ctx.addContentHostingConfiguration(name, CHC.model_validate(chc_at(prefix, host=host)))
        self.assertEqual(caught.exception.args[1], BASE_URL)
        self.assertFalse(self.ctx.haveContentHostingConfiguration(name))

    def test_a_percent_encoded_character_that_decodes_to_a_plain_one_is_accepted(self):
        for index, prefix in enumerate(('/m4d/a%7Eb/', '/m4d/%41/', '/m4d/a%2Db%2E/', '/m4d/a%3Ab/', '/m4d/a%40b/', '/m4d/a%2bb/', '/m4d/a%3db%2Cc/')):
            with self.subTest(prefix=prefix):
                self.ctx.addContentHostingConfiguration('c%d' % index, CHC.model_validate(chc_at(prefix, host='h%d.example.net' % index)))

    def test_a_percent_encoded_character_that_decodes_to_one_that_a_web_proxy_configuration_could_take_for_syntax_is_refused(self):
        # a quotation mark, a semicolon, a dollar sign, braces, a space, a backslash, a line end, a percent sign, a hash, a question mark, an angle bracket, a vertical bar
        for encoded in ('%22', '%3B', '%24', '%7B', '%7D', '%20', '%5C', '%0A', '%0D', '%25', '%23', '%3F', '%3C', '%7C', '%27', '%21', '%00'):
            with self.subTest(encoded=encoded):
                self.refused('/m4d/a%sb/' % encoded)

    def test_a_percent_sign_that_is_not_followed_by_two_hexadecimal_digits_is_refused(self):
        for prefix in ('/m4d/a%zzb/', '/m4d/a%/', '/m4d/a%7/'):
            with self.subTest(prefix=prefix):
                self.refused(prefix)

    def test_an_encoded_slash_makes_the_empty_and_dot_segments_of_the_decoded_path(self):
        # the web proxy looks at the decoded path: "%2F%2F" is an empty segment, "%2F.%2F" and "%2F..%2F" are dot segments of it
        for prefix in ('/m4d%2F%2Fps1/', '/m4d/ps1%2F%2F', '/m4d%2F.%2Fps1/', '/m4d%2F..%2Fps1/', '/m4d/ps1%2F..'):
            with self.subTest(prefix=prefix):
                self.refused(prefix)

    def test_a_distribution_at_an_encoded_path_conflicts_with_one_at_the_decoded_path(self):
        # one location of the web proxy serves both
        self.ctx.addContentHostingConfiguration('c1', CHC.model_validate(chc_at('/m4d/a%7Eb/')))
        for prefix in ('/m4d/a~b/', '/m4d/a%7eb/', '/m4d/%61%7Eb/', '/m4d/a%7Eb'):
            with self.subTest(prefix=prefix), self.assertRaises(Context.ConflictError):
                self.ctx.addContentHostingConfiguration('c2', CHC.model_validate(chc_at(prefix)))
        self.assertFalse(self.ctx.haveContentHostingConfiguration('c2'))
        # another host name does not
        self.ctx.addContentHostingConfiguration('c3', CHC.model_validate(chc_at('/m4d/a~b/', host='other.example.net')))


@unittest.skipUnless(HAVE_NGINX, 'no openresty binary')
class Served(unittest.TestCase):
    def pull(self, prefix, requests, dist=None, origin_routes=None):
        '''The statuses of the requests to a web proxy with a distribution at the prefix that pulls from an origin, and the paths that the origin got'''
        origin = Origin()
        self.addCleanup(origin.stop)
        origin.routes = origin_routes or {'/media/seg.m4s': origin.answer(200, {}, b'segment')}
        proxy = Proxy({'c1': chc_dict(origin.port, prefix=prefix, dist=dist)})
        self.addCleanup(proxy.stop)
        return {path: proxy.get('as.example.net', path)[0] for path in requests}, [entry[1] for entry in origin.log]

    def test_a_distribution_at_an_encoded_path_is_served_for_the_encoded_and_for_the_decoded_request_path(self):
        statuses, got = self.pull('/m4d/a%7Eb/', ['/m4d/a~b/seg.m4s', '/m4d/a%7Eb/seg.m4s', '/m4d/a%7eb/seg.m4s'])
        self.assertEqual(statuses, {'/m4d/a~b/seg.m4s': 200, '/m4d/a%7Eb/seg.m4s': 200, '/m4d/a%7eb/seg.m4s': 200})
        self.assertEqual(set(got), {'/media/seg.m4s'})

    def test_a_pattern_that_starts_with_a_caret_is_relative_to_the_decoded_location(self):
        statuses, got = self.pull('/m4d/a%7Eb/', ['/m4d/a~b/v1/seg.m4s', '/m4d/a%7Eb/v1/seg.m4s'],
                                  dist={'pathRewriteRules': [{'requestPathPattern': '^/v1/', 'mappedPath': '/'}]})
        self.assertEqual(statuses, {'/m4d/a~b/v1/seg.m4s': 200, '/m4d/a%7Eb/v1/seg.m4s': 200})
        self.assertEqual(set(got), {'/media/seg.m4s'})

    def test_a_pattern_that_does_not_start_with_a_caret_is_applied_after_the_decoded_location(self):
        statuses, got = self.pull('/m4d/a%7Eb/', ['/m4d/a~b/v1/seg.m4s'], dist={'pathRewriteRules': [{'requestPathPattern': 'v1/', 'mappedPath': ''}]})
        self.assertEqual(statuses, {'/m4d/a~b/v1/seg.m4s': 200})
        self.assertEqual(got, ['/media/seg.m4s'])

    def test_an_object_that_is_pushed_is_distributed_at_the_encoded_path(self):
        proxy = Proxy({'c1': push_chc(IF2, dist={'baseURL': 'http://%s/m4d/a%%7Eb/' % M4D})})
        self.addCleanup(proxy.stop)
        self.assertEqual(proxy.send('PUT', INGEST, '/live1/asset/seg1.cmfv', b'one')[0], 200)
        deadline = time.time() + 5
        for path in ('/m4d/a~b/asset/seg1.cmfv', '/m4d/a%7Eb/asset/seg1.cmfv'):
            with self.subTest(path=path):
                self.assertEqual(proxy.get(M4D, path)[2], b'one')


if __name__ == '__main__':
    unittest.main()
