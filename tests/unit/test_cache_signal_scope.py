# Tests, through the whole AS (M3 provisioning, the real OpenResty at M4d, HTTP requests of a Media Player, a mock origin), of which responses of a distribution configuration
# with a caching rule get the caching directives of the rule and the time of ingest of the resource: TS 26.512 clause 7.6.4.2 and TS 26.510 table 8.8.3.1-1.
# The directives of a rule are for the resource that the AS serves from what it ingested (the status codes of statusCodeFilters are those of the origin response),
# not for a response that the AS made itself (a refusal of a method, of a URL signature, of a geofence).
# License: 5G-MAG Public License (v1.0)
import os
import shutil
import tempfile
import time
import unittest

from tests.unit.as_rig import RealAS


def max_age(headers):
    '''The max-age directive of the Cache-Control field of a response, None without one'''
    for directive in (d.strip() for d in headers.get('cache-control', '').split(',')):
        if directive.startswith('max-age='):
            return int(directive[len('max-age='):])
    return None


LOW_LATENCY = 'urn:3gpp:5gms:content-protocol:http-ll-pull'
GEO = {'locatorType': 'urn:3gpp:media-delivery:locator-type:iso3166', 'locators': ['DE']}


class CachingRuleScope(RealAS):
    @classmethod
    def setUpClass(cls):
        # the address 127.0.0.1 is in the zone DE, 127.0.0.2 in the zone FR: a geofence for DE refuses the second one with 403
        cls.files = tempfile.mkdtemp(prefix='geo-', dir=os.environ.get('TMPDIR'))
        with open(os.path.join(cls.files, 'ranges.txt'), 'w') as fh:
            fh.write('127.0.0.1/32 DE\n127.0.0.2/32 FR\n')
        cls.extra_config = 'geo_ranges_file = %s/ranges.txt\n' % cls.files
        super().setUpClass()

    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(cls.files, ignore_errors=True)

    def setUp(self):
        super().setUp()
        for name in ('one', 'two'):
            self.origin.routes['/media/%s.m4s' % name] = self.origin.answer(
                200, {'Content-Type': 'video/mp4', 'Accept-Ranges': 'bytes', 'ETag': '"%s"' % name, 'Age': '30', 'Cache-Control': 'max-age=100'}, b'0123456789')

    def rule(self, **directives):
        return {'cachingConfigurations': [{'urlPatternFilter': '.*', 'cachingDirectives': dict({'noCache': False, 'maxAge': 10}, **directives)}]}

    def test_a_response_that_the_as_made_itself_does_not_renew_the_time_of_ingest_of_the_resource(self):
        # 8.8.3.1 maxAge: "The time-to-live for a given media resource shall be calculated relative to the time it was ingested by the Media AS." A refusal of the method
        # (405) or of the geofence (403) is no ingest: the resource that is stored has to signal the time that is left of its own time-to-live.
        for label, refusal, status in (('method not allowed', lambda svc: self.m4d(svc, 'one.m4s', method='POST', source='127.0.0.1'), 405),
                                       ('geofence', lambda svc: self.m4d(svc, 'one.m4s', source='127.0.0.2'), 403)):
            with self.subTest(label):
                svc = self.provision(dist=dict(self.rule(), geoFencing=GEO))
                # one and two are ingested together; a refusal at the URL of one comes later; the two are then read from the cache
                self.assertEqual(self.m4d(svc, 'one.m4s', source='127.0.0.1')[0], 200)
                self.assertEqual(self.m4d(svc, 'two.m4s', source='127.0.0.1')[0], 200)
                time.sleep(3.2)
                self.assertEqual(refusal(svc)[0], status)
                one = max_age(self.m4d(svc, 'one.m4s', source='127.0.0.1')[1])
                two = max_age(self.m4d(svc, 'two.m4s', source='127.0.0.1')[1])
                self.assertLessEqual(one - two, 1, 'the refusal renewed the time of ingest: %s against %s' % (one, two))
                self.assertLessEqual(one, 7)

    def test_a_refusal_of_the_as_does_not_signal_the_time_to_live_of_the_rule(self):
        # 8.8.3.1 statusCodeFilters: "If absent, the enclosing cachingDirectives shall apply to all HTTP origin response status codes." A response that the AS makes itself
        # (405 for a method that does not reach the origin, 403 for a geofence) is no origin response: it is not marked as keepable for maxAge seconds.
        svc = self.provision(dist=dict(self.rule(), geoFencing=GEO))
        for label, answer, status in (('geofence', self.m4d(svc, 'one.m4s', source='127.0.0.2'), 403), ('method', self.m4d(svc, 'one.m4s', method='POST'), 405)):
            with self.subTest(label):
                self.assertEqual(answer[0], status)
                self.assertIsNone(max_age(answer[1]), answer[1])

    def test_the_directives_of_the_rule_are_signalled_without_a_cache_too(self):
        # a low-latency location does not keep the resource in the cache of the AS: what it fetches from the origin was ingested at that time, and the rule gives it its
        # time-to-live (table 8.8.3.1-1 maxAge: "calculated relative to the time it was ingested by the Media AS"), without the Age of the origin
        svc = self.provision(protocol=LOW_LATENCY, dist=self.rule())
        answer = self.m4d(svc, 'one.m4s')
        self.assertEqual(answer[0], 200)
        self.assertEqual(max_age(answer[1]), 10)
        self.assertNotIn('age', answer[1])


if __name__ == '__main__':
    unittest.main()
