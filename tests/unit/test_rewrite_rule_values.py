# Tests of the values of the path rewrite rules of a Content Hosting Configuration (TS 26.510.0 table 8.8.3.1-1), which the web proxy configuration
# writes between quotation marks as the pattern and the replacement of a rewrite directive: what could change the structure of the configuration, or make
# the web proxy refuse it, is answered with 400 (Context.ValueError) and not written.
# License: 5G-MAG Public License (v1.0)
import asyncio
import os
import tempfile
import unittest

from rt_5gms_as.context import Context
from rt_5gms_as.openapi_5g.models.application_server_content_hosting_configuration import ApplicationServerContentHostingConfiguration as CHC
from tests.unit.nginx_rig import HAVE_NGINX, Origin, Proxy, chc_dict
from tests.unit.test_context import CONFIG, new_context


def with_rule(pattern, mapped):
    return CHC.model_validate(chc_dict(1, dist={'pathRewriteRules': [{'requestPathPattern': pattern, 'mappedPath': mapped}]}))


class Values(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        config = os.path.join(self.dir.name, 'as.conf')
        with open(config, 'w') as fh:
            fh.write(CONFIG.format(d=self.dir.name))
        self.ctx = new_context(config)

    def refused(self, pattern, mapped):
        with self.assertRaises(Context.ValueError) as caught:
            self.ctx.addContentHostingConfiguration('c1', with_rule(pattern, mapped))
        self.assertTrue(caught.exception.args[1].startswith('distributionConfigurations.pathRewriteRules'), caught.exception.args)
        self.assertFalse(self.ctx.haveContentHostingConfiguration('c1'))

    def test_a_quotation_mark_or_a_line_end_in_the_mapped_path_would_end_the_string_of_the_directive(self):
        for mapped in ('/b"; add_header X-Injected yes; rewrite "^/never" "/x', '/b"', '/b\n/c', '/b\r/c'):
            with self.subTest(mapped=mapped):
                self.refused('^/a/', mapped)

    def test_a_quotation_mark_or_a_line_end_in_the_request_path_pattern_is_refused(self):
        for pattern in ('^/a"; return 200 "x', '^/a\n', '^/a\r', '^/a\\'):
            with self.subTest(pattern=pattern):
                self.refused(pattern, '/b/')

    def test_a_request_path_pattern_that_is_empty_or_is_not_a_regular_expression_is_refused(self):
        for pattern in ('', '^/a(', '[a-'):
            with self.subTest(pattern=pattern):
                self.refused(pattern, '/b/')

    def test_a_dollar_sign_that_does_not_refer_to_a_group_of_the_pattern_is_refused(self):
        # nginx reads a dollar sign followed by a name as a variable: it refuses the configuration for a name that does not exist, and for one that does
        # (such as $http_host or $arg_x) the path that is requested from the origin would depend on the request
        for mapped in ('/b/$http_host/', '/b/$nonexistent/', '/b/${x}', '/b/$0', '/b/$'):
            with self.subTest(mapped=mapped):
                self.refused('^/a/', mapped)

    def test_a_rule_of_plain_values_and_a_reference_to_a_group_are_accepted(self):
        for pattern, mapped in (('^/a/', '/b/'), ('^/a/(.*)/', '/b/$1/'), ('seg/', '1/'), ('.*/a/$', '/first/')):
            with self.subTest(pattern=pattern, mapped=mapped):
                self.ctx.addContentHostingConfiguration('c1', with_rule(pattern, mapped))
                self.ctx.deleteContentHostingConfiguration('c1')
                self.ctx.forgetDestroyedContentHostingConfiguration('c1')

    def test_a_distribution_that_pushes_has_its_rules_checked_too(self):
        chc = chc_dict(1, ingest={'mode': 'PUSH', 'protocol': 'http://dashif.org/ingest/v1.2/interface-2', 'baseURL': 'http://ingest.example.net/live1/'})
        distribution = {'distributionId': 'd2', 'mode': 'PUSH', 'baseURL': 'http://downstream.example.net/ingest/',
                        'pathRewriteRules': [{'requestPathPattern': '^/a/', 'mappedPath': '/b"; x'}]}
        chc['distributionConfigurations'].append(distribution)
        with self.assertRaises(Context.ValueError) as caught:
            self.ctx.addContentHostingConfiguration('c1', CHC.model_validate(chc))
        self.assertTrue(caught.exception.args[1].startswith('distributionConfigurations.pathRewriteRules'), caught.exception.args)


@unittest.skipUnless(HAVE_NGINX, 'no openresty binary')
class Served(unittest.TestCase):
    def test_a_rule_with_a_reference_to_a_group_maps_the_request_path_for_the_origin(self):
        origin = Origin()
        self.addCleanup(origin.stop)
        origin.routes = {'/media/video/a/seg.m4s': origin.answer(200, {}, b'segment')}
        proxy = Proxy({'c1': chc_dict(origin.port, dist={'pathRewriteRules': [{'requestPathPattern': '^/v1/(.*)/$', 'mappedPath': '/video/$1/'}]})})
        self.addCleanup(proxy.stop)
        self.assertEqual(proxy.get('as.example.net', '/m4d/ps1/v1/a/seg.m4s')[0], 200)


if __name__ == '__main__':
    unittest.main()
