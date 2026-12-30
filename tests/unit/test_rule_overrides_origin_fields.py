# Tests, through the whole AS (M3 provisioning, the real OpenResty at M4d, HTTP requests of a Media Player, a mock origin), that the caching rule of a distribution
# configuration overrides the fields of the origin response that nginx would use to decide on its own whether and for how long the response is kept: Cache-Control,
# Expires, X-Accel-Expires and Set-Cookie. TS 26.510 table 8.8.3.1-1 says that the directives of the rule are applied "potentially overwriting any origin caching
# directives", and TS 26.512 clause 7.6.4.2 that a resource is "To be cached for maxAge seconds by the 5GMSd AS" when noCache is false.
# License: 5G-MAG Public License (v1.0)
import unittest

from tests.unit.as_rig import RealAS

OVERRIDES = {
    'cache-control': {'Cache-Control': 'no-store, no-cache, private, max-age=0'},
    'expires': {'Expires': 'Thu, 01 Jan 1970 00:00:01 GMT'},
    'x-accel-expires': {'X-Accel-Expires': '0'},
    'set-cookie': {'Set-Cookie': 'session=abc; Path=/'},
}


class RuleOverridesOrigin(RealAS):
    def setUp(self):
        super().setUp()
        for name, fields in OVERRIDES.items():
            self.origin.routes['/media/%s.m4s' % name] = self.origin.answer(200, dict({'Content-Type': 'video/mp4'}, **fields), b'body of ' + name.encode())

    def test_an_origin_field_that_says_not_to_keep_the_resource_does_not_keep_it_out_of_the_cache_of_a_rule_that_says_to_keep_it(self):
        svc = self.provision(dist={'cachingConfigurations': [{'urlPatternFilter': '.*', 'cachingDirectives': {'noCache': False, 'maxAge': 60}}]})
        for name in OVERRIDES:
            with self.subTest(name):
                self.origin.log.clear()
                for round_ in range(2):
                    status, headers, body = self.m4d(svc, name + '.m4s')
                    self.assertEqual((status, body), (200, b'body of ' + name.encode()))
                    # the origin fields of the cache are not passed on, the rule signals its own time-to-live
                    self.assertTrue(headers['cache-control'].startswith('max-age='), headers)
                    self.assertNotIn('set-cookie', headers)
                    self.assertNotIn('x-accel-expires', headers)
                    self.assertNotIn('expires', headers)
                self.assertEqual(len(self.origin.log), 1, 'asked %d times' % len(self.origin.log))


if __name__ == '__main__':
    unittest.main()
