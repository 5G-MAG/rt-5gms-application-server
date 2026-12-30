# Tests, through the whole AS (HTTP requests of an M3 client to the M3 server of the AS, a mock origin, HTTP requests of a Media Player at M4d), of the status codes and
# the bodies that TS 26.512 clauses 4.5.3 and 4.5.4 give for each procedure at reference point M3d: Content Hosting Configuration, Content Preparation Template
# and Server Certificate. Each test carries the identifiers of the requirement rows that it proves.
# License: 5G-MAG Public License (v1.0)
import base64
import hashlib
import os
import shutil
import tempfile
import time
import unittest

from tests.unit.as_rig import RealAS, problem_of
from tests.unit.nginx_rig import chc_dict, free_port
from tests.unit.pem_support import HAVE_OPENSSL, certificate_and_key

HOSTING = '/content-hosting-configurations'
TEMPLATES = '/content-preparation-templates'
CERTS = '/certificates'
FORM = {'Content-Type': 'application/x-www-form-urlencoded'}
PROCESSING = {'Content-Type': 'application/vnd.5gmag.content-processing+json'}
REPLACEMENT = b'{"replacements": [{"find": "a", "replace": "b"}]}'
OTHER_REPLACEMENT = b'{"replacements": [{"find": "a", "replace": "c"}]}'


class ContentHostingStatus(RealAS):
    def served(self, svc):
        return self.m4d(svc, 'seg.m4s')[0]

    def test_0270d61177fb_a_successful_enumeration_and_a_successful_purge_are_answered_with_200(self):
        # clause 4.5.4.2: "If the operation is successful, the 5GMSd AS shall return an HTTP 200 (OK) response. The resource body shall be a JSON array of Content Hosting
        # Configuration resource identifiers."; clause 4.5.4.9: "If the operation is successful, the 5GMSd AS shall return an HTTP 200 (OK) response."
        svc = self.provision(rid='status-200')
        self.assertEqual(self.served(svc), 200)
        enumeration = self.server.m3.get(HOSTING)
        self.assertEqual(enumeration.status_code, 200)
        self.assertIn('status-200', enumeration.json())
        purge = self.server.m3.post(HOSTING + '/status-200/purge', data={'pattern': '.*'}, headers=FORM)
        self.assertEqual(purge.status_code, 200)
        self.assertEqual(purge.json(), 1)

    def test_ea0bc8775fed_a_successful_create_is_answered_with_201_and_an_empty_body(self):
        # clause 4.5.4.3: "If the operation is successful, the 5GMSd AS shall return an HTTP 201 (Created) response with an empty response body."
        svc = self.provision(rid='status-201')
        self.assertEqual((svc.response.status_code, svc.response.content), (201, b''))
        # and the resource is in use: the media player is served from the new service location
        self.assertEqual(self.served(svc), 200)

    def test_3f939130f487_a_create_at_the_url_of_a_resource_that_exists_is_409_with_a_problem_details_document(self):
        # clause 4.5.4.3: "If a Content Hosting Configuration resource already exists at the request URL an HTTP 409 (Conflict) error response shall be returned by the
        # 5GMSd AS. The response body shall be a ProblemDetails document as specified in clause 5.2.4.1 of TS 29.571 [12]."
        svc = self.provision(rid='status-409')
        problem_of(self, self.server.m3.post(HOSTING + '/status-409', json=svc.body), 409)
        # what exists is as it was
        self.assertEqual(self.server.m3.get(HOSTING).json().count('status-409'), 1)
        self.assertEqual(self.served(svc), 200)

    def test_3f939130f487_a_create_that_is_refused_with_409_leaves_the_resource_as_it_was(self):
        # the body of the refused create differs from the resource (another time-to-live): the resource that the Media Player is served from is the one of the first create
        svc = self.provision(rid='status-409-other-body')
        other = dict(svc.body, distributionConfigurations=[dict(svc.body['distributionConfigurations'][0],
                                                               cachingConfigurations=[{'urlPatternFilter': '.*', 'cachingDirectives': {'noCache': False, 'maxAge': 31}}])])
        problem_of(self, self.server.m3.post(HOSTING + '/status-409-other-body', json=other), 409)
        self.assertNotEqual(self.m4d(svc, 'seg.m4s')[1].get('cache-control'), 'max-age=31')
        # the representation that the AS holds is still the first one: it is a no-op to give it again, and the refused one is a replacement
        self.assertEqual(self.server.m3.put(HOSTING + '/status-409-other-body', json=svc.body).status_code, 204)
        self.assertEqual(self.server.m3.put(HOSTING + '/status-409-other-body', json=other).status_code, 200)

    def test_45012676e585_a_create_at_the_url_of_a_resource_that_was_destroyed_is_410_with_a_problem_details_document(self):
        # clause 4.5.4.3: "If a Content Hosting Configuration resource previously existed at the request URL and was destroyed an HTTP 410 (Gone) error response should be
        # returned by the 5GMSd AS. The response body shall be a ProblemDetails document as specified in clause 5.2.4.1 of TS 29.571 [12]."
        svc = self.provision(rid='status-410-create')
        self.assertEqual(self.server.m3.delete(HOSTING + '/status-410-create').status_code, 204)
        problem_of(self, self.server.m3.post(HOSTING + '/status-410-create', json=svc.body), 410)
        self.assertNotIn('status-410-create', self.server.m3.get(HOSTING).json())

    def test_3bd0c8e930de_a_successful_replacement_is_answered_with_200_and_an_empty_body(self):
        # clause 4.5.4.5: "If the operation is successful, the 5GMSd AS shall return an HTTP 200 (OK) response with an empty response body."
        svc = self.provision(rid='status-200-replace')
        body = dict(svc.body, distributionConfigurations=[dict(svc.body['distributionConfigurations'][0],
                                                              cachingConfigurations=[{'urlPatternFilter': '.*', 'cachingDirectives': {'noCache': False, 'maxAge': 77}}])])
        response = self.server.m3.put(HOSTING + '/status-200-replace', json=body)
        self.assertEqual((response.status_code, response.content), (200, b''))
        # the replacement is in use at the next request of the media player
        self.assertEqual(self.m4d(svc, 'seg.m4s')[1]['cache-control'], 'max-age=77')

    def test_ed01de2bddfc_a_replacement_that_is_identical_to_the_current_representation_is_204_with_an_empty_body(self):
        # clause 4.5.4.5: "If the replacement Content Hosting Configuration is identical to the current resource representation the 5GMSd AS shall return an HTTP 204 (No
        # Content) response with an empty response body to indicate a "no-op"."
        svc = self.provision(rid='status-204-replace')
        first = self.server.m3.put(HOSTING + '/status-204-replace', json=svc.body)
        self.assertEqual((first.status_code, first.content), (204, b''))
        # a document that has the same members in another order is the same representation
        reordered = dict(reversed(list(svc.body.items())))
        second = self.server.m3.put(HOSTING + '/status-204-replace', json=reordered)
        self.assertEqual((second.status_code, second.content), (204, b''))
        self.assertEqual(self.served(svc), 200)

    def test_ed01de2bddfc_a_replacement_that_differs_in_any_member_is_not_a_no_op(self):
        # clause 4.5.4.5: only a replacement that "is identical to the current resource representation" is a "no-op" (204); one that differs, in whatever member, is a replacement (200)
        # and is the representation from then on, so that the same document is a no-op afterwards
        svc = self.provision(rid='status-204-members')
        distribution = svc.body['distributionConfigurations'][0]
        changes = (('name', dict(svc.body, name='another name')),
                   ('externalServiceId', dict(svc.body, externalServiceId='com.example.another')),
                   ('pathRewriteRules', dict(svc.body, distributionConfigurations=[dict(distribution, pathRewriteRules=[{'requestPathPattern': '^/old/$', 'mappedPath': '/'}])])),
                   ('distributionId', dict(svc.body, distributionConfigurations=[dict(distribution, distributionId='d2')])))
        for member, body in changes:
            with self.subTest(member):
                changed = self.server.m3.put(HOSTING + '/status-204-members', json=body)
                self.assertEqual((changed.status_code, changed.content), (200, b''), changed.text)
                again = self.server.m3.put(HOSTING + '/status-204-members', json=body)
                self.assertEqual((again.status_code, again.content), (204, b''))
        self.assertEqual(self.served(svc), 200)

    def test_20b1fcf75809_a_replacement_with_a_body_that_is_not_valid_at_the_url_of_a_missing_resource_is_404_or_410(self):
        # clause 4.5.4.5: "Otherwise, if no resource exists at the request URL an HTTP 404 (Not Found) error response shall be returned by the 5GMSd AS." The state of the URL
        # decides, not the body: a body that is no Content Hosting Configuration does not turn it into 400
        bodies = (('no members', {}), ('wrong type', {'name': 5, 'ingestConfiguration': 'x'}), ('a list', []),
                  ('no distribution configuration', dict(chc_dict(self.origin.port), distributionConfigurations=[])))
        for label, body in bodies:
            with self.subTest(label):
                problem_of(self, self.server.m3.put(HOSTING + '/status-404-invalid-body', json=body), 404)
        self.provision(rid='status-410-invalid-body')
        self.assertEqual(self.server.m3.delete(HOSTING + '/status-410-invalid-body').status_code, 204)
        for label, body in bodies:
            with self.subTest('destroyed: ' + label):
                problem_of(self, self.server.m3.put(HOSTING + '/status-410-invalid-body', json=body), 410)
        # while a body of that kind at the URL of a resource that exists is the 400 of the clause
        self.provision(rid='status-400-invalid-body')
        problem_of(self, self.server.m3.put(HOSTING + '/status-400-invalid-body', json=bodies[-1][1]), 400)

    def test_20b1fcf75809_a_request_at_the_url_of_a_resource_that_never_existed_is_404_with_a_problem_details_document(self):
        # clauses 4.5.4.5, 4.5.4.6, 4.5.4.7, 4.5.4.8 and 4.5.4.9: "Otherwise, if no resource exists at the request URL an HTTP 404 (Not Found) error response shall be
        # returned by the 5GMSd AS. In either case the response body shall be a ProblemDetails document as specified in clause 5.2.4.1 of TS 29.571 [12]."
        body = chc_dict(self.origin.port)
        problem_of(self, self.server.m3.put(HOSTING + '/status-404', json=body), 404)
        problem_of(self, self.server.m3.delete(HOSTING + '/status-404'), 404)
        problem_of(self, self.server.m3.post(HOSTING + '/status-404/active', json=True), 404)
        problem_of(self, self.server.m3.get(HOSTING + '/status-404/active'), 404)
        problem_of(self, self.server.m3.post(HOSTING + '/status-404/purge', data={'pattern': '.*'}, headers=FORM), 404)
        # none of them created it
        self.assertNotIn('status-404', self.server.m3.get(HOSTING).json())

    def test_ecf82be97f22_a_successful_destroy_is_answered_with_204_and_an_empty_body(self):
        # clause 4.5.4.6: "If the operation is successful, the 5GMSd AS shall return an HTTP 204 (No Content) response with an empty response body."
        svc = self.provision(rid='status-204-destroy')
        self.assertEqual(self.served(svc), 200)
        response = self.server.m3.delete(HOSTING + '/status-204-destroy')
        self.assertEqual((response.status_code, response.content), (204, b''))
        self.assertNotIn('status-204-destroy', self.server.m3.get(HOSTING).json())
        self.assertEqual(self.served(svc), 404)

    def test_d54f2f03f897_a_destroy_of_a_resource_that_was_destroyed_is_410_and_of_one_that_never_existed_404(self):
        # clause 4.5.4.6: "If a Content Hosting Configuration resource previously existed at the request URL and was destroyed using this procedure an HTTP 410 (Gone) error
        # response should be returned by the 5GMSd AS. Otherwise, if no resource exists at the request URL an HTTP 404 (Not Found) error response shall be returned by the
        # 5GMSd AS."
        self.provision(rid='status-destroyed-twice')
        self.assertEqual(self.server.m3.delete(HOSTING + '/status-destroyed-twice').status_code, 204)
        problem_of(self, self.server.m3.delete(HOSTING + '/status-destroyed-twice'), 410)
        problem_of(self, self.server.m3.delete(HOSTING + '/status-never-existed'), 404)

    def test_3f30200d5d24_a_state_change_that_is_in_use_at_once_or_a_state_that_is_in_use_already_is_204_with_an_empty_body(self):
        # clause 4.5.4.7: "If the Content Hosting Configuration can be (de)activated immediately by the 5GMSd AS, or if it is already in the desired state indicated in the
        # request, the HTTP 204 (No Content) response shall be returned by the 5GMSd AS with an empty response body."
        svc = self.provision(rid='status-204-active')
        # already in the desired state (a configuration is active when it is created)
        already = self.server.m3.post(HOSTING + '/status-204-active/active', json=True)
        self.assertEqual((already.status_code, already.content), (204, b''))
        for desired, served in ((False, 404), (False, 404), (True, 200), (True, 200)):
            with self.subTest(desired=desired):
                response = self.server.m3.post(HOSTING + '/status-204-active/active', json=desired)
                self.assertEqual((response.status_code, response.content), (204, b''))
                # in use when the answer comes
                self.assertEqual(self.served(svc), served)

    def test_37ff5ba81fc4_a_known_configuration_gives_its_state_as_a_json_boolean_with_200(self):
        # clause 4.5.4.8: "If the Content Hosting Configuration is known to the 5GMSd AS, the HTTP 200 (OK) response shall be returned with an indication of its current
        # state provided in the response body as a JSON object of type boolean with the value true for active and false for inactive."
        self.provision(rid='status-state')
        for desired in (True, False, True):
            with self.subTest(desired=desired):
                self.assertEqual(self.server.m3.post(HOSTING + '/status-state/active', json=desired).status_code, 204)
                response = self.server.m3.get(HOSTING + '/status-state/active')
                self.assertEqual(response.status_code, 200)
                self.assertTrue(response.headers['content-type'].startswith('application/json'))
                self.assertEqual(response.content.strip(), b'true' if desired else b'false')

    def test_a16fe545b891_the_state_of_a_resource_that_was_destroyed_is_410_and_of_one_that_never_existed_404(self):
        # clause 4.5.4.8: "If a Content Hosting Configuration resource previously existed at the request URL and was destroyed an HTTP 410 (Gone) error response should be
        # returned by the 5GMS AS. Otherwise, if no resource exists at the request URL an HTTP 404 (Not Found) error response shall be returned by the 5GMS AS."
        self.provision(rid='status-state-gone')
        self.assertEqual(self.server.m3.delete(HOSTING + '/status-state-gone').status_code, 204)
        problem_of(self, self.server.m3.get(HOSTING + '/status-state-gone/active'), 410)
        problem_of(self, self.server.m3.get(HOSTING + '/status-state-unknown/active'), 404)

    def test_0a67b59789ff_a_purge_that_matches_no_cache_entry_is_204_with_an_empty_body(self):
        # clause 4.5.4.9: "If the purge request is otherwise acceptable to the 5GMSd AS, but no cache entries were purged because none matched the supplied regular
        # expression, the HTTP 204 (No Content) response shall instead be returned by the 5GMSd AS with an empty response body."
        svc = self.provision(rid='status-purge-none')
        self.assertEqual(self.served(svc), 200)
        none = self.server.m3.post(HOSTING + '/status-purge-none/purge', data={'pattern': '^/never/matches$'}, headers=FORM)
        self.assertEqual((none.status_code, none.content), (204, b''))
        # nothing was purged: the entry is still in the cache, and the next request is not sent to the origin
        self.origin.log.clear()
        self.assertEqual(self.served(svc), 200)
        self.assertEqual(self.origin.log, [])
        # one that matches is a 200 with the number, and the cache is empty again
        self.assertEqual(self.server.m3.post(HOSTING + '/status-purge-none/purge', data={'pattern': 'seg'}, headers=FORM).json(), 1)
        empty = self.server.m3.post(HOSTING + '/status-purge-none/purge', data={'pattern': 'seg'}, headers=FORM)
        self.assertEqual((empty.status_code, empty.content), (204, b''))

    def test_0a67b59789ff_a_purge_removes_only_the_entries_of_the_configuration_in_the_url(self):
        # clause 4.5.4.9: the procedure purges "from the 5GMSd AS cache associated with a Content Hosting Configuration resource": a second configuration that has an entry for
        # a resource that matches the same expression keeps it, and the count is the one of the configuration in the URL
        first = self.provision(rid='status-purge-scope-1')
        second = self.provision(rid='status-purge-scope-2')
        self.assertEqual((self.served(first), self.served(second)), (200, 200))
        purged = self.server.m3.post(HOSTING + '/status-purge-scope-1/purge', data={'pattern': 'seg'}, headers=FORM)
        self.assertEqual((purged.status_code, purged.json()), (200, 1))
        self.origin.log.clear()
        self.assertEqual(self.served(second), 200)
        self.assertEqual(self.origin.log, [])
        self.assertEqual(self.served(first), 200)
        self.assertEqual(len(self.origin.log), 1)

    def test_cf4f887343a5_a_purge_body_or_a_regular_expression_that_is_malformed_is_400_with_a_problem_details_document(self):
        # clause 4.5.4.9: "If the request message body – or the regular expression contained in it – are found by the 5GMSd AS to be syntactically malformed the HTTP 400
        # (Bad Request) error response shall be returned. The response body shall be a ProblemDetails document as specified in clause 5.2.4.1 of TS 29.571 [12]."
        svc = self.provision(rid='status-purge-400')
        self.assertEqual(self.served(svc), 200)
        for case, kwargs in (('unbalanced group', {'data': {'pattern': '(unclosed'}}),
                             ('no key', {'content': b'', 'headers': FORM}),
                             ('another key', {'data': {'other': 'seg'}}),
                             ('two pairs', {'data': {'pattern': 'seg', 'again': 'seg'}}),
                             ('a value without a key', {'content': b'seg', 'headers': FORM}),
                             ('an empty expression', {'data': {'pattern': ''}})):
            with self.subTest(case):
                kwargs.setdefault('headers', FORM)
                problem_of(self, self.server.m3.post(HOSTING + '/status-purge-400/purge', **kwargs), 400)
        # nothing was purged by any of them
        self.origin.log.clear()
        self.assertEqual(self.served(svc), 200)
        self.assertEqual(self.origin.log, [])


class TemplateStatus(RealAS):
    def create(self, name, body=REPLACEMENT, expect=201):
        response = self.server.m3.post(TEMPLATES + '/' + name, content=body, headers=PROCESSING)
        self.assertEqual(response.status_code, expect, response.text)
        return response

    def test_711865e3954d_a_create_at_the_url_of_a_template_that_exists_is_409_with_a_problem_details_document(self):
        # clause 4.5.3.3: "If a Content Preparation Template resource already exists at the request URL an HTTP 409 (Conflict) error response shall be returned by the
        # 5GMS AS. The response body shall be a ProblemDetails document as specified in clause 5.2.4.1 of TS 29.571 [12]."
        self.create('status-409')
        self.addCleanup(lambda: self.server.m3.delete(TEMPLATES + '/status-409'))
        problem_of(self, self.server.m3.post(TEMPLATES + '/status-409', content=OTHER_REPLACEMENT, headers=PROCESSING), 409)
        # the template that exists is the one that was created
        self.assertEqual(self.server.m3.get(TEMPLATES).json().count('status-409'), 1)
        self.assertEqual(self.server.m3.put(TEMPLATES + '/status-409', content=REPLACEMENT, headers=PROCESSING).status_code, 204)

    def test_25223bcc0b62_a_create_at_the_url_of_a_template_that_was_destroyed_is_410_with_a_problem_details_document(self):
        # clause 4.5.3.3: "If a Content Preparation Template resource previously existed at the request URL and was destroyed an HTTP 410 (Gone) error response should be
        # returned by the 5GMS AS. The response body shall be a ProblemDetails document as specified in clause 5.2.4.1 of TS 29.571 [12]."
        self.create('status-410')
        self.assertEqual(self.server.m3.delete(TEMPLATES + '/status-410').status_code, 204)
        problem_of(self, self.server.m3.post(TEMPLATES + '/status-410', content=REPLACEMENT, headers=PROCESSING), 410)
        self.assertNotIn('status-410', self.server.m3.get(TEMPLATES).json())

    def test_2db7dff571d4_a_replacement_that_is_identical_to_the_current_template_is_204_with_an_empty_body(self):
        # clause 4.5.3.5: "If the replacement Content Preparation Template is identical to the current resource representation the 5GMS AS shall return an HTTP 204 (No
        # Content) response with an empty response body to indicate a "no-op"."
        self.create('status-204')
        self.addCleanup(lambda: self.server.m3.delete(TEMPLATES + '/status-204'))
        same = self.server.m3.put(TEMPLATES + '/status-204', content=REPLACEMENT, headers=PROCESSING)
        self.assertEqual((same.status_code, same.content), (204, b''))
        # one that differs is a replacement (200, empty body), and the same one again is a no-op again
        changed = self.server.m3.put(TEMPLATES + '/status-204', content=OTHER_REPLACEMENT, headers=PROCESSING)
        self.assertEqual((changed.status_code, changed.content), (200, b''))
        again = self.server.m3.put(TEMPLATES + '/status-204', content=OTHER_REPLACEMENT, headers=PROCESSING)
        self.assertEqual((again.status_code, again.content), (204, b''))

    def test_52179aaa8681_a_destroy_of_a_template_that_a_content_hosting_configuration_refers_to_is_409_with_a_problem_details_document(self):
        # clause 4.5.3.6: "If the target Content Preparation Template resource is still referenced by a Content Hosting Configuration or Content Publishing Configuration, an
        # HTTP 409 (Conflict) error response shall be returned by the 5GMS AS. The response body shall be a ProblemDetails document as specified in clause 5.2.4.1 of TS
        # 29.571 [12]"
        self.create('status-referenced')
        svc = self.provision(dist={'contentPreparationTemplateId': 'status-referenced'})
        problem_of(self, self.server.m3.delete(TEMPLATES + '/status-referenced'), 409)
        self.assertIn('status-referenced', self.server.m3.get(TEMPLATES).json())
        # once nothing refers to it the destroy succeeds
        self.assertEqual(self.server.m3.delete(HOSTING + '/' + svc.id).status_code, 204)
        self.assertEqual(self.server.m3.delete(TEMPLATES + '/status-referenced').status_code, 204)

    def test_52179aaa8681_a_template_that_only_a_later_distribution_configuration_refers_to_is_still_referenced(self):
        # clause 4.5.3.6: "If the target Content Preparation Template resource is still referenced by a Content Hosting Configuration or Content Publishing Configuration, an
        # HTTP 409 (Conflict) error response shall be returned by the 5GMS AS." A Content Hosting Configuration has more than one distribution configuration, and the
        # reference of any one of them counts
        self.create('status-referenced-later')
        svc = self.provision(rid='status-referenced-later-chc')
        first = svc.body['distributionConfigurations'][0]
        second = dict(first, distributionId='d2', canonicalDomainName='second.example.net', baseURL='http://second.example.net/m4d/status-later/', contentPreparationTemplateId='status-referenced-later')
        both = dict(svc.body, distributionConfigurations=[first, second])
        self.assertEqual(self.server.m3.put(HOSTING + '/status-referenced-later-chc', json=both).status_code, 200)
        problem_of(self, self.server.m3.delete(TEMPLATES + '/status-referenced-later'), 409)
        # without the second distribution configuration nothing refers to it
        self.assertEqual(self.server.m3.put(HOSTING + '/status-referenced-later-chc', json=svc.body).status_code, 200)
        self.assertEqual(self.server.m3.delete(TEMPLATES + '/status-referenced-later').status_code, 204)

    def test_f9c0b9eb54c2_a_destroy_of_a_template_that_was_destroyed_is_410_and_of_one_that_never_existed_404(self):
        # clause 4.5.3.6: "If a Content Preparation Template resource previously existed at the request URL and was destroyed using this procedure an HTTP 410 (Gone) error
        # response should be returned by the 5GMS AS. Otherwise, if no resource exists at the request URL an HTTP 404 (Not Found) error response shall be returned by the
        # 5GMS AS."
        self.create('status-destroyed-twice')
        self.assertEqual(self.server.m3.delete(TEMPLATES + '/status-destroyed-twice').status_code, 204)
        problem_of(self, self.server.m3.delete(TEMPLATES + '/status-destroyed-twice'), 410)
        problem_of(self, self.server.m3.delete(TEMPLATES + '/status-never-existed'), 404)


@unittest.skipUnless(HAVE_OPENSSL, 'no openssl program')
class CertificateStatus(RealAS):
    @classmethod
    def setUpClass(cls):
        cls.extra_config = 'https_port = %d\n' % free_port()
        super().setUpClass()

    def test_775cf972a2cf_a_destroy_of_a_server_certificate_that_a_content_hosting_configuration_refers_to_is_409_with_a_problem_details_document(self):
        # clause 4.5.2.6: "If the target Server Certificate resource is still referenced by a Content Hosting Configuration or Content Publishing Configuration, an HTTP 409
        # (Conflict) error response shall be returned by the 5GMS AS. The response body shall be a ProblemDetails document as specified in clause 5.2.4.1 of TS 29.571 [12]"
        certificate, key = certificate_and_key('prime256v1', 'status.tls.example.net')
        self.assertEqual(self.server.m3.post(CERTS + '/status-referenced', content=(certificate + key).encode(), headers={'Content-Type': 'application/x-pem-file'}).status_code, 201)
        svc = self.provision(host='status.tls.example.net', dist={'baseURL': 'https://status.tls.example.net/m4d/status-tls/', 'certificateId': 'status-referenced'})
        problem_of(self, self.server.m3.delete(CERTS + '/status-referenced'), 409)
        self.assertIn('status-referenced', self.server.m3.get(CERTS).json())
        # once nothing refers to it the destroy succeeds
        self.assertEqual(self.server.m3.delete(HOSTING + '/' + svc.id).status_code, 204)
        response = self.server.m3.delete(CERTS + '/status-referenced')
        self.assertEqual((response.status_code, response.content), (204, b''))


    @unittest.skipUnless(HAVE_OPENSSL, 'no openssl program')
    def test_775cf972a2cf_a_certificate_that_only_a_later_distribution_configuration_refers_to_is_still_referenced(self):
        # clause 4.5.2.6: the target Server Certificate resource "is still referenced by a Content Hosting Configuration" when any distribution configuration of it refers to it
        certificate, key = certificate_and_key('prime256v1', 'later.tls.example.net')
        self.assertEqual(self.server.m3.post(CERTS + '/status-referenced-later', content=(certificate + key).encode(), headers={'Content-Type': 'application/x-pem-file'}).status_code, 201)
        svc = self.provision(rid='status-cert-later-chc')
        first = svc.body['distributionConfigurations'][0]
        second = dict(first, distributionId='d2', canonicalDomainName='later.tls.example.net', baseURL='https://later.tls.example.net/m4d/status-cert-later/', certificateId='status-referenced-later')
        self.assertEqual(self.server.m3.put(HOSTING + '/status-cert-later-chc', json=dict(svc.body, distributionConfigurations=[first, second])).status_code, 200)
        problem_of(self, self.server.m3.delete(CERTS + '/status-referenced-later'), 409)
        self.assertEqual(self.server.m3.put(HOSTING + '/status-cert-later-chc', json=svc.body).status_code, 200)
        self.assertEqual(self.server.m3.delete(CERTS + '/status-referenced-later').status_code, 204)


class ConfigurationApiAndHostingRules(RealAS):
    RANGES = '127.0.1.0/24 ES\n127.0.2.0/24 FR\n'

    @classmethod
    def setUpClass(cls):
        cls.files = tempfile.mkdtemp(prefix='geo-', dir=os.environ.get('TMPDIR'))
        with open(os.path.join(cls.files, 'ranges.txt'), 'w') as fh:
            fh.write(cls.RANGES)
        cls.extra_config = 'geo_ranges_file = %s/ranges.txt\n' % cls.files
        super().setUpClass()

    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(cls.files, ignore_errors=True)

    def test_57d0731615c0_the_mas_configuration_api_at_m3_configures_the_downlink_services_of_the_as(self):
        # clause 9.1: "This clause defines the Mas_Configuration API invoked by a 5GMS AF on a 5GMS AS instance at reference point M3 to configure downlink or uplink 5G Media
        # Streaming services in that 5GMS AS instance." The downlink services are the three collections below the API root path, version v1
        base = 'http://127.0.0.1:%d/3gpp-mas-configuration/v1' % self.server.m3_port
        self.assertEqual(str(self.server.m3.base_url).rstrip('/'), base)
        for collection in (CERTS, TEMPLATES, HOSTING):
            with self.subTest(collection):
                response = self.server.m3.get(collection)
                self.assertEqual(response.status_code, 200)
                self.assertIsInstance(response.json(), list)
                # the collections are not served without the API name and version
                self.assertEqual(self.server.m3.get('http://127.0.0.1:%d%s' % (self.server.m3_port, collection)).status_code, 404)
        # a resource of each collection is configured with the API: the Content Hosting Configuration is what the Media Player is served from
        svc = self.provision(rid='api-root')
        self.assertEqual(self.m4d(svc, 'seg.m4s')[0], 200)

    def test_ed993b90cd70_the_af_configures_the_caching_rules_the_url_signature_and_the_geofence_of_a_content_hosting_configuration_and_the_as_applies_them(self):
        # TS 26.501 clause 5.4.2, step 3: "As well as configuring any necessary Server Certificates and/or Content Preparation Templates, this step may involve instructing
        # the 5GMSd AS instance(s) to set appropriate caching rules, to perform URL signature validation and to limit access through geofencing."
        passphrase = 'hunt-as-secret'
        dist = {'cachingConfigurations': [{'urlPatternFilter': '.*', 'cachingDirectives': {'noCache': False, 'maxAge': 91}}],
                'urlSignature': {'urlPattern': r'.*\.m4s', 'tokenName': 'tok', 'passphraseName': 'pp', 'passphrase': passphrase, 'tokenExpiryName': 'exp', 'useIPAddress': False},
                'geoFencing': {'locatorType': 'urn:3gpp:media-delivery:locator-type:iso3166', 'locators': ['ES']}}
        svc = self.provision(rid='rules-of-the-af', dist=dist)
        expiry = str(int(time.time()) + 300)
        url = svc.url('seg.m4s')
        token = base64.urlsafe_b64encode(hashlib.sha512(('%s&exp=%s&pp=%s' % (url, expiry, passphrase)).encode()).digest()).decode().rstrip('=')
        signed = 'seg.m4s?exp=%s&tok=%s' % (expiry, token)
        # signed and from a UE in the zone: served, with the time-to-live of the rule
        status, headers, body = self.m4d(svc, signed, source='127.0.1.5')
        self.assertEqual((status, body), (200, b'segment'))
        self.assertEqual(headers['cache-control'], 'max-age=91')
        # not signed, or signed and from a UE elsewhere: refused, and the origin is not asked
        self.origin.log.clear()
        self.assertEqual(self.m4d(svc, 'seg.m4s', source='127.0.1.5')[0], 403)
        self.assertEqual(self.m4d(svc, signed, source='127.0.2.5')[0], 403)
        self.assertEqual(self.origin.log, [])
        # the representation that the AF gave is the one that the AS holds: the same body is a no-op
        self.assertEqual(self.server.m3.put(HOSTING + '/rules-of-the-af', json=svc.body).status_code, 204)


if __name__ == '__main__':
    unittest.main()
