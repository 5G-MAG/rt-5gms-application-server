# The requestPathPattern of a path rewrite rule (TS 26.510 table 8.8.3.1-1: a regular expression) is read by the web proxy with the regular expression library
# that it was built with, which is not the library that reads it first: a pattern that the web proxy cannot compile is answered with 400 at M3 and not written,
# and no longer with a 500 after the web proxy was seen to keep its old configuration.
# License: 5G-MAG Public License (v1.0)
import time
import unittest

from tests.unit.as_rig import RealAS, problem_of

# written as Python reads them (the regex module accepts every one), refused by the web proxy: an escape of Python only (\u, \N{}), a flag of Python only,
# a lookbehind of no fixed length, a range with a class as one end and a quantifier above the limit of the library
REFUSED = (r'\u0041/', r'\N{LATIN SMALL LETTER A}/', r'(?V1)a/', r'(?u)a/', r'\mfoo\M/', r'(?<=a+)b/', r'[\d-x]/', r'a{65536}/', r'^/a/(?<=b*)c/')
# read by both
ACCEPTED = (r'^/a/(?P<n>b)/', r'a++b/', r'\p{L}/', r'a(?i)b/', r'(?i)a/', r'^/v1/([a-z]+)/')


def rule(pattern):
    return {'pathRewriteRules': [{'requestPathPattern': pattern, 'mappedPath': '/x/'}]}


class PatternTheWebProxyCannotCompile(RealAS):
    def test_a_pattern_that_the_web_proxy_cannot_compile_is_refused_with_400_and_not_created_and_the_other_configurations_are_served(self):
        other = self.provision()
        for pattern in REFUSED:
            with self.subTest(pattern=pattern):
                started = time.time()
                bad = self.provision(expect=400, dist=rule(pattern))
                document = problem_of(self, bad.response, 400)
                self.assertEqual([p['param'] for p in document['invalidParams']], ['/distributionConfigurations/0/pathRewriteRules/0/requestPathPattern'], document)
                self.assertLess(time.time() - started, 3, 'the answer waited for the web proxy to reload')
                self.assertEqual(self.server.m3.get('/content-hosting-configurations/' + bad.id + '/active').status_code, 404)
                self.assertEqual(self.m4d(other, 'seg.m4s')[0], 200)

    def test_a_pattern_that_the_web_proxy_compiles_is_accepted(self):
        for pattern in ACCEPTED:
            with self.subTest(pattern=pattern):
                svc = self.provision(dist=rule(pattern))
                self.assertEqual(self.m4d(svc, 'seg.m4s')[0], 200)


if __name__ == '__main__':
    unittest.main()
