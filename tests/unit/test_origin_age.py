# Tests, through the whole AS (M3 provisioning, the real OpenResty at M4d, HTTP requests of a Media Player, a mock origin), of the Age header field of the origin when the
# caching rule of a distribution configuration signals the time-to-live: TS 26.512 clause 7.6.4.2 and the caching directives of TS 26.510 table 8.8.3.1-1.
# The Age of an origin counts from the time that its own cache stored the resource; the time-to-live that the AS signals counts from the ingest by the AS, so a client
# that reads both takes the age of the origin off a time-to-live that does not include it.
# License: 5G-MAG Public License (v1.0)
import time
import unittest

from tests.unit.as_rig import RealAS


def freshness_left(headers):
    '''What a client computes from the response (RFC 9111 clause 4.2): the max-age minus the Age field, None without a max-age'''
    cache_control = headers.get('cache-control', '')
    for directive in (d.strip() for d in cache_control.split(',')):
        if directive.startswith('max-age='):
            return int(directive[len('max-age='):]) - int(headers.get('age', '0'))
    return None


class OriginAge(RealAS):
    def setUp(self):
        super().setUp()
        self.origin.routes['/media/aged.m4s'] = self.origin.answer(200, {'Content-Type': 'video/mp4', 'Age': '30', 'Cache-Control': 'max-age=100'}, b'aged')
        self.origin.routes['/media/aged-missing.m4s'] = self.origin.answer(404, {'Content-Type': 'text/plain', 'Age': '30', 'Cache-Control': 'max-age=100'}, b'none')

    def test_the_age_of_the_origin_is_not_passed_on_with_the_time_to_live_that_the_caching_rule_signals(self):
        # 7.6.4.2: "The maxAge value applies relative to the time when a transport resource was ingested by the 5GMSd AS" and "may be signalled by the 5GMSd AS at reference
        # point M4d service locations using the Expires HTTP response header or the HTTP Cache-Control directives max-age or s-maxage"
        svc = self.provision(dist={'cachingConfigurations': [{'urlPatternFilter': '.*', 'cachingDirectives': {'noCache': False, 'maxAge': 60}}]})
        for label in ('ingest', 'from the cache'):
            with self.subTest(label):
                status, headers, body = self.m4d(svc, 'aged.m4s')
                self.assertEqual((status, body), (200, b'aged'))
                self.assertNotIn('age', headers)
                # the client has the whole time that the rule signals, up to the seconds that have passed since the ingest
                self.assertGreaterEqual(freshness_left(headers), 55)
                self.assertLessEqual(freshness_left(headers), 60)
        self.assertEqual(len(self.origin.log), 1)

    def test_the_age_of_the_origin_goes_with_the_caching_directives_of_the_origin_that_a_rule_overwrites(self):
        # table 8.8.3.1-1 (cachingDirectives): "potentially overwriting any origin caching directives provided by the Media Application Provider when that resource is ingested
        # at reference point M2 or M10"; the Age of the origin belongs to the directives that are overwritten, also by a rule that says noCache or has no maxAge
        for rule in ({'noCache': True}, {'noCache': False}):
            with self.subTest(rule):
                svc = self.provision(dist={'cachingConfigurations': [{'urlPatternFilter': '.*', 'cachingDirectives': rule}]})
                headers = self.m4d(svc, 'aged.m4s')[1]
                self.assertNotIn('age', headers)

    def test_a_status_code_that_the_rule_does_not_name_keeps_the_directives_and_the_age_of_the_origin(self):
        # table 8.8.3.1-1 (statusCodeFilters): the directives apply to the status codes listed; for the others the directives of the origin apply (clause 7.6.4.2), which are
        # the Cache-Control field and the Age that goes with it
        svc = self.provision(dist={'cachingConfigurations': [{'urlPatternFilter': '.*', 'cachingDirectives': {'noCache': False, 'maxAge': 60, 'statusCodeFilters': [200]}}]})
        status, headers, _ = self.m4d(svc, 'aged-missing.m4s')
        self.assertEqual(status, 404)
        self.assertEqual((headers.get('cache-control'), headers.get('age')), ('max-age=100', '30'))
        # the code that the rule names gets the directives of the rule and no Age
        ok = self.m4d(svc, 'aged.m4s')[1]
        self.assertNotIn('age', ok)
        self.assertLessEqual(freshness_left(ok), 60)

    def test_without_a_matching_rule_the_directives_and_the_age_of_the_origin_are_applied_as_they_were_received(self):
        # 7.6.4.2: "In case no caching configuration is identified as a match, the 5GMSd AS shall apply the caching directives that were received from the upstream ingest
        # source at reference point M2d or M10d."
        svc = self.provision()
        headers = self.m4d(svc, 'aged.m4s')[1]
        self.assertEqual((headers.get('cache-control'), headers.get('age')), ('max-age=100', '30'))
        other = self.provision(dist={'cachingConfigurations': [{'urlPatternFilter': 'never-matches-anything', 'cachingDirectives': {'maxAge': 60}}]})
        headers = self.m4d(other, 'aged.m4s')[1]
        self.assertEqual((headers.get('cache-control'), headers.get('age')), ('max-age=100', '30'))


if __name__ == '__main__':
    unittest.main()
