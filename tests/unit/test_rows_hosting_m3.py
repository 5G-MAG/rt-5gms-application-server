# Tests, through the whole AS (HTTP requests of an M3 client to the M3 server of the AS, HTTP requests of a Media Player at M4d to its OpenResty, a mock origin), of the
# Content Hosting Configuration API of the AS: TS 26.512 V19.3.0 clauses 4.5.4 and 9.4 and the OpenAPI file TS26512_Mas_Configuration_ContentHosting.yaml. Each test
# carries the identifiers of the requirement rows that it proves.
# License: 5G-MAG Public License (v1.0)
import http.client
import os
import time
import unittest

import yaml

from tests.unit.as_rig import ApplicationServer, RealAS, problem_of
from tests.unit.nginx_rig import HAVE_NGINX

SPECS = os.path.expanduser('~/.local/share/standards/3gpp/Rel-19/TS_26.512/19.3.0')
HOSTING = '/content-hosting-configurations'
FORM = {'Content-Type': 'application/x-www-form-urlencoded'}


def yaml_operations():
    '''The operations of the pinned OpenAPI file of the Content Hosting Configuration API: (path, method) to the operation object'''
    with open(os.path.join(SPECS, 'TS26512_Mas_Configuration_ContentHosting.yaml')) as fh:
        document = yaml.safe_load(fh)
    return {(path, method): operation for path, item in document['paths'].items() for method, operation in item.items() if isinstance(operation, dict)}


class HostingApi(RealAS):
    def cached_objects(self, svc, *paths):
        for path in paths:
            self.assertEqual(self.m4d(svc, path)[0], 200)

    def requests_of(self, path):
        return [entry for entry in self.origin.log if entry[1].split('?')[0] == '/media/' + path]

    def test_432c9dd3db3e_the_api_creates_replaces_activates_purges_and_destroys_the_resources_of_the_as(self):
        # clause 9.4.1: "The Content Hosting Configuration API is used to configure Content Hosting Configuration resources in a 5GMS AS instance."
        svc = self.provision(rid='lifecycle')
        self.assertEqual(svc.response.headers['location'], str(self.server.m3.base_url).rstrip('/') + HOSTING + '/lifecycle')
        self.assertEqual(self.m4d(svc, 'seg.m4s')[:1], (200,))
        # replaced: what the AS does follows the new representation
        body = dict(svc.body, distributionConfigurations=[dict(svc.body['distributionConfigurations'][0],
                                                              cachingConfigurations=[{'urlPatternFilter': '.*', 'cachingDirectives': {'noCache': True}}])])
        self.assertEqual(self.server.m3.put(HOSTING + '/lifecycle', json=body).status_code, 200)
        self.assertIn('no-cache', self.m4d(svc, 'seg.m4s')[1]['cache-control'])
        self.assertEqual(self.server.m3.put(HOSTING + '/lifecycle', json=body).status_code, 204)
        # deactivated and activated
        self.assertEqual(self.server.m3.post(HOSTING + '/lifecycle/active', json=False).status_code, 204)
        self.assertEqual(self.m4d(svc, 'seg.m4s')[0], 404)
        self.assertEqual(self.server.m3.post(HOSTING + '/lifecycle/active', json=True).status_code, 204)
        self.assertEqual(self.m4d(svc, 'seg.m4s')[0], 200)
        # purged and destroyed
        self.assertEqual(self.server.m3.post(HOSTING + '/lifecycle/purge', data={'pattern': '.*'}).json(), 1)
        self.assertEqual(self.server.m3.delete(HOSTING + '/lifecycle').status_code, 204)
        self.assertEqual(self.m4d(svc, 'seg.m4s')[0], 404)
        self.assertNotIn('lifecycle', self.server.m3.get(HOSTING).json())

    def test_5b3f8985ae59_d02b88716e34_7c716da1e6fb_the_collection_of_the_as_lists_the_resource_identifiers_in_one_flat_array(self):
        # clause 9.4.1: "All Content Hosting Configuration resources are held by the 5GMS AS in a flat collection."; clause 4.5.4.2: "The request URL shall be that
        # of the Content Hosting Configuration collection on the 5GMSd AS instance."; "The resource body shall be a JSON array of Content Hosting Configuration resource
        # identifiers."
        self.provision(rid='flat-one')
        self.provision(rid='flat two ü')
        response = self.server.m3.get(HOSTING)
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.headers['content-type'].startswith('application/json'))
        listed = response.json()
        self.assertIsInstance(listed, list)
        self.assertTrue({'flat-one', 'flat two ü'} <= set(listed), listed)
        # the pinned OpenAPI file: a JSON array of ResourceId (strings)
        schema = yaml_operations()[(HOSTING, 'get')]['responses']['200']['content']['application/json']['schema']
        self.assertEqual(schema['type'], 'array')
        self.assertTrue(all(isinstance(item, str) for item in listed))
        # the resources have no places below each other: the collection is the only list and a resource has no collection of its own
        self.assertEqual(self.server.m3.get(HOSTING + '/flat-one/content-hosting-configurations').status_code, 404)

    def test_983b9aa64942_the_array_is_empty_when_no_resource_exists_in_the_collection(self):
        # clause 4.5.4.2: "The array shall be empty if no Content Hosting Configuration resources currently exist in the collection."
        server = ApplicationServer()
        self.addCleanup(server.stop)
        response = server.m3.get(HOSTING)
        self.assertEqual((response.status_code, response.json()), (200, []))
        # a resource that was destroyed is not in the collection
        from tests.unit.nginx_rig import chc_dict
        self.assertEqual(server.m3.post(HOSTING + '/gone', json=chc_dict(self.origin.port)).status_code, 201)
        self.assertEqual(server.m3.get(HOSTING).json(), ['gone'])
        self.assertEqual(server.m3.delete(HOSTING + '/gone').status_code, 204)
        self.assertEqual(server.m3.get(HOSTING).json(), [])

    def test_62a1696807cd_a_destroyed_resource_cannot_be_created_again_with_the_same_identifier(self):
        # clause 4.5.4.6: "If the operation is successful, the 5GMSd AS shall return an HTTP 204 (No Content) response with an empty response body. Any subsequent attempt to
        # recreate a Content Hosting Configuration resource with the same resource identifier shall fail as specified in clause 4.5.4.3." There the creation fails with 410
        # when a resource previously existed at the request URL and was destroyed, with a ProblemDetails document
        svc = self.provision(rid='recreated')
        response = self.server.m3.delete(HOSTING + '/recreated')
        self.assertEqual((response.status_code, response.content), (204, b''))
        for attempt in range(2):
            with self.subTest(attempt=attempt):
                again = self.server.m3.post(HOSTING + '/recreated', json=svc.body)
                problem_of(self, again, 410)
                self.assertNotIn('recreated', self.server.m3.get(HOSTING).json())
        # the failure is the one of the identifier: another identifier takes the same body
        self.assertEqual(self.server.m3.post(HOSTING + '/recreated-as-another', json=svc.body).status_code, 201)
        self.addCleanup(lambda: self.server.m3.delete(HOSTING + '/recreated-as-another'))

    def test_07473c7a7188_3b7af2f8b581_the_target_resource_is_the_one_in_the_request_url_for_the_purge_and_for_the_state(self):
        # clause 4.5.4.9: "A Content Hosting Configuration resource shall be indicated in the request URL."; clause 4.5.4.7: "The target resource shall be identified
        # in the request URL."
        one = self.provision(rid='target-one')
        two = self.provision(rid='target-two')
        self.cached_objects(one, 'seg.m4s')
        self.cached_objects(two, 'seg.m4s')
        self.origin.log.clear()
        # the purge of one resource leaves what the other one has cached
        self.assertEqual(self.server.m3.post(HOSTING + '/target-one/purge', data={'pattern': '.*'}).status_code, 200)
        self.cached_objects(one, 'seg.m4s')
        self.cached_objects(two, 'seg.m4s')
        self.assertEqual(len(self.requests_of('seg.m4s')), 1)
        # the state of one resource
        self.assertEqual(self.server.m3.post(HOSTING + '/target-one/active', json=False).status_code, 204)
        self.assertEqual(self.server.m3.get(HOSTING + '/target-one/active').json(), False)
        self.assertEqual(self.server.m3.get(HOSTING + '/target-two/active').json(), True)
        self.assertNotEqual(self.m4d(one, 'seg.m4s')[0], 200)
        self.assertEqual(self.m4d(two, 'seg.m4s')[0], 200)
        # a resource that is not the one in the URL: 404; one that was destroyed: 410
        problem_of(self, self.server.m3.post(HOSTING + '/target-none/purge', data={'pattern': '.*'}), 404)
        problem_of(self, self.server.m3.post(HOSTING + '/target-none/active', json=True), 404)
        self.assertEqual(self.server.m3.delete(HOSTING + '/target-two').status_code, 204)
        problem_of(self, self.server.m3.post(HOSTING + '/target-two/purge', data={'pattern': '.*'}), 410)
        problem_of(self, self.server.m3.post(HOSTING + '/target-two/active', json=True), 410)

    def test_77e6281850c2_the_state_body_is_a_single_json_boolean_true_for_active_and_false_for_inactive(self):
        # clause 4.5.4.7: "The request body shall be a single JSON boolean indicating the desired state of the target resource: true for active and false for inactive."
        svc = self.provision(rid='boolean')
        for body, active in ((b'false', False), (b'true', True)):
            self.assertEqual(self.server.m3.post(HOSTING + '/boolean/active', content=body, headers={'Content-Type': 'application/json'}).status_code, 204)
            self.assertEqual(self.server.m3.get(HOSTING + '/boolean/active').json(), active)
            self.assertEqual(self.m4d(svc, 'seg.m4s')[0] == 200, active)
        for body in (b'"yes"', b'"true"', b'1', b'0', b'null', b'{"active": false}', b'[false]', b'', b'tru', b'False'):
            with self.subTest(body):
                problem_of(self, self.server.m3.post(HOSTING + '/boolean/active', content=body, headers={'Content-Type': 'application/json'}), 400)
                self.assertEqual(self.server.m3.get(HOSTING + '/boolean/active').json(), True)
        self.assertEqual(self.m4d(svc, 'seg.m4s')[0], 200)

    # ---- the purge ----

    def test_1b0facc4fc5e_the_purge_body_is_a_single_key_value_pair_of_the_form_urlencoded_media_type(self):
        # clause 4.5.4.9: "The request body shall be a single key–value pair encoded per the application/x-www-form-urlencoded MIME content type."
        svc = self.provision(rid='form')
        self.cached_objects(svc, 'seg.m4s')
        # the wrong media type (and the same text in it)
        problem_of(self, self.server.m3.post(HOSTING + '/form/purge', content=b'pattern=seg', headers={'Content-Type': 'text/plain'}), 415)
        problem_of(self, self.server.m3.post(HOSTING + '/form/purge', json={'pattern': 'seg'}), 415)
        # not a single pair
        for body in (b'pattern=seg&pattern=other', b'pattern=seg&x=1', b'', b'pattern', b'pattern=seg%zz', b'%ff=1'):
            with self.subTest(body):
                problem_of(self, self.server.m3.post(HOSTING + '/form/purge', content=body, headers=FORM), 400)
        # nothing was purged by the requests that were refused
        self.origin.log.clear()
        self.cached_objects(svc, 'seg.m4s')
        self.assertEqual(self.requests_of('seg.m4s'), [])
        # a percent-encoded value is decoded as the media type says
        self.assertEqual(self.server.m3.post(HOSTING + '/form/purge', content=b'pattern=seg%5C.m4s%24', headers=FORM).status_code, 200)

    def test_8aec503f7dc1_the_key_is_pattern_and_the_value_a_regular_expression_for_the_media_resource_urls(self):
        # clause 4.5.4.9: "The key shall be the string pattern and the value shall be a regular expression [5] identifying the media resource URL(s) to be purged from the
        # associated content cache."
        svc = self.provision(rid='regex')
        self.cached_objects(svc, 'seg.m4s', 'other.bin')
        self.origin.log.clear()
        # another key
        problem_of(self, self.server.m3.post(HOSTING + '/regex/purge', data={'regex': 'seg'}), 400)
        # a value that is not a regular expression, and a value that is missing
        problem_of(self, self.server.m3.post(HOSTING + '/regex/purge', data={'pattern': '('}), 400)
        problem_of(self, self.server.m3.post(HOSTING + '/regex/purge', content=b'pattern=', headers=FORM), 400)
        self.cached_objects(svc, 'seg.m4s', 'other.bin')
        self.assertEqual(self.origin.log, [])
        # the expression identifies the URLs: only the one that it matches is purged
        self.assertEqual(self.server.m3.post(HOSTING + '/regex/purge', data={'pattern': r'seg\.m4s$'}).status_code, 200)
        self.cached_objects(svc, 'seg.m4s', 'other.bin')
        self.assertEqual([entry[1].split('?')[0] for entry in self.origin.log], ['/media/seg.m4s'])

    def test_f533e98d758b_the_body_of_the_answer_is_the_number_of_cache_entries_purged_as_a_positive_json_integer(self):
        # clause 4.5.4.9: "The resource body should indicate the total number of cache entries purged encoded as a positive JSON integer."
        self.origin.routes['/media/n1.m4s'] = self.origin.answer(200, {}, b'1')
        self.origin.routes['/media/n2.m4s'] = self.origin.answer(200, {}, b'2')
        svc = self.provision(rid='count')
        self.cached_objects(svc, 'n1.m4s', 'n2.m4s', 'seg.m4s')
        response = self.server.m3.post(HOSTING + '/count/purge', data={'pattern': r'n[0-9]\.m4s$'})
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.headers['content-type'].startswith('application/json'))
        self.assertEqual(response.text, '2')
        self.assertIsInstance(response.json(), int)
        self.assertGreater(response.json(), 0)
        # nothing left to purge: no content, which is the other answer of the pinned OpenAPI file
        none = self.server.m3.post(HOSTING + '/count/purge', data={'pattern': r'n[0-9]\.m4s$'})
        self.assertEqual((none.status_code, none.content), (204, b''))
        self.assertIn('204', yaml_operations()[(HOSTING + '/{afResourceId}/purge', 'post')]['responses'])
        self.assertEqual(self.server.m3.post(HOSTING + '/count/purge', data={'pattern': '.*'}).json(), 1)

    def test_e59b53309eee_1fbd2469c4ba_the_purge_invalidates_some_or_all_of_the_cached_media_resources_at_once(self):
        # table 8.8.2-1: "Invalidate some or all cached media resources associated with the specified Content Hosting Configuration."; clause 4.5.4.9 and clause 5.2.8.6 of
        # TS 26.510: the matching media resources are invalidated "immediately"
        self.origin.routes['/media/p1.m4s'] = self.origin.answer(200, {}, b'p1')
        self.origin.routes['/media/p2.mpd'] = self.origin.answer(200, {}, b'p2')
        svc = self.provision(rid='some-or-all')
        self.cached_objects(svc, 'p1.m4s', 'p2.mpd', 'seg.m4s')
        self.origin.log.clear()
        # some
        self.assertEqual(self.server.m3.post(HOSTING + '/some-or-all/purge', data={'pattern': r'\.m4s$'}).json(), 2)
        self.cached_objects(svc, 'p1.m4s', 'p2.mpd', 'seg.m4s')
        self.assertEqual(sorted(entry[1].split('?')[0] for entry in self.origin.log), ['/media/p1.m4s', '/media/seg.m4s'])
        # all
        self.origin.log.clear()
        self.assertEqual(self.server.m3.post(HOSTING + '/some-or-all/purge', data={'pattern': '.*'}).json(), 3)
        self.cached_objects(svc, 'p1.m4s', 'p2.mpd', 'seg.m4s')
        self.assertEqual(len(self.origin.log), 3)
        # the operation of the table is the POST method of the sub-resource purge
        self.assertEqual(self.server.m3.get(HOSTING + '/some-or-all/purge').status_code, 405)
        self.assertEqual(self.server.m3.put(HOSTING + '/some-or-all/purge', data={'pattern': '.*'}).status_code, 405)
        self.assertEqual(self.server.m3.get(HOSTING + '/some-or-all/purge').headers['allow'], 'POST')

    # ---- a resource that cannot be created or replaced ----

    def test_671d7380031b_3d63a0856c03_a_create_with_an_invalid_reference_is_400_with_a_problem_document_and_leaves_the_resource_uncreated(self):
        # clause 4.5.4.3: "If any resources referenced by the supplied Content Hosting Configuration resource representation are invalid, the create operation shall fail
        # with an HTTP response status code of 400 (Bad Request)."; "In this case, the Content Hosting Configuration resource shall remain in an uncreated state in the
        # target 5GMSd AS instance."
        for dist in ({'certificateId': 'there-is-no-such-certificate'}, {'contentPreparationTemplateId': 'there-is-no-such-template'}):
            with self.subTest(dist):
                svc = self.provision(expect=400, rid='uncreated', dist=dist)
                problem = problem_of(self, svc.response, 400)
                self.assertIn('invalidParams', problem)
                self.assertNotIn('uncreated', self.server.m3.get(HOSTING).json())
                self.assertEqual(self.server.m3.get(HOSTING + '/uncreated/active').status_code, 404)
        # the resource is uncreated: the same identifier can be used for a configuration that is valid, without a 409 or a 410
        self.assertEqual(self.provision(rid='uncreated').response.status_code, 201)

    def test_4809790fd2c6_e33dd731b2c9_a_replace_with_an_invalid_reference_is_400_and_the_resource_stays_as_it_was(self):
        # clause 4.5.4.5: "If any resources referenced by the replacement Content Hosting Configuration resource representation are invalid, the update operation shall
        # fail with an HTTP response status code of 400 (Bad Request)."; "In this case, the target Content Hosting Configuration resource shall remain in the state
        # immediately prior to the update operation."
        distribution = {'cachingConfigurations': [{'urlPatternFilter': '.*', 'cachingDirectives': {'maxAge': 42}}]}
        svc = self.provision(rid='unchanged', dist=distribution)

        def is_the_old_rule(header):
            # the signalled time is what is left of the maxAge of the rule since the ingest: a loaded machine lets a few seconds pass between the requests
            return header.startswith('max-age=') and 30 <= int(header.split('=')[1]) <= 42

        first = self.m4d(svc, 'seg.m4s')[1]['cache-control']
        self.assertTrue(is_the_old_rule(first), first)
        for reference in ({'certificateId': 'there-is-no-such-certificate'}, {'contentPreparationTemplateId': 'there-is-no-such-template'}):
            with self.subTest(reference):
                body = dict(svc.body, distributionConfigurations=[dict(svc.body['distributionConfigurations'][0], **reference,
                                                                      cachingConfigurations=[{'urlPatternFilter': '.*', 'cachingDirectives': {'noCache': True}}])])
                problem_of(self, self.server.m3.put(HOSTING + '/unchanged', json=body), 400)
                # what the AS serves is what the resource was before: the caching directives of the replacement were not taken
                for leaf in ('seg.m4s', 'other.bin'):
                    served = self.m4d(svc, leaf)[1]['cache-control']
                    self.assertTrue(is_the_old_rule(served), served)
        # the same resource is replaced when the references are valid
        valid = dict(svc.body, distributionConfigurations=[dict(svc.body['distributionConfigurations'][0], cachingConfigurations=[{'urlPatternFilter': '.*', 'cachingDirectives': {'maxAge': 300}}])])
        self.assertEqual(self.server.m3.put(HOSTING + '/unchanged', json=valid).status_code, 200)
        # the signalled time is the one that is left of the maxAge of the rule (the resource was ingested before): a value of the new rule is far above the old 42
        left = int(self.m4d(svc, 'other.bin')[1]['cache-control'].split('=')[1])
        self.assertTrue(250 < left <= 300, left)

    def test_67fd3cb653db_4a0023f8cb36_fcbcd56f6666_the_as_allocates_the_m2d_and_m4d_resources_of_a_configuration_and_names_the_resource_to_the_af(self):
        # TS 26.501 clause 5.1: interactions between a 5GMSd AF and a 5GMSd AS (M3d interactions) take place for content hosting configuration, including 5GMS Ingest (M2d) and
        # Media Streaming (M4d) resource reservations; the 5GMSd AS allocates M2d and M4d resources and communicates resource identifiers back to the 5GMSd AF (step 2: by
        # providing a Content Hosting Configuration, the 5GMSd AS provides resource identifiers for the allocated resources). A configuration with ingest by push: the ingest
        # resource (the base URL at M2d) takes what an encoder sends and the distribution resource (at M4d) serves it; the answer names the resource that was created. When the
        # configuration is destroyed both resources are released
        host = 'ingest.alloc.example.net'
        svc = self.provision(rid='allocated', protocol='http://dashif.org/ingest/v1.2/interface-1', ingest={'mode': 'PUSH', 'baseURL': 'http://%s/live/' % host})
        self.assertEqual(svc.response.headers['location'], str(self.server.m3.base_url).rstrip('/') + HOSTING + '/allocated')
        self.assertIn('allocated', self.server.m3.get(HOSTING).json())
        self.assertEqual(self.m4d(svc, 'pushed.m4s')[0], 404)

        def push(path, body):
            conn = http.client.HTTPConnection('127.0.0.1', self.server.http_port, timeout=10)
            conn.request('PUT', path, body=body, headers={'Host': host})
            status = conn.getresponse().status
            conn.close()
            return status
        self.assertEqual(push('/live/pushed.m4s', b'pushed'), 200)
        self.assertEqual(self.m4d(svc, 'pushed.m4s')[0::2], (200, b'pushed'))
        # a pull configuration has its distribution resource at M4d and its ingest from the origin; both are allocated by the same operation
        pull = self.provision(rid='allocated-pull')
        self.assertEqual(pull.response.headers['location'], str(self.server.m3.base_url).rstrip('/') + HOSTING + '/allocated-pull')
        self.assertEqual(self.m4d(pull, 'seg.m4s')[0::2], (200, b'segment'))
        # released with the configuration
        self.assertEqual(self.server.m3.delete(HOSTING + '/allocated').status_code, 204)
        self.assertEqual(self.m4d(svc, 'pushed.m4s')[0], 404)
        self.assertNotIn(push('/live/pushed-again.m4s', b'x'), (200, 201, 204))
        self.assertEqual(self.m4d(svc, 'pushed-again.m4s')[0], 404)


if __name__ == '__main__':
    unittest.main()
