# A regular expression that ends in two backslashes ends in the character \ (an escaped backslash), which is a regular expression of ECMA-262 (the format of the
# requestPathPattern of a path rewrite rule and of the urlPatternFilter of a caching configuration, TS 26.510 table 8.8.3.1-1): it is accepted, applied to a path
# that ends in a backslash, and not refused as one that ends in a backslash that would escape the closing quotation mark of the directive. One backslash (or three)
# at the end escapes nothing and is not a regular expression.
# License: 5G-MAG Public License (v1.0)
import unittest

from tests.unit.as_rig import RealAS, problem_of
from tests.unit.test_rows_caching import caching, max_age_of, rule as caching_rule


def rewrite(pattern, mapped):
    return {'pathRewriteRules': [{'requestPathPattern': pattern, 'mappedPath': mapped}]}


class TrailingBackslash(RealAS):
    def origin_got(self, svc, path, origin_path):
        self.origin.routes[origin_path] = self.origin.answer(200, {'Content-Type': 'application/octet-stream'}, origin_path.encode())
        self.origin.log.clear()
        status = self.m4d(svc, path)[0]
        return status, [entry[1] for entry in self.origin.log]

    def test_a_path_rewrite_rule_for_a_path_that_ends_in_a_backslash_is_accepted_and_applied(self):
        # ^/a/b\\ is /a/b and a backslash; %5C is the backslash of the request path, the rule gives the leaf and the slash before it back
        svc = self.provision(dist=rewrite(r'^/a/b\\', '/c'))
        self.assertEqual(self.origin_got(svc, 'a/b%5C/seg.m4s', '/media/c/seg.m4s'), (200, ['/media/c/seg.m4s']))
        self.assertEqual(self.origin_got(svc, 'a/b/seg.m4s', '/media/a/b/seg.m4s'), (200, ['/media/a/b/seg.m4s']))
        svc = self.provision(dist=rewrite(r'^/a/b\\\\', '/c'))
        self.assertEqual(self.origin_got(svc, 'a/b%5C%5C/seg.m4s', '/media/c/seg.m4s'), (200, ['/media/c/seg.m4s']))

    def test_a_caching_rule_for_a_path_that_ends_in_a_backslash_is_accepted_and_applied(self):
        svc = self.provision(dist=caching(caching_rule(r'b\\', max_age=77)))
        self.origin.routes['/media/a/b\\/seg.m4s'] = self.origin.answer(200, {'Content-Type': 'application/octet-stream'}, b'x')
        self.origin.routes['/media/a/b/seg.m4s'] = self.origin.answer(200, {'Content-Type': 'application/octet-stream'}, b'x')
        self.assertEqual(max_age_of(self.m4d(svc, 'a/b%5C/seg.m4s')[1]), 77)
        self.assertNotEqual(max_age_of(self.m4d(svc, 'a/b/seg.m4s')[1]), 77)

    def test_a_url_signature_for_a_path_that_ends_in_a_backslash_is_accepted(self):
        signature = {'urlPattern': r'.*\\', 'tokenName': 'tok', 'passphraseName': 'pp', 'passphrase': 'secret1', 'tokenExpiryName': 'exp', 'useIPAddress': False}
        self.provision(dist={'urlSignature': signature})

    def test_one_backslash_or_three_at_the_end_of_a_pattern_are_still_refused_with_400(self):
        signature = {'tokenName': 'tok', 'passphraseName': 'pp', 'passphrase': 'secret1', 'tokenExpiryName': 'exp', 'useIPAddress': False}
        for pattern in ('^/a/b\\', '^/a/b\\\\\\'):
            with self.subTest(pattern=pattern):
                problem_of(self, self.provision(expect=400, dist=rewrite(pattern, '/c')).response, 400)
                problem_of(self, self.provision(expect=400, dist=caching(caching_rule(pattern, max_age=77))).response, 400)
                problem_of(self, self.provision(expect=400, dist={'urlSignature': dict(signature, urlPattern=pattern)}).response, 400)


if __name__ == '__main__':
    unittest.main()
