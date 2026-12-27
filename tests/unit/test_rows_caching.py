# Tests, through the whole AS (M3 provisioning, the real OpenResty at M4d, HTTP requests of a client, a mock origin at M2d), of the caching of the transport
# resources: TS 26.512 V19.3.0 clause 7.6.4.2 and the caching configurations of the distribution configuration (TS 26.510 V19.2.0 table 8.8.3.1-1).
# Each test carries the identifiers of the requirement rows that it proves.
# License: 5G-MAG Public License (v1.0)
import os
import re
import subprocess
import time
import unittest

from tests.unit.as_rig import RealAS, problem_of
from tests.unit.nginx_rig import HAVE_NGINX, OPENRESTY, Origin, Proxy, chc_dict

HOST = 'as.example.net'


def rule(pattern='.*', max_age=None, no_cache=None, codes=None):
    directives = {}
    if no_cache is not None:
        directives['noCache'] = no_cache
    if max_age is not None:
        directives['maxAge'] = max_age
    if codes is not None:
        directives['statusCodeFilters'] = codes
    return {'urlPatternFilter': pattern, 'cachingDirectives': directives}


def caching(*rules):
    return {'cachingConfigurations': list(rules)}


def max_age_of(headers):
    '''The max-age directive of the Cache-Control header field of a response, None without one'''
    found = re.search(r'(?:^|,)\s*max-age=(\d+)', headers.get('cache-control', ''))
    return int(found.group(1)) if found else None


def directives_of(headers):
    return {d.strip().lower() for d in headers.get('cache-control', '').split(',') if d.strip()}


def date_route(origin, date, body=b'segment', headers=None):
    '''An answer of the origin whose Date header field is the given one (a mock origin of the library adds its own, so the line of the answer is written here)'''
    def route(handler):
        handler.send_response_only(200)
        handler.send_header('Date', date)
        for name, value in (headers or {}).items():
            handler.send_header(name, value)
        handler.send_header('Content-Length', str(len(body)))
        handler.end_headers()
        handler.wfile.write(body)
    return route


def http_date(offset):
    return time.strftime('%a, %d %b %Y %H:%M:%S GMT', time.gmtime(time.time() + offset))


class Caching(RealAS):
    def requests_of(self, path):
        return [entry for entry in self.origin.log if entry[1].split('?')[0] == '/media/' + path]

    # ---- the directives: noCache ----

    def test_16708585a31f_b6e89544c9f8_c4fd57984cb5_c8eb6452f7fa_noCache_true_keeps_the_resource_out_of_the_cache_and_marks_it_as_not_to_be_cached(self):
        # table 8.8.3.1-1: "shall be marked by the Media AS as not to be cached when it serves such media resources"; clause 7.6.4.2: "a no-cache request may be
        # translated into a no-cache and no-store HTTP Cache-Control directive and/or a max-age=0 HTTP Cache-Control directive"
        self.origin.routes['/media/live.m4s'] = self.origin.answer(200, {'Cache-Control': 'max-age=3600'}, b'live')
        svc = self.provision(dist=caching(rule(no_cache=True)))
        for _ in range(3):
            status, headers, body = self.m4d(svc, 'live.m4s')
            self.assertEqual((status, body), (200, b'live'))
            directives = directives_of(headers)
            self.assertTrue({'no-cache', 'no-store'} <= directives or 'max-age=0' in directives, headers.get('cache-control'))
            self.assertNotIn('max-age=3600', directives)
        # not cached by the AS: each request went to the origin
        self.assertEqual(len(self.requests_of('live.m4s')), 3)

    def test_16708585a31f_c8eb6452f7fa_noCache_is_false_when_it_is_omitted(self):
        # "Default value if omitted: false": the resource is cached
        svc = self.provision(dist=caching(rule(max_age=30)))
        for _ in range(3):
            self.assertEqual(self.m4d(svc, 'seg.m4s')[0], 200)
        self.assertEqual(len(self.requests_of('seg.m4s')), 1)
        svc = self.provision(dist=caching(rule(max_age=30, no_cache=False)))
        for _ in range(3):
            self.assertEqual(self.m4d(svc, 'seg.m4s')[0], 200)
        self.assertEqual(len(self.requests_of('seg.m4s')), 2)

    # ---- the directives: maxAge ----

    def test_aec9a68a0318_c4fd57984cb5_cd0ebe82c942_d23f84246189_be99b52614ba_noCache_false_caches_for_maxAge_seconds_and_signals_the_remaining_time(self):
        # clause 7.6.4.2: "To be cached for maxAge seconds by the 5GMSd AS, and potentially by downstream M4d clients, when noCache is set to false"; "At the time
        # t_ingest + maxAge, the transport resource is considered stale and should not be served from the 5GMSd AS cache"; "The maxAge value may be signalled by
        # the 5GMSd AS at reference point M4d service locations using the Expires HTTP response header or the HTTP Cache-Control directives max-age or s-maxage"
        svc = self.provision(dist=caching(rule(max_age=4, no_cache=False)))
        status, headers, body = self.m4d(svc, 'seg.m4s')
        self.assertEqual((status, body), (200, b'segment'))
        self.assertIn(max_age_of(headers), (3, 4))
        time.sleep(2.2)
        status, headers, body = self.m4d(svc, 'seg.m4s')
        self.assertEqual((status, body), (200, b'segment'))
        # still within the lifetime: from the cache of the AS, and what the client may cache is the time that is left
        self.assertEqual(len(self.requests_of('seg.m4s')), 1)
        self.assertIn(max_age_of(headers), (1, 2))
        # the clock of the cache of the web proxy counts whole seconds, so the resource is stale from the second after t_ingest + maxAge
        time.sleep(3.3)
        # t_ingest + maxAge has passed: the resource is not served from the cache
        self.assertEqual(self.m4d(svc, 'seg.m4s')[0], 200)
        self.assertEqual(len(self.requests_of('seg.m4s')), 2)
        self.assertIn(max_age_of(self.m4d(svc, 'seg.m4s')[1]), (3, 4))

    def test_4edd8ed2256b_a_synchronization_skew_between_the_origin_and_the_as_does_not_change_the_time_to_live(self):
        # "The 5GMSd AS shall compensate for any synchronization skew between the origin and its own clock": an origin whose clock is an hour behind or ahead
        for offset in (-3600, 3600):
            with self.subTest(offset=offset):
                self.origin.routes['/media/skew.m4s'] = date_route(self.origin, http_date(offset))
                svc = self.provision(dist=caching(rule(max_age=60, no_cache=False)))
                first = self.m4d(svc, 'skew.m4s')
                self.assertEqual(first[0], 200)
                # the whole time-to-live is left of a resource that has just been ingested (not 0 for the origin that is behind, not more than maxAge for the one ahead)
                self.assertIn(max_age_of(first[1]), (59, 60))
                second = self.m4d(svc, 'skew.m4s')
                self.assertIn(max_age_of(second[1]), (59, 60))
                self.assertEqual(len(self.requests_of('skew.m4s')), 1)
                self.origin.log.clear()

    def test_25ee675d996d_the_time_to_live_counts_from_the_ingest_also_when_a_content_preparation_template_modifies_the_resource(self):
        # "The maxAge value applies relative to the time when a transport resource was ingested by the 5GMSd AS, defined here as t_ingest regardless of whether or not
        # it is further modified by a Content Preparation Template."
        template = b'{"replacements": [{"find": "http://origin.example/", "replace": "https://cdn.example/"}]}'
        response = self.server.m3.post('/content-preparation-templates/tpl-ttl', content=template, headers={'Content-Type': 'application/vnd.5gmag.content-processing+json'})
        self.assertEqual(response.status_code, 201, response.text)
        self.addCleanup(lambda: self.server.m3.delete('/content-preparation-templates/tpl-ttl'))
        self.origin.routes['/media/live.mpd'] = self.origin.answer(200, {'Content-Type': 'application/dash+xml'}, b'<BaseURL>http://origin.example/</BaseURL>')
        dist = dict(caching(rule(max_age=10, no_cache=False)), contentPreparationTemplateId='tpl-ttl')
        svc = self.provision(dist=dist)
        status, headers, body = self.m4d(svc, 'live.mpd')
        self.assertEqual((status, body), (200, b'<BaseURL>https://cdn.example/</BaseURL>'))
        self.assertIn(max_age_of(headers), (9, 10))
        time.sleep(2.2)
        status, headers, body = self.m4d(svc, 'live.mpd')
        # modified again for this request, and the lifetime is still counted from the ingest and was not started again by the modification
        self.assertEqual(body, b'<BaseURL>https://cdn.example/</BaseURL>')
        self.assertIn(max_age_of(headers), (7, 8))
        self.assertEqual(len(self.requests_of('live.mpd')), 1)

    def test_f0477fed4e99_without_maxAge_the_resource_stays_in_the_cache_until_the_cache_is_purged_or_the_configuration_is_destroyed(self):
        # table 8.8.3.1-1: "If noCache is false or omitted, ingested media resources shall be cached until the caching time-to-live period has been exceeded (if
        # maxAge is present), indefinitely until the Content Hosting Configuration is destroyed by the Media Application Provider (if maxAge is omitted), until the Media
        # Application Provider purges the cache, or until the available caching resources in the Media AS are exhausted, whichever is sooner."
        self.origin.routes['/media/long.m4s'] = self.origin.answer(200, {'Cache-Control': 'max-age=1'}, b'long')
        svc = self.provision(dist=caching(rule(no_cache=False)))
        self.assertEqual(self.m4d(svc, 'long.m4s')[0], 200)
        time.sleep(2.2)
        # the max-age of the origin is not the time-to-live of this rule
        self.assertEqual(self.m4d(svc, 'long.m4s')[0], 200)
        self.assertEqual(len(self.requests_of('long.m4s')), 1)
        # purged by the Media Application Provider: the next request is a new ingest
        purge = self.server.m3.post('/content-hosting-configurations/%s/purge' % svc.id, data={'pattern': 'long'})
        self.assertEqual((purge.status_code, purge.json()), (200, 1))
        self.assertEqual(self.m4d(svc, 'long.m4s')[0], 200)
        self.assertEqual(len(self.requests_of('long.m4s')), 2)

    def test_f0477fed4e99_the_cache_of_a_destroyed_content_hosting_configuration_is_released(self):
        svc = self.provision(dist=caching(rule(no_cache=False)))
        cache = os.path.join(self.server.dir, 'as', 'cache')

        def files():
            return [os.path.join(root, name) for root, _, names in os.walk(cache) for name in names]
        before = len(files())
        self.assertEqual(self.m4d(svc, 'seg.m4s')[0], 200)
        self.assertGreater(len(files()), before)
        self.assertEqual(self.server.m3.delete('/content-hosting-configurations/' + svc.id).status_code, 204)
        self.assertEqual(len(files()), before)
        self.assertEqual(self.server.m3.get('/content-hosting-configurations').json().count(svc.id), 0)

    # ---- which directives apply ----

    def test_06f192697f91_d0fcf7b1c3e4_791ad5a8a58e_e2f143bc4943_the_url_pattern_filter_selects_the_directives_and_the_first_match_applies(self):
        # clause 7.6.4.2: the urlPatternFilter "to determine which caching directives apply to that transport resource"; "the first match shall apply"
        self.origin.routes['/media/a.m4s'] = self.origin.answer(200, {}, b'a')
        self.origin.routes['/media/a.mpd'] = self.origin.answer(200, {}, b'a')
        svc = self.provision(dist=caching(rule(r'\.m4s$', max_age=50), rule('a', no_cache=True), rule('.*', max_age=7)))
        # matches the first pattern and also the second and the third: the first applies
        self.assertEqual(max_age_of(self.m4d(svc, 'a.m4s')[1]), 50)
        # matches the second and the third: the second applies
        self.assertIn('no-cache', directives_of(self.m4d(svc, 'a.mpd')[1]))
        # matches only the third
        self.assertEqual(max_age_of(self.m4d(svc, 'seg.m4s')[1]), 50)
        self.assertEqual(max_age_of(self.m4d(svc, 'other.bin')[1]), 7)
        # in the other order the first of them wins for the same resource
        svc = self.provision(dist=caching(rule('a', no_cache=True), rule(r'\.m4s$', max_age=50)))
        self.assertIn('no-cache', directives_of(self.m4d(svc, 'a.m4s')[1]))
        self.assertEqual(max_age_of(self.m4d(svc, 'seg.m4s')[1]), 50)

    def test_791ad5a8a58e_1ea812a86e93_the_url_pattern_filter_is_a_regular_expression_and_one_that_is_not_one_is_refused(self):
        # table 8.8.3.1-1: "The format of the pattern shall be a regular expression"
        for pattern in ('(', '[a-', '*a', 'a{2,1}'):
            with self.subTest(pattern):
                self.provision(expect=400, dist=caching(rule(pattern, max_age=5)))
        # an unanchored pattern is found anywhere in the URL, an anchored one at its beginning
        self.origin.routes['/media/dir/x.m4s'] = self.origin.answer(200, {}, b'x')
        svc = self.provision(dist=caching(rule(r'dir/x\.m4s', max_age=11), rule(r'^/m4d/', max_age=12)))
        self.assertEqual(max_age_of(self.m4d(svc, 'dir/x.m4s')[1]), 11)

    def test_9e77dff0da07_a_resource_that_no_caching_configuration_matches_gets_the_directives_of_the_origin(self):
        # clause 7.6.4.2: "In case no caching configuration is identified as a match, the 5GMSd AS shall apply the caching directives that were received from the
        # upstream ingest source at reference point M2d or M10d."
        self.origin.routes['/media/note.txt'] = self.origin.answer(200, {'Cache-Control': 'max-age=1'}, b'note')
        svc = self.provision(dist=caching(rule(r'\.m4s$', max_age=60)))
        status, headers, _ = self.m4d(svc, 'note.txt')
        self.assertEqual((status, headers.get('cache-control')), (200, 'max-age=1'))
        self.m4d(svc, 'note.txt')
        self.assertEqual(len(self.requests_of('note.txt')), 1)
        # the directive of the origin is the one that is applied: the resource is stale after a second
        time.sleep(2.2)
        self.m4d(svc, 'note.txt')
        self.assertEqual(len(self.requests_of('note.txt')), 2)
        # and a resource that the rule matches is not under the directive of the origin
        self.origin.routes['/media/c.m4s'] = self.origin.answer(200, {'Cache-Control': 'max-age=1'}, b'c')
        self.assertEqual(max_age_of(self.m4d(svc, 'c.m4s')[1]), 60)

    def test_7f055ca5df31_the_directives_of_a_matching_rule_overwrite_those_of_the_origin(self):
        # table 8.8.3.1-1: "the provided cachingDirectives shall be applied by the Media AS to resources served through the reference point M4 or M10 service
        # location, potentially overwriting any origin caching directives provided by the Media Application Provider"
        headers = {'Cache-Control': 'public, max-age=3600', 'Expires': 'Thu, 01 Dec 2050 16:00:00 GMT'}
        self.origin.routes['/media/o.m4s'] = self.origin.answer(200, headers, b'o')
        for directives, check in ((rule(max_age=30), lambda h: self.assertEqual(max_age_of(h), 30)),
                                  (rule(no_cache=True), lambda h: self.assertIn('no-store', directives_of(h)))):
            with self.subTest(directives['cachingDirectives']):
                svc = self.provision(dist=caching(directives))
                _, got, _ = self.m4d(svc, 'o.m4s')
                check(got)
                self.assertNotIn('public', directives_of(got))
                self.assertNotIn('expires', got)

    def test_17deae79cfc3_30118d27cbee_statusCodeFilters_limit_the_directives_to_the_origin_status_codes_listed_and_without_it_they_apply_to_all(self):
        # table 8.8.3.1-1: "If the property is present, the array shall contain at least one item. If absent, the enclosing cachingDirectives shall apply to all HTTP
        # origin response status codes."
        self.provision(expect=400, dist=caching(rule(max_age=30, codes=[])))
        self.origin.routes['/media/gone.m4s'] = self.origin.answer(404, {}, b'')
        self.origin.routes['/media/fail.m4s'] = self.origin.answer(500, {}, b'')
        svc = self.provision(dist=caching(rule(max_age=30)))
        for path, status in (('seg.m4s', 200), ('gone.m4s', 404), ('fail.m4s', 500)):
            got = self.m4d(svc, path)
            self.assertEqual((got[0], max_age_of(got[1])), (status, 30), path)
        # the lifetime of the rule is that of the responses of every status code: after it a 404 is asked of the origin again
        svc = self.provision(dist=caching(rule(max_age=2)))
        self.origin.log.clear()
        self.assertEqual(self.m4d(svc, 'gone.m4s')[0], 404)
        self.assertEqual(self.m4d(svc, 'gone.m4s')[0], 404)
        self.assertEqual(len(self.requests_of('gone.m4s')), 1)
        time.sleep(3.3)
        self.assertEqual(self.m4d(svc, 'gone.m4s')[0], 404)
        self.assertEqual(len(self.requests_of('gone.m4s')), 2)
        svc = self.provision(dist=caching(rule(max_age=30, codes=[404])))
        self.assertEqual(max_age_of(self.m4d(svc, 'gone.m4s')[1]), 30)
        self.assertNotEqual(max_age_of(self.m4d(svc, 'seg.m4s')[1]), 30)
        self.assertNotEqual(max_age_of(self.m4d(svc, 'fail.m4s')[1]), 30)

    def test_30118d27cbee_a_status_code_filters_array_without_an_item_is_refused_with_400_and_nothing_is_created_or_changed(self):
        # TS 26.510 table 7.3.3.13-1, statusCodeFilters: "If the property is present, the array shall contain at least one item." The array without an item is refused with 400 and
        # nothing is created or changed; a filter with one item is the one that is in use (the absent property, which applies to all status codes, is the test of 17deae79cfc3)
        problem = problem_of(self, self.provision(expect=400, rid='empty-filter', dist=caching(rule(max_age=5, codes=[]))).response, 400)
        self.assertIn('statusCodeFilters', str(problem['invalidParams']))
        self.assertNotIn('empty-filter', self.server.m3.get('/content-hosting-configurations').json())
        svc = self.provision(rid='filter-replaced', dist=caching(rule(max_age=7, codes=[200])))
        body = dict(svc.body, distributionConfigurations=[dict(svc.body['distributionConfigurations'][0], **caching(rule(max_age=9, codes=[])))])
        problem_of(self, self.server.m3.put('/content-hosting-configurations/filter-replaced', json=body), 400)
        self.assertEqual(max_age_of(self.m4d(svc, 'seg.m4s')[1]), 7)

    def test_6e046ce18c01_the_caching_rules_of_a_distribution_configuration_apply_to_the_resources_of_its_own_locations(self):
        # clause 7.6.4.2: "A distribution configuration defined within the Content Hosting Configuration may specify caching rules to be applied to transport
        # resources when they are distributed by the 5GMSd AS from reference point M4d service locations."
        body = chc_dict(self.origin.port, prefix='/m4d/two-a/', dist=caching(rule(max_age=40)))
        body['distributionConfigurations'].append(dict(chc_dict(self.origin.port, prefix='/m4d/two-b/', dist=caching(rule(no_cache=True)))['distributionConfigurations'][0], distributionId='d2'))
        body['distributionConfigurations'].append(dict(chc_dict(self.origin.port, prefix='/m4d/two-c/')['distributionConfigurations'][0], distributionId='d3'))
        self.assertEqual(self.server.m3.post('/content-hosting-configurations/two', json=body).status_code, 201)
        self.addCleanup(lambda: self.server.m3.delete('/content-hosting-configurations/two'))
        self.assertEqual(max_age_of(self.server.m4d(HOST, '/m4d/two-a/seg.m4s')[1]), 40)
        self.assertIn('no-cache', directives_of(self.server.m4d(HOST, '/m4d/two-b/seg.m4s')[1]))
        # the third has no rule
        third = self.server.m4d(HOST, '/m4d/two-c/seg.m4s')[1]
        self.assertNotIn(max_age_of(third), (40,))
        self.assertNotIn('no-cache', directives_of(third))

    def test_8a2d6fb4cbaf_an_object_is_available_from_the_as_for_the_time_period_of_the_caching_rule(self):
        # clause 4.9.1 of TS 26.501: "The object shall be available for download from the 5GMSd AS for a well-defined time period." The period is maxAge of the rule:
        # an object that the origin has taken away is still served for that time and is not afterwards
        state = {'there': True}

        def route(handler):
            self.origin.answer(200 if state['there'] else 404, {}, b'object' if state['there'] else b'')(handler)
        self.origin.routes['/media/obj.m4s'] = route
        svc = self.provision(dist=caching(rule(max_age=3, codes=[200])))
        self.assertEqual(self.m4d(svc, 'obj.m4s')[:1], (200,))
        state['there'] = False
        status, _, body = self.m4d(svc, 'obj.m4s')
        self.assertEqual((status, body), (200, b'object'))
        time.sleep(4.3)
        self.assertEqual(self.m4d(svc, 'obj.m4s')[0], 404)


@unittest.skipUnless(HAVE_NGINX, 'no openresty binary')
class IngestTime(unittest.TestCase):
    def test_1a78a64ee3fb_the_ingest_time_of_an_http_ingest_is_the_date_header_field_when_the_as_holds_no_time_of_its_own(self):
        # clause 7.6.4.2: "For an HTTP-based ingest, this corresponds to the Date header field in the HTTP request/response that carries the transport resource at
        # M2d or M10d." The AS reads the time of the ingest on its own clock (see the test of the skew) and keeps it in memory of the web proxy; after a restart of
        # the web proxy it holds none for the resource that is still in the cache on disk, and the Date header field stands for it
        origin = Origin()
        self.addCleanup(origin.stop)
        origin.routes = {'/media/seg.m4s': date_route(origin, http_date(-20))}
        proxy = Proxy({'c1': chc_dict(origin.port, dist=caching(rule(max_age=60, no_cache=False)))})
        self.addCleanup(lambda: proxy.process.poll() is None and proxy.stop())
        first = proxy.get(HOST, '/m4d/ps1/seg.m4s')
        self.assertEqual(first[0], 200)
        self.assertIn(max_age_of(first[1]), (59, 60))
        proxy.process.terminate()
        proxy.process.wait(10)
        proxy.process.stdout.close()
        proxy.process = subprocess.Popen([OPENRESTY, '-p', proxy.dir + '/', '-c', os.path.join(proxy.dir, 'nginx.conf'), '-g', 'daemon off;'],
                                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        deadline = time.time() + 10
        while True:
            try:
                second = proxy.get(HOST, '/m4d/ps1/seg.m4s')
                break
            except OSError:
                self.assertLess(time.time(), deadline)
                time.sleep(0.1)
        self.assertEqual(len(origin.log), 1)
        # 60 seconds counted from the Date header field of 20 seconds before
        self.assertIn(max_age_of(second[1]), range(38, 42))


if __name__ == '__main__':
    unittest.main()
