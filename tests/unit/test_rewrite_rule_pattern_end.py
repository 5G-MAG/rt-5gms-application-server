# The end of a requestPathPattern of a path rewrite rule (TS 26.510 table 8.8.3.1-1): a dollar sign that is a character of the path (an escaped one) is
# not the end anchor of the pattern.
# License: 5G-MAG Public License (v1.0)
import unittest

from tests.unit.as_rig import RealAS, problem_of
from tests.unit import test_push_rewrite_rules as push


def rule(pattern, mapped):
    return {'requestPathPattern': pattern, 'mappedPath': mapped}


class PatternEnd(RealAS):
    def served(self, svc, path, origin_path):
        '''The request at M4d for the path is answered with what the origin has at origin_path'''
        self.origin.routes[origin_path] = self.origin.answer(200, {'Content-Type': 'application/octet-stream'}, origin_path.encode())
        self.origin.log.clear()
        status, _, body = self.m4d(svc, path)
        self.assertEqual((status, body), (200, origin_path.encode()), 'the origin got %s' % [entry[1] for entry in self.origin.log])

    def test_a_pattern_that_ends_in_an_escaped_dollar_matches_a_dollar_sign_of_the_path_and_the_rule_is_applied(self):
        other = self.provision()
        for pattern, mapped, request, origin_path in (
                (r'^/a/b\$', '/x/', 'a/b$c/seg.m4s', '/media/x/c/seg.m4s'),
                (r'/b\$', '/x', 'a/b$/seg.m4s', '/media/a/x/seg.m4s'),
                (r'^/a/(b)\$', '/x/', 'a/b$c/seg.m4s', '/media/x/c/seg.m4s'),
                (r'^/a/[$]\$', '/x/', 'a/$$c/seg.m4s', '/media/x/c/seg.m4s')):
            with self.subTest(pattern=pattern):
                svc = self.provision(dist={'pathRewriteRules': [rule(pattern, mapped)]})
                self.served(svc, request, origin_path)
                # the configurations that were there are served as before
                self.assertEqual(self.m4d(other, 'seg.m4s')[0], 200)

    def test_a_rule_that_the_web_proxy_cannot_compile_is_not_kept_and_the_other_configurations_are_served(self):
        # the pattern is a regular expression that Python reads and the web proxy does not (a lookbehind of no fixed length): the Content Hosting
        # Configuration is refused with 400 (test_rewrite_rule_pcre.py), is not created, and the web proxy keeps the configuration that it had
        other = self.provision()
        bad = self.provision(expect=400, dist={'pathRewriteRules': [rule('(?<=a+)b/', '/x/')]})
        problem_of(self, bad.response, 400)
        self.assertEqual(self.server.m3.get('/content-hosting-configurations/' + bad.id + '/active').status_code, 404)
        self.assertEqual(self.m4d(other, 'seg.m4s')[0], 200)
        self.assertEqual(self.m4d(self.provision(), 'seg.m4s')[0], 200)


@unittest.skipIf(push.RESTY is None, 'the resty command of OpenResty is not available')
class PatternEndOfPush(unittest.TestCase):
    # the rules of a distribution that is fed by push-based ingest are the same rules, applied by the Lua of the ingest endpoint
    map = push.MapPath.map

    def test_a_pattern_that_ends_in_an_escaped_dollar_is_applied_to_the_path_of_an_object_that_is_pushed(self):
        rules = push.rules_of('/live1/', (r'^/v\$', '/w/'), (r'/q\$', '/r'))
        self.assertEqual(self.map(rules, '/live1/v$x/seg.cmfv', '/live1/a/q$/seg.cmfv'), ['w/x/seg.cmfv', 'a/r/seg.cmfv'])


if __name__ == '__main__':
    unittest.main()
