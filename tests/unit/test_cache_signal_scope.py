# Tests, through the whole AS (M3 provisioning, the real OpenResty at M4d, HTTP requests of a Media Player, a mock origin), of which responses of a distribution configuration
# with a caching rule get the caching directives of the rule and the time of ingest of the resource: TS 26.512 clause 7.6.4.2 and TS 26.510 table 8.8.3.1-1.
# The directives of a rule are for the resource that the AS serves from what it ingested (the status codes of statusCodeFilters are those of the origin response),
# not for a response that the AS made itself (a refusal of a method, of a URL signature, of a geofence), and a response that nginx makes of the stored
# 200 (304 for a conditional request, 206 for a byte range) is the resource again.
# License: 5G-MAG Public License (v1.0)
import os
import shutil
import tempfile
import time
import unittest

from tests.unit.as_rig import RealAS
from tests.unit.nginx_rig import free_port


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

    def test_the_405_of_the_as_names_the_methods_that_it_allows(self):
        # the AS answers 405 to a method that does not reach the origin and sets the Allow field with it (clause 15.5.6 of RFC 9110: the field lists the methods that the resource
        # supports); the filter that drops the fields of the origin response is not to drop it
        svc = self.provision(dist=self.rule())
        answer = self.m4d(svc, 'one.m4s', method='POST')
        self.assertEqual(answer[0], 405)
        self.assertEqual(answer[1].get('allow'), 'GET, HEAD')
        # the Allow field of an origin response is an origin field and is not passed on (clause 7.6.4.2: "By default, all origin HTTP header fields shall be assumed as not
        # forwarded by the 5GMSd AS, unless specified otherwise by setting the flag originCacheHeaders to true.")
        self.origin.routes['/media/allow.m4s'] = self.origin.answer(200, {'Content-Type': 'video/mp4', 'Allow': 'GET, PUT, DELETE'}, b'allow')
        answer = self.m4d(svc, 'allow.m4s')
        self.assertEqual(answer[0], 200)
        self.assertNotIn('allow', answer[1])

    def test_a_conditional_request_and_a_byte_range_request_get_the_directives_of_the_rule_for_the_status_code_that_it_names(self):
        # 8.8.3.1 statusCodeFilters: the status codes are those of the HTTP origin response. The origin answered 200, so the 304 that the AS gives to a conditional
        # request and the 206 that it gives to a byte range request carry what the 200 carries: the time-to-live of the rule and not the directives of the origin
        # (which are for the codes that the filter does not name) nor the Age that belongs to them.
        svc = self.provision(dist=self.rule(statusCodeFilters=[200]))
        self.assertEqual(max_age(self.m4d(svc, 'one.m4s')[1]), 10)
        for label, headers, status in (('conditional', {'If-None-Match': '"one"'}, 304), ('byte range', {'Range': 'bytes=0-3'}, 206)):
            for source in ('from the cache', 'from the cache again'):
                with self.subTest('%s %s' % (label, source)):
                    answer = self.m4d(svc, 'one.m4s', headers=headers)
                    self.assertEqual(answer[0], status)
                    self.assertNotIn('age', answer[1])
                    self.assertLessEqual(max_age(answer[1]), 10)
        # the status code that the filter does not name keeps the directives of the origin, whatever the request
        self.origin.routes['/media/gone.m4s'] = self.origin.answer(404, {'Content-Type': 'text/plain', 'ETag': '"gone"', 'Age': '30', 'Cache-Control': 'max-age=100'}, b'none')
        answer = self.m4d(svc, 'gone.m4s', headers={'If-None-Match': '"gone"'})
        self.assertEqual((answer[0], answer[1].get('cache-control'), answer[1].get('age')), (404, 'max-age=100', '30'))

    def test_a_502_for_an_origin_that_does_not_answer_is_not_an_origin_response_and_does_not_get_the_time_to_live_of_the_rule(self):
        # 8.8.3.1 statusCodeFilters: "If absent, the enclosing cachingDirectives shall apply to all HTTP origin response status codes." The 502 that the AS gives for an origin
        # that does not answer (nothing listens at the ingest baseURL) is its own, not an origin response: it is not marked as keepable for maxAge seconds, which would keep
        # a downstream cache from asking again after the origin is back.
        svc = self.provision(dist=self.rule(), ingest={'baseURL': 'http://127.0.0.1:%d/media/' % free_port()})
        answer = self.m4d(svc, 'one.m4s')
        self.assertEqual(answer[0], 502)
        self.assertIsNone(max_age(answer[1]), answer[1])
        # an error that the origin itself answers is an origin response, and a rule without status codes applies to it
        self.origin.routes['/media/error.m4s'] = self.origin.answer(503, {'Content-Type': 'text/plain'}, b'busy')
        answer = self.m4d(self.provision(dist=self.rule()), 'error.m4s')
        self.assertEqual((answer[0], max_age(answer[1])), (503, 10))

    def test_the_directives_of_the_rule_are_signalled_without_a_cache_too(self):
        # a low-latency location does not keep the resource in the cache of the AS: what it fetches from the origin was ingested at that time, and the rule gives it its
        # time-to-live (table 8.8.3.1-1 maxAge: "calculated relative to the time it was ingested by the Media AS"), without the Age of the origin
        svc = self.provision(protocol=LOW_LATENCY, dist=self.rule())
        answer = self.m4d(svc, 'one.m4s')
        self.assertEqual(answer[0], 200)
        self.assertEqual(max_age(answer[1]), 10)
        self.assertNotIn('age', answer[1])

    def test_a_304_of_the_origin_is_an_origin_response_with_its_own_status_code(self):
        # a low-latency location passes the conditional request on to the origin, and a 304 of the origin is not a 200: the rule that names the status code 200 does not
        # apply to it, so its directives (and the Age that goes with them) are the ones of the origin
        def route(handler):
            if handler.headers.get('If-None-Match') == '"cond"':
                handler.send_response(304)
                handler.send_header('ETag', '"cond"')
                handler.send_header('Cache-Control', 'max-age=100')
                handler.send_header('Age', '30')
                handler.send_header('Content-Length', '0')
                handler.end_headers()
                return
            self.origin.answer(200, {'Content-Type': 'video/mp4', 'ETag': '"cond"', 'Cache-Control': 'max-age=100', 'Age': '30'}, b'conditional')(handler)
        self.origin.routes['/media/cond.m4s'] = route
        svc = self.provision(protocol=LOW_LATENCY, dist=self.rule(statusCodeFilters=[200]))
        ok = self.m4d(svc, 'cond.m4s')
        self.assertEqual((ok[0], max_age(ok[1])), (200, 10))
        answer = self.m4d(svc, 'cond.m4s', headers={'If-None-Match': '"cond"'})
        self.assertEqual((answer[0], answer[1].get('cache-control'), answer[1].get('age')), (304, 'max-age=100', '30'))

    def test_a_conditional_request_for_a_resource_that_must_not_be_cached_is_marked_as_the_200_is(self):
        # 7.6.4.2: "Not to be cached by the 5GMSd AS, nor by downstream M4d clients, when noCache is set to true"; the 200 of the resource says so and so does the 304
        svc = self.provision(dist={'cachingConfigurations': [{'urlPatternFilter': '.*', 'cachingDirectives': {'noCache': True, 'statusCodeFilters': [200]}}]})
        ok = self.m4d(svc, 'one.m4s')[1]
        self.assertEqual(ok.get('cache-control'), 'no-cache, no-store, max-age=0')
        answer = self.m4d(svc, 'one.m4s', headers={'If-None-Match': '"one"'})
        self.assertEqual(answer[0], 304)
        self.assertEqual(answer[1].get('cache-control'), 'no-cache, no-store, max-age=0')
        self.assertNotIn('age', answer[1])
        # and the 206 for a byte range
        answer = self.m4d(svc, 'one.m4s', headers={'Range': 'bytes=0-3'})
        self.assertEqual(answer[0], 206)
        self.assertEqual(answer[1].get('cache-control'), 'no-cache, no-store, max-age=0')


if __name__ == '__main__':
    unittest.main()
