# A backslash of a regular expression of a Content Hosting Configuration (the requestPathPattern of a path rewrite rule, the urlPatternFilter of a caching
# configuration) is the backslash of the pattern when it reaches the web proxy: nginx reads the pair \\ in the quoted string of its directive as one backslash,
# so a pattern for the character \ (written \\) was the pattern for the next character instead.
# License: 5G-MAG Public License (v1.0)
import unittest

from tests.unit.as_rig import RealAS
from tests.unit.test_rows_caching import caching, max_age_of, rule as caching_rule


def rewrite(pattern, mapped):
    return {'pathRewriteRules': [{'requestPathPattern': pattern, 'mappedPath': mapped}]}


class Backslash(RealAS):
    def origin_got(self, svc, path, origin_path):
        self.origin.routes[origin_path] = self.origin.answer(200, {'Content-Type': 'application/octet-stream'}, origin_path.encode())
        self.origin.log.clear()
        status = self.m4d(svc, path)[0]
        return status, [entry[1] for entry in self.origin.log]

    def test_a_path_rewrite_rule_for_the_backslash_applies_to_a_path_with_a_backslash_and_not_to_one_with_a_slash(self):
        # the pattern ^/a/b\\/ is /a/b, a backslash and a slash; %5C is the backslash of the request path
        svc = self.provision(dist=rewrite(r'^/a/b\\/', '/c/'))
        self.assertEqual(self.origin_got(svc, 'a/b%5C/seg.m4s', '/media/c/seg.m4s'), (200, ['/media/c/seg.m4s']))
        self.assertEqual(self.origin_got(svc, 'a/b/seg.m4s', '/media/a/b/seg.m4s'), (200, ['/media/a/b/seg.m4s']))

    def test_a_pattern_that_ends_in_a_backslash_and_the_end_anchor_is_accepted_and_the_other_configurations_are_served(self):
        other = self.provision()
        svc = self.provision(dist=rewrite(r'^/a/b\\$', '/c/'))
        self.assertEqual(self.origin_got(svc, 'a/b/seg.m4s', '/media/a/b/seg.m4s'), (200, ['/media/a/b/seg.m4s']))
        self.assertEqual(self.m4d(other, 'seg.m4s')[0], 200)

    def test_a_caching_rule_for_the_backslash_applies_to_a_path_with_a_backslash_and_not_to_one_with_a_slash(self):
        svc = self.provision(dist=caching(caching_rule(r'b\\/', max_age=77)))
        self.origin.routes['/media/a/b\\/seg.m4s'] = self.origin.answer(200, {'Content-Type': 'application/octet-stream'}, b'x')
        self.origin.routes['/media/a/b/seg.m4s'] = self.origin.answer(200, {'Content-Type': 'application/octet-stream'}, b'x')
        self.assertEqual(max_age_of(self.m4d(svc, 'a/b%5C/seg.m4s')[1]), 77)
        self.assertNotEqual(max_age_of(self.m4d(svc, 'a/b/seg.m4s')[1]), 77)


if __name__ == '__main__':
    unittest.main()
