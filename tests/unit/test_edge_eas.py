# Unit tests of the 5GMS AS as an Edge Application Server (EAS): registration with the EES over EDGE-3.
# TS 26.501 V19.4.0 clauses 4.5.2, 4.5.3 and 8.1; TS 23.558 V19.10.0 clauses 8.2.4 and 8.4.3; TS 29.558 V19.8.0 clauses 5.2, 7.3 and 8.1.
# The EES is a test double (httpx.MockTransport) that checks what the Eees_EASRegistration API requires of a request.
# License: 5G-MAG Public License (v1.0)
import asyncio
import json
import logging
import os
import re
import tempfile
import unittest
from datetime import datetime, timezone

import httpx

from rt_5gms_as import edge

SECTION = '5gms_as.edge'
EES = 'https://ees.example.net:8443'
API = EES + '/eees-easregistration/v1'

# the attributes of the EASProfile that need no feature negotiation (TS 29.558 table 8.1.5.2.3-1, no applicability) and the other ones
BASE_PROFILE_ATTRIBUTES = {'easId', 'endPt', 'acIds', 'provId', 'type', 'flexEasType', 'scheds', 'svcArea', 'svcKpi', 'permLvl', 'easFeats',
                           'svcContSupp', 'appLocs', 'avlRep', 'status'}
FQDN = re.compile(r'^([0-9A-Za-z]([-0-9A-Za-z]{0,61}[0-9A-Za-z])?\.)+[A-Za-z]{2,63}\.?$')

MINIMAL = {(SECTION, 'ees_url'): EES, (SECTION, 'eas_id'): 'urn:example:5gms-as', (SECTION, 'endpoint_fqdn'): 'as1.edge.example.net'}


class FakeContext(object):
    def __init__(self, options=None):
        self.options = dict(MINIMAL if options is None else options)

    def getConfigVar(self, section, name, default=None):
        return self.options.get((section, name), default)

    def hasConfigSection(self, name):
        return any(s == name for s, _ in self.options)

    def appLog(self):
        return logging.getLogger('test')


class Clock(object):
    def __init__(self, now=1700000000.0):
        self.now = now

    def __call__(self):
        return self.now


class FakeEes(object):
    '''The EES at EDGE-3: keeps the registrations it created, and the requests it got.

    It checks of a request what TS 29.558 clause 8.1 asks of the service consumer and answers 400 when it is not so, like the EES would.'''
    def __init__(self):
        self.requests = []
        self.registrations = {}
        self.post_answers = []          # statuses to answer to the next POST requests (then 201)
        self.exp_time = None            # expTime that the EES gives in the answer to a registration
        self.token = None               # when set, the bearer token that the EES requires
        self.update_answers = []        # statuses to answer to the next PUT or PATCH requests ('ok' to take it, 'down' for no answer), then take it
        self.update_with_body = False   # the answer to an update that is taken: 200 with the resource, or 204
        self.exp_time_on_update = None  # expTime that the EES gives in a 200 answer to an update
        self.counter = 0

    def handler(self, request):
        self.requests.append(request)
        if request.url.path == '/oauth2/token':
            return httpx.Response(200, json={'access_token': 'tok-1', 'token_type': 'Bearer', 'expires_in': 3600})
        if self.token is not None and request.headers.get('authorization') != 'Bearer ' + self.token:
            return httpx.Response(401, json={'title': 'Unauthorized', 'status': 401}, headers={'Content-Type': 'application/problem+json'})
        if request.url.path == '/eees-easregistration/v1/registrations' and request.method == 'POST':
            return self.create(request)
        match = re.fullmatch(r'/eees-easregistration/v1/registrations/([^/]+)', request.url.path)
        if match is None:
            return httpx.Response(404, json={'title': 'Not Found', 'status': 404})
        registration = self.registrations.get(match.group(1))
        if registration is None:
            return httpx.Response(404, json={'title': 'Not Found', 'status': 404})
        if request.method == 'DELETE':
            del self.registrations[match.group(1)]
            return httpx.Response(204)
        if request.method in ('PUT', 'PATCH') and self.update_answers:
            status = self.update_answers.pop(0)
            if status == 'down':
                raise httpx.ConnectError('connection refused')
            if status != 'ok':
                return httpx.Response(status, json={'title': 'Error', 'status': status}, headers={'Content-Type': 'application/problem+json'})
        if request.method == 'PUT':
            problem = self.check_registration(request)
            if problem is not None or json.loads(request.content)['easProf']['easId'] != registration['easProf']['easId']:
                return httpx.Response(400, json={'title': 'Bad Request', 'status': 400, 'detail': problem or 'easId is replaced'},
                                      headers={'Content-Type': 'application/problem+json'})
            body = json.loads(request.content)
            self.registrations[match.group(1)] = body
            return self.updated(body)
        if request.method == 'PATCH':
            # TS 29.558 table 8.1.2.3.3.4-2 and the OpenAPI definition: application/merge-patch+json of EASRegistrationPatch
            if request.headers.get('content-type', '').split(';')[0] != 'application/merge-patch+json':
                return httpx.Response(415, json={'title': 'Unsupported Media Type', 'status': 415})
            patch = json.loads(request.content)
            if not patch or set(patch) - {'easProf', 'expTime'}:
                return httpx.Response(400, json={'title': 'Bad Request', 'status': 400})
            registration.update(patch)
            return self.updated(registration)
        return httpx.Response(405)

    def updated(self, body):
        """The answer to a successful update: 200 with the resource (and the expiration time that the EES chooses) or 204, as the test says"""
        if self.update_with_body:
            if self.exp_time_on_update is not None:
                body['expTime'] = self.exp_time_on_update
            return httpx.Response(200, json=body)
        return httpx.Response(204)

    def create(self, request):
        if self.post_answers:
            status = self.post_answers.pop(0)
            if status == 'down':
                raise httpx.ConnectError('connection refused')
            if status != 201:
                return httpx.Response(status, json={'title': 'Error', 'status': status}, headers={'Content-Type': 'application/problem+json'})
        problem = self.check_registration(request)
        if problem is not None:
            return httpx.Response(400, json={'title': 'Bad Request', 'status': 400, 'detail': problem}, headers={'Content-Type': 'application/problem+json'})
        body = json.loads(request.content)
        self.counter += 1
        registration_id = 'reg-%d' % self.counter
        if self.exp_time is not None:
            body['expTime'] = self.exp_time
        self.registrations[registration_id] = body
        return httpx.Response(201, json=body, headers={'Location': '%s/registrations/%s' % (API, registration_id)})

    @staticmethod
    def check_registration(request):
        '''What a request to register has to be (TS 29.558 tables 8.1.2.2.3.1-2, 8.1.5.2.2-1, 8.1.5.2.3-1 and 8.1.5.2.5-1): None, or what is wrong'''
        if request.headers.get('content-type', '').split(';')[0] != 'application/json':
            return 'content type'
        try:
            body = json.loads(request.content)
        except ValueError:
            return 'not JSON'
        if not isinstance(body, dict) or set(body) - {'easProf', 'expTime', 'suppFeat'} or not isinstance(body.get('easProf'), dict):
            return 'EASRegistration'
        profile = body['easProf']
        if not isinstance(profile.get('easId'), str) or not profile['easId']:
            return 'easId'
        endpoint = profile.get('endPt')
        if not isinstance(endpoint, dict) or not set(endpoint) & {'fqdn', 'ipv4Addrs', 'ipv6Addrs', 'uri'} or set(endpoint) - {'fqdn', 'ipv4Addrs', 'ipv6Addrs', 'uri'}:
            return 'endPt'
        if 'fqdn' in endpoint and not FQDN.match(endpoint['fqdn']):
            return 'fqdn'
        if 'type' in profile and 'flexEasType' in profile:
            return 'type and flexEasType are exclusive'
        if 'status' in profile and 'statusVal' in profile:
            return 'status and statusVal are exclusive'
        if set(profile) - BASE_PROFILE_ATTRIBUTES:
            return 'attributes that need feature negotiation: %s' % sorted(set(profile) - BASE_PROFILE_ATTRIBUTES)
        return None

    def transport(self):
        return httpx.MockTransport(self.handler)

    def calls(self, method):
        return [r for r in self.requests if r.method == method and r.url.path != '/oauth2/token']


def registrar(ees, options=None, clock=None):
    ctx = FakeContext(options)
    result = edge.from_context(ctx, clock=clock or Clock(), transport=ees.transport())
    assert result is not None
    return result


def run(coro):
    return asyncio.run(coro)


def stamp(seconds):
    '''A DateTime of the API (RFC 3339, UTC)'''
    return datetime.fromtimestamp(seconds, timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


class Registration(unittest.TestCase):
    def test_an_as_without_an_ees_is_not_edge_enabled(self):
        # TS 26.501 clause 4.5.2 item 4 applies to an AS that is edge-enabled: the AS is that when the configuration names the EES
        self.assertIsNone(edge.from_context(FakeContext({})))
        self.assertIsNone(edge.from_context(FakeContext({(SECTION, 'ees_url'): '  '})))

    def test_an_edge_enabled_as_registers_itself_with_the_ees_69b0bbeff909(self):
        # TS 26.501 clause 4.5.2 item 4: "A 5GMS AS that is edge-enabled shall support EAS functionality including the EDGE-3 API for registration with the EES."
        # TS 29.558 clause 5.2.2.2.2: a POST to the "EAS Registrations" collection resource with the EASRegistration data structure
        ees = FakeEes()
        reg = registrar(ees)
        self.assertFalse(reg.registered)
        run(reg.step())
        posts = ees.calls('POST')
        self.assertEqual([str(r.url) for r in posts], [API + '/registrations'])
        self.assertTrue(reg.registered)
        self.assertEqual(reg.registration_uri, API + '/registrations/reg-1')
        self.assertEqual(list(ees.registrations), ['reg-1'])

    def test_the_registration_request_carries_the_eas_profile_69b0bbeff909(self):
        # TS 23.558 clause 8.4.3.2.2: "The request shall include the EAS profile"; table 8.2.4-1: the EASID and the EAS Endpoint are mandatory
        ees = FakeEes()
        run(registrar(ees).step())
        body = json.loads(ees.calls('POST')[0].content)
        self.assertEqual(set(body), {'easProf'})
        self.assertEqual(body['easProf']['easId'], 'urn:example:5gms-as')
        self.assertEqual(body['easProf']['endPt'], {'fqdn': 'as1.edge.example.net'})

    def test_the_eas_type_of_the_profile_is_5gms_as_unless_it_is_configured_69b0bbeff909(self):
        # TS 26.501 clause 8.1 step 15: "e.g. "5GMS AS" for EAS type"; TS 29.558 table 8.1.5.2.3-1 note 1: "type" and "flexEasType" are mutually exclusive
        ees = FakeEes()
        run(registrar(ees).step())
        profile = json.loads(ees.calls('POST')[0].content)['easProf']
        self.assertEqual(profile['flexEasType'], '5GMS AS')
        self.assertNotIn('type', profile)
        ees = FakeEes()
        run(registrar(ees, {**MINIMAL, (SECTION, 'eas_type'): 'Media delivery'}).step())
        self.assertEqual(json.loads(ees.calls('POST')[0].content)['easProf']['flexEasType'], 'Media delivery')

    def test_the_endpoint_has_one_of_the_addressing_parameters_69b0bbeff909(self):
        # TS 29.558 table 8.1.5.2.5-1 note: "One of the addressing parameters (fqdn, ipv4Addrs, ipv6Addrs, uri attributes) shall be included."
        ees = FakeEes()
        options = {(SECTION, 'ees_url'): EES, (SECTION, 'eas_id'): 'urn:example:5gms-as', (SECTION, 'endpoint_ipv4'): '192.0.2.10 192.0.2.11',
                   (SECTION, 'endpoint_ipv6'): '2001:db8::10', (SECTION, 'endpoint_uri'): 'https://as1.edge.example.net/m4d/'}
        run(registrar(ees, options).step())
        endpoint = json.loads(ees.calls('POST')[0].content)['easProf']['endPt']
        self.assertEqual(endpoint, {'ipv4Addrs': ['192.0.2.10', '192.0.2.11'], 'ipv6Addrs': ['2001:db8::10'], 'uri': 'https://as1.edge.example.net/m4d/'})
        for name, value in (('endpoint_ipv4', '2001:db8::1'), ('endpoint_ipv6', '192.0.2.1'), ('endpoint_fqdn', 'not a name'), ('endpoint_uri', 'no-scheme')):
            with self.subTest(option=name):
                with self.assertRaises(edge.EdgeConfigError):
                    edge.from_context(FakeContext({(SECTION, 'ees_url'): EES, (SECTION, 'eas_id'): 'x', (SECTION, name): value}))

    def test_the_eas_id_and_the_endpoint_are_mandatory_69b0bbeff909(self):
        # TS 23.558 table 8.2.4-1: "EASID | M" and "EAS Endpoint | M"; clause 8.4.3.2.2 pre-condition 1: the EAS has been configured with an EASID
        with self.assertRaises(edge.EdgeConfigError) as raised:
            edge.from_context(FakeContext({(SECTION, 'ees_url'): EES, (SECTION, 'endpoint_fqdn'): 'as1.edge.example.net'}))
        self.assertIn('eas_id', str(raised.exception))
        with self.assertRaises(edge.EdgeConfigError) as raised:
            edge.from_context(FakeContext({(SECTION, 'ees_url'): EES, (SECTION, 'eas_id'): 'urn:example:5gms-as'}))
        self.assertIn('endpoint', str(raised.exception))

    def test_the_interface_is_protected_by_tls_69b0bbeff909(self):
        # TS 29.558 clause 7.3: "to provide the interface protection over EDGE-3/6/9/10 interfaces, HTTP over TLS shall be used"
        with self.assertRaises(edge.EdgeConfigError) as raised:
            edge.from_context(FakeContext({**MINIMAL, (SECTION, 'ees_url'): 'http://ees.example.net'}))
        self.assertIn('TLS', str(raised.exception))
        self.assertIsNotNone(edge.from_context(FakeContext({**MINIMAL, (SECTION, 'ees_url'): 'https://ees.example.net/apiroot/'})))

    def test_the_api_root_of_the_ees_may_have_a_path_69b0bbeff909(self):
        # TS 29.558 clause 8.1.1: {apiRoot}/eees-easregistration/v1 with the apiRoot of clause 7.5
        paths = []

        def handler(request):
            paths.append(request.url.path)
            return httpx.Response(201, json={'easProf': {}}, headers={'Location': 'https://ees.example.net/apiroot/eees-easregistration/v1/registrations/r1'})
        reg = edge.from_context(FakeContext({**MINIMAL, (SECTION, 'ees_url'): 'https://ees.example.net/apiroot/'}), clock=Clock(), transport=httpx.MockTransport(handler))
        run(reg.step())
        self.assertEqual(paths, ['/apiroot/eees-easregistration/v1/registrations'])

    def test_the_as_deregisters_itself_at_exit_69b0bbeff909(self):
        # TS 29.558 clause 5.2.2.4.2: "To deregister itself from the EES, the service consumer shall send an HTTP DELETE request message to the EES
        # targeting the corresponding "Individual EAS Registration" resource"; TS 23.558 clause 8.4.3.2.4: the EAS de-registration procedure
        ees = FakeEes()
        reg = registrar(ees)
        run(reg.step())
        self.assertEqual(len(ees.registrations), 1)
        run(reg.stop())
        self.assertEqual([str(r.url) for r in ees.calls('DELETE')], [API + '/registrations/reg-1'])
        self.assertEqual(ees.registrations, {})
        self.assertFalse(reg.registered)

    def test_an_as_that_is_not_registered_has_nothing_to_deregister_69b0bbeff909(self):
        ees = FakeEes()
        reg = registrar(ees)
        run(reg.stop())
        self.assertEqual(ees.requests, [])

    def test_a_registration_that_the_ees_cannot_take_now_is_tried_again_69b0bbeff909(self):
        # TS 29.558 table 8.1.2.2.3.1-3 and the OpenAPI definition list 500, 503 and 429 for the POST; the EES that does not answer is tried again too.
        # The AS goes on serving media meanwhile: a failed step raises nothing
        ees = FakeEes()
        ees.post_answers = [503, 'down', 429, 500]
        clock = Clock()
        reg = registrar(ees, clock=clock)
        for _ in range(4):
            run(reg.step())
            self.assertFalse(reg.registered)
            # nothing is sent before the time of the next try
            sent = len(ees.requests)
            run(reg.step())
            self.assertEqual(len(ees.requests), sent)
            clock.now += 400
        run(reg.step())
        self.assertTrue(reg.registered)
        self.assertEqual(len(ees.registrations), 1)

    def test_the_retry_after_of_the_ees_is_obeyed_69b0bbeff909(self):
        clock = Clock()
        answers = [httpx.Response(503, headers={'Retry-After': '120'}, json={'title': 'busy', 'status': 503})]
        seen = []

        def handler(request):
            seen.append(clock.now)
            if answers:
                return answers.pop(0)
            return httpx.Response(201, json={'easProf': {}}, headers={'Location': API + '/registrations/r1'})
        reg = edge.from_context(FakeContext(), clock=clock, transport=httpx.MockTransport(handler))
        run(reg.step())
        clock.now += 60
        run(reg.step())
        self.assertEqual(len(seen), 1)
        clock.now += 61
        run(reg.step())
        self.assertEqual(len(seen), 2)
        self.assertTrue(reg.registered)

    def test_a_registration_that_the_ees_refuses_is_not_repeated_69b0bbeff909(self):
        # a 4xx answer (the profile is refused, the AS is not authorized) does not change by trying again: the AS waits for a new configuration
        ees = FakeEes()
        ees.post_answers = [403]
        clock = Clock()
        reg = registrar(ees, clock=clock)
        run(reg.step())
        clock.now += 100000
        run(reg.step())
        self.assertEqual(len(ees.calls('POST')), 1)
        self.assertFalse(reg.registered)

    def test_the_answer_without_a_location_is_not_a_registration_69b0bbeff909(self):
        # TS 29.558 table 8.1.2.2.3.1-4: "Location | string | M | 1"; without it the AS cannot update or deregister
        def handler(request):
            return httpx.Response(201, json={'easProf': {}})
        reg = edge.from_context(FakeContext(), clock=Clock(), transport=httpx.MockTransport(handler))
        run(reg.step())
        self.assertFalse(reg.registered)

    def test_a_relative_location_is_resolved_against_the_request_69b0bbeff909(self):
        def handler(request):
            return httpx.Response(201, json={'easProf': {}}, headers={'Location': '/eees-easregistration/v1/registrations/r1'})
        reg = edge.from_context(FakeContext(), clock=Clock(), transport=httpx.MockTransport(handler))
        run(reg.step())
        self.assertEqual(reg.registration_uri, API + '/registrations/r1')


class Renewal(unittest.TestCase):
    '''TS 29.558 clause 5.2.2.2.2: "If an expiration time was provided for the resource as part of the created resource representation in step 2b
    above, then to maintain the registration at the EES, the service consumer shall send a registration update request (as defined in clause
    5.2.2.3) to update the registration prior to the expiration time."'''
    def setUp(self):
        self.clock = Clock()
        self.ees = FakeEes()
        self.ees.exp_time = stamp(self.clock.now + 600)
        self.ctx = FakeContext()
        self.reg = edge.from_context(self.ctx, clock=self.clock, transport=self.ees.transport())
        run(self.reg.step())
        self.assertTrue(self.reg.registered)
        self.start = self.clock.now

    def step(self, seconds=0):
        self.clock.now += seconds
        run(self.reg.step())

    def updates(self):
        return self.ees.calls('PUT') + self.ees.calls('PATCH')

    def test_the_registration_is_renewed_before_it_expires_69b0bbeff909(self):
        # the registration expires 600 s after it was made: the AS asks for a new expiration time half-way
        self.step(299)
        self.assertEqual(self.updates(), [])
        self.step(2)
        patches = self.ees.calls('PATCH')
        self.assertEqual([str(r.url) for r in patches], [API + '/registrations/reg-1'])
        # TS 29.558 clause 5.2.2.3.2 and table 8.1.5.2.6-1: the EASRegistrationPatch with the expiration time, which the AS proposes
        self.assertEqual(patches[0].headers['content-type'], 'application/merge-patch+json')
        self.assertEqual(json.loads(patches[0].content), {'expTime': stamp(self.start + 301 + 600)})
        self.assertTrue(self.reg.registered)

    def test_the_registration_is_renewed_again_and_again_69b0bbeff909(self):
        for _ in range(5):
            self.step(301)
        self.assertEqual(len(self.ees.calls('PATCH')), 5)
        self.assertEqual(self.ees.calls('POST')[1:], [])

    def test_the_expiration_time_that_the_ees_chooses_is_kept_69b0bbeff909(self):
        # TS 23.558 table 8.4.3.3.5-1: the EES may answer the update with the expiration time of the updated registration (200 with the resource)
        self.ees.update_with_body = True
        self.ees.exp_time_on_update = stamp(self.start + 301 + 100)
        self.step(301)
        self.assertEqual(len(self.ees.calls('PATCH')), 1)
        self.step(49)
        self.assertEqual(len(self.ees.calls('PATCH')), 1)
        self.step(2)
        self.assertEqual(len(self.ees.calls('PATCH')), 2)

    def test_a_registration_that_does_not_expire_is_not_renewed_69b0bbeff909(self):
        # TS 23.558 table 8.4.3.3.3-1: "If the Expiration time IE is not included, it indicates that the registration never expires."
        ees = FakeEes()
        reg = edge.from_context(FakeContext(), clock=self.clock, transport=ees.transport())
        run(reg.step())
        self.clock.now += 10 ** 7
        run(reg.step())
        self.assertEqual(ees.calls('PATCH') + ees.calls('PUT'), [])
        self.assertTrue(reg.registered)

    def test_the_as_may_propose_the_expiration_time_69b0bbeff909(self):
        # TS 23.558 clause 8.4.3.2.2: the request "may include proposed expiration time for the registration"
        ees = FakeEes()
        reg = edge.from_context(FakeContext({**MINIMAL, (SECTION, 'registration_lifetime'): '900'}), clock=self.clock, transport=ees.transport())
        run(reg.step())
        self.assertEqual(json.loads(ees.calls('POST')[0].content)['expTime'], stamp(self.clock.now + 900))
        for value in ('0', '-5', 'soon'):
            with self.subTest(value=value):
                with self.assertRaises(edge.EdgeConfigError):
                    edge.from_context(FakeContext({**MINIMAL, (SECTION, 'registration_lifetime'): value}))

    def test_a_renewal_that_fails_is_tried_again_before_the_expiration_69b0bbeff909(self):
        self.ees.update_answers = [503, 'down']
        self.step(301)
        self.assertEqual(len(self.ees.calls('PATCH')), 1)
        self.step(1)
        self.assertEqual(len(self.ees.calls('PATCH')), 1)
        self.step(5)
        self.assertEqual(len(self.ees.calls('PATCH')), 2)
        self.step(10)
        self.assertEqual(len(self.ees.calls('PATCH')), 3)
        self.assertTrue(self.reg.registered)
        # taken at last: the next renewal is half the new lifetime away
        self.step(299)
        self.assertEqual(len(self.ees.calls('PATCH')), 3)

    def test_a_renewal_that_the_ees_refuses_is_not_repeated_and_the_registration_is_made_again_after_it_expired_69b0bbeff909(self):
        self.ees.update_answers = [400]
        self.step(301)
        self.step(100)
        self.assertEqual(len(self.ees.calls('PATCH')), 1)
        self.ees.registrations.clear()
        self.step(200)
        self.assertEqual(len(self.ees.calls('PATCH')), 1)
        self.assertEqual(len(self.ees.calls('POST')), 2)
        self.assertTrue(self.reg.registered)

    def test_a_registration_that_the_ees_does_not_know_any_more_is_made_again_69b0bbeff909(self):
        # a 404 answer: the EES deleted the "Individual EAS Registration" resource
        self.ees.registrations.clear()
        self.step(301)
        self.assertEqual(len(self.ees.calls('POST')), 2)
        self.assertTrue(self.reg.registered)
        self.assertEqual(self.reg.registration_uri, API + '/registrations/reg-2')

    def test_a_registration_that_expired_is_made_again_69b0bbeff909(self):
        # "If the registration update request is not sent before the expiry time, then the EES shall delete the corresponding "Individual EAS
        # Registration" resource": the AS that could not renew in time registers again
        self.ees.update_answers = [503] * 50
        self.step(301)
        self.assertEqual(len(self.ees.calls('POST')), 1)
        self.ees.registrations.clear()
        self.step(400)
        self.assertEqual(len(self.ees.calls('POST')), 2)
        self.assertTrue(self.reg.registered)

    def test_the_deregistration_goes_to_the_registration_that_stands_69b0bbeff909(self):
        self.ees.registrations.clear()
        self.step(301)
        run(self.reg.stop())
        self.assertEqual([str(r.url) for r in self.ees.calls('DELETE')], [API + '/registrations/reg-2'])


class ProfileUpdate(unittest.TestCase):
    '''TS 23.558 clause 8.4.3.1: "If there is a change in the requirements or the information of an EAS, it uses the EAS registration update
    procedure to update the EES."; TS 29.558 clause 5.2.2.3.2: an HTTP PUT with the EASRegistration data structure'''
    def setUp(self):
        self.clock = Clock()
        self.ees = FakeEes()
        self.ctx = FakeContext()
        self.reg = edge.from_context(self.ctx, clock=self.clock, transport=self.ees.transport())
        run(self.reg.step())
        self.assertTrue(self.reg.registered)

    def step(self, seconds=10):
        self.clock.now += seconds
        run(self.reg.step())

    def test_a_profile_that_changed_is_sent_by_put_69b0bbeff909(self):
        self.ctx.options[(SECTION, 'endpoint_ipv4')] = '192.0.2.50'
        self.ctx.options[(SECTION, 'eas_type')] = 'Media delivery'
        self.step()
        puts = self.ees.calls('PUT')
        self.assertEqual([str(r.url) for r in puts], [API + '/registrations/reg-1'])
        self.assertEqual(puts[0].headers['content-type'], 'application/json')
        self.assertEqual(json.loads(puts[0].content), {'easProf': {'easId': 'urn:example:5gms-as', 'flexEasType': 'Media delivery',
                                                                  'endPt': {'fqdn': 'as1.edge.example.net', 'ipv4Addrs': ['192.0.2.50']}}})
        self.assertEqual(self.ees.registrations['reg-1']['easProf']['endPt']['ipv4Addrs'], ['192.0.2.50'])
        # what the EES holds is the profile now: nothing more is sent
        self.step()
        self.assertEqual(len(self.ees.calls('PUT')), 1)

    def test_a_profile_that_did_not_change_is_not_sent_69b0bbeff909(self):
        self.step(1000)
        self.assertEqual(self.ees.calls('PUT') + self.ees.calls('PATCH'), [])

    def test_the_update_answered_with_the_resource_is_taken_too_69b0bbeff909(self):
        # TS 29.558 clause 5.2.2.3.2: "an HTTP "200 OK" status code with the response body including a representation of the updated resource"
        self.ees.update_with_body = True
        self.ctx.options[(SECTION, 'endpoint_ipv4')] = '192.0.2.50'
        self.step()
        self.step()
        self.assertEqual(len(self.ees.calls('PUT')), 1)

    def test_the_update_keeps_the_expiration_time_that_the_as_knows_69b0bbeff909(self):
        # an EASRegistration without expTime means that the registration never expires (table 8.1.5.2.2-1): the AS that holds a registration with
        # an expiration time proposes one again
        ees = FakeEes()
        ees.exp_time = stamp(self.clock.now + 600)
        ctx = FakeContext()
        reg = edge.from_context(ctx, clock=self.clock, transport=ees.transport())
        run(reg.step())
        ctx.options[(SECTION, 'endpoint_ipv4')] = '192.0.2.50'
        self.clock.now += 10
        run(reg.step())
        self.assertEqual(json.loads(ees.calls('PUT')[0].content)['expTime'], stamp(self.clock.now + 600))

    def test_the_easid_is_not_replaced_so_a_new_one_is_a_new_registration_69b0bbeff909(self):
        # TS 29.558 clause 5.2.2.3.2: "This request shall not replace the "easId" attribute of the existing resource."
        self.ctx.options[(SECTION, 'eas_id')] = 'urn:example:another'
        self.step()
        self.assertEqual(self.ees.calls('PUT'), [])
        self.assertEqual([str(r.url) for r in self.ees.calls('DELETE')], [API + '/registrations/reg-1'])
        self.assertEqual({r['easProf']['easId'] for r in self.ees.registrations.values()}, {'urn:example:another'})
        self.assertEqual(self.reg.registration_uri, API + '/registrations/reg-2')

    def test_an_update_that_the_ees_refuses_is_not_repeated_until_the_configuration_changes_again_69b0bbeff909(self):
        self.ees.update_answers = [400]
        self.ctx.options[(SECTION, 'endpoint_ipv4')] = '192.0.2.50'
        self.step()
        self.step(1000)
        self.assertEqual(len(self.ees.calls('PUT')), 1)
        self.assertTrue(self.reg.registered)
        self.ctx.options[(SECTION, 'endpoint_ipv4')] = '192.0.2.51'
        self.step()
        self.assertEqual(len(self.ees.calls('PUT')), 2)
        self.assertEqual(self.ees.registrations['reg-1']['easProf']['endPt']['ipv4Addrs'], ['192.0.2.51'])

    def test_an_update_that_fails_is_tried_again_69b0bbeff909(self):
        self.ees.update_answers = [503, 'down']
        self.ctx.options[(SECTION, 'endpoint_ipv4')] = '192.0.2.50'
        self.step()
        self.step(5)
        self.step(10)
        self.assertEqual(len(self.ees.calls('PUT')), 3)
        self.assertEqual(self.ees.registrations['reg-1']['easProf']['endPt']['ipv4Addrs'], ['192.0.2.50'])

    def test_a_registration_that_the_ees_does_not_know_any_more_is_made_again_with_the_new_profile_69b0bbeff909(self):
        self.ees.registrations.clear()
        self.ctx.options[(SECTION, 'endpoint_ipv4')] = '192.0.2.50'
        self.step()
        self.assertEqual(len(self.ees.calls('POST')), 2)
        self.assertEqual(json.loads(self.ees.calls('POST')[1].content)['easProf']['endPt']['ipv4Addrs'], ['192.0.2.50'])

    def test_a_configuration_that_is_not_usable_keeps_the_profile_that_stands_69b0bbeff909(self):
        self.ctx.options[(SECTION, 'endpoint_ipv4')] = 'not an address'
        with self.assertLogs('EasRegistrar', level='WARNING') as logged:
            self.step()
            self.step()
        self.assertEqual(len(logged.records), 1)
        self.assertEqual(self.ees.calls('PUT'), [])
        self.assertTrue(self.reg.registered)

    def test_the_ees_and_the_credentials_are_read_at_the_start_only_69b0bbeff909(self):
        self.ctx.options[(SECTION, 'ees_url')] = 'https://another.example.net'
        with self.assertLogs('EasRegistrar', level='WARNING') as logged:
            self.step()
        self.assertIn('restart', logged.output[0])
        self.assertEqual(self.ees.calls('PUT'), [])

    def test_a_registration_that_was_refused_is_tried_again_with_a_new_profile_69b0bbeff909(self):
        ees = FakeEes()
        ees.post_answers = [403]
        ctx = FakeContext()
        reg = edge.from_context(ctx, clock=self.clock, transport=ees.transport())
        run(reg.step())
        self.clock.now += 100
        run(reg.step())
        self.assertEqual(len(ees.calls('POST')), 1)
        ctx.options[(SECTION, 'endpoint_ipv4')] = '192.0.2.50'
        self.clock.now += 10
        run(reg.step())
        self.assertEqual(len(ees.calls('POST')), 2)
        self.assertTrue(reg.registered)


class Profile(unittest.TestCase):
    def profile_file(self, content):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        path = os.path.join(directory.name, 'eas-profile.json')
        with open(path, 'w') as fh:
            fh.write(content if isinstance(content, str) else json.dumps(content))
        return path

    def registered_profile(self, options):
        ees = FakeEes()
        run(registrar(ees, options).step())
        return json.loads(ees.calls('POST')[0].content)['easProf']

    def test_the_other_attributes_of_the_profile_come_from_a_file_69b0bbeff909(self):
        # TS 23.558 table 8.2.4-1 and TS 29.558 table 8.1.5.2.3-1: the optional attributes of the EAS Profile, in the JSON of the API
        attributes = {'easFeats': ['live', 'vod'], 'svcKpi': {'maxRespTime': 50, 'connBand': '100 Mbps'}, 'permLvl': ['GOLD'], 'provId': 'provider-1',
                      'scheds': [{'dayOfWeek': 1, 'timeOfDayStart': '08:00:00Z', 'timeOfDayEnd': '20:00:00Z'}], 'avlRep': 30, 'svcContSupp': ['EXE_ACT']}
        profile = self.registered_profile({**MINIMAL, (SECTION, 'eas_profile_file'): self.profile_file(attributes)})
        self.assertEqual({k: v for k, v in profile.items() if k in attributes}, attributes)
        self.assertEqual(profile['easId'], 'urn:example:5gms-as')
        self.assertEqual(profile['endPt'], {'fqdn': 'as1.edge.example.net'})

    def test_the_options_prevail_over_the_file_69b0bbeff909(self):
        path = self.profile_file({'easId': 'from-file', 'endPt': {'fqdn': 'file.edge.example.net', 'uri': 'https://file.edge.example.net/'}, 'flexEasType': 'other'})
        profile = self.registered_profile({(SECTION, 'ees_url'): EES, (SECTION, 'eas_profile_file'): path, (SECTION, 'eas_id'): 'from-option',
                                           (SECTION, 'endpoint_fqdn'): 'option.edge.example.net', (SECTION, 'eas_type'): 'from-option-type'})
        self.assertEqual(profile, {'easId': 'from-option', 'endPt': {'fqdn': 'option.edge.example.net', 'uri': 'https://file.edge.example.net/'},
                                   'flexEasType': 'from-option-type'})

    def test_the_file_may_say_the_type_with_the_standardized_values_69b0bbeff909(self):
        # TS 29.558 table 8.1.5.2.3-1 note 1: "type" and "flexEasType" are exclusive, so the 5GMS AS type is not added to a type that the file gives
        profile = self.registered_profile({**MINIMAL, (SECTION, 'eas_profile_file'): self.profile_file({'type': 'APP_ENABLER'})})
        self.assertEqual(profile['type'], 'APP_ENABLER')
        self.assertNotIn('flexEasType', profile)
        with self.assertRaises(edge.EdgeConfigError):
            registrar(FakeEes(), {**MINIMAL, (SECTION, 'eas_profile_file'): self.profile_file({'type': 'APP_ENABLER', 'flexEasType': 'x'})})

    def test_an_attribute_that_needs_feature_negotiation_is_refused_69b0bbeff909(self):
        # TS 29.558 clause 8.1.7 (table 8.1.7-1) and table 8.1.5.2.3-1: allowedPlmnIds belongs to EdgeApp_3; the AS does not negotiate features
        for attribute, value in (('allowedPlmnIds', [{'mcc': '001', 'mnc': '01'}]), ('genCtxDur', 10), ('easSyncSupp', True), ('statusVal', 'ENABLED')):
            with self.subTest(attribute=attribute):
                with self.assertRaises(edge.EdgeConfigError) as raised:
                    registrar(FakeEes(), {**MINIMAL, (SECTION, 'eas_profile_file'): self.profile_file({attribute: value})})
                self.assertIn('feature', str(raised.exception))

    def test_a_profile_that_is_not_one_is_refused_69b0bbeff909(self):
        for content in ('not json', '[]', {'nonsense': 1}, {'easFeats': []}, {'permLvl': ['PLATINUM']}, {'avlRep': -1}, {'type': 'FOO'}, {'endPt': 'x'},
                        {'status': 'x', 'statusVal': 'ENABLED'}):
            with self.subTest(content=content):
                with self.assertRaises(edge.EdgeConfigError):
                    edge.from_context(FakeContext({**MINIMAL, (SECTION, 'eas_profile_file'): self.profile_file(content)}))
        with self.assertRaises(edge.EdgeConfigError):
            edge.from_context(FakeContext({**MINIMAL, (SECTION, 'eas_profile_file'): '/nonexistent/eas-profile.json'}))


def edge_resources_configuration(**requirements):
    '''An Edge Resources Configuration resource as the AF holds it (TS 26.510 V19.2.0 clause 8.6.3.1)'''
    return {'edgeResourcesConfigurationId': 'erc-1', 'edgeManagementMode': 'EM_AF_DRIVEN', 'easRequirements': requirements}


class EdgeResourcesConfiguration(unittest.TestCase):
    '''TS 26.510 V19.2.0 clauses 8.8.3.1 (Content Hosting Configuration), 8.9.3.1 (Content Publishing Configuration) and 8.10.3.1 (RTC Configuration):
    edgeResourcesConfigurationId "indicates that the Media AS supporting this ... shall be realised as a set of one or more EAS instances configured
    per the referenced resource". The AS instance that is an EAS is configured per the Edge Resources Configuration: its EAS Profile is made from the
    requirements of the resource (clause 8.6.3.3: "Requirements on the EAS Profile used by the Media AF or by the EEC to discover and select one or
    more Media EAS instances").'''
    def erc_file(self, content):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        path = os.path.join(directory.name, 'edge-resources.json')
        with open(path, 'w') as fh:
            fh.write(content if isinstance(content, str) else json.dumps(content))
        return path

    def registered_profile(self, resource, **options):
        ees = FakeEes()
        base = {(SECTION, 'ees_url'): EES, (SECTION, 'endpoint_fqdn'): 'as1.edge.example.net',
                (SECTION, 'edge_resources_configuration_file'): self.erc_file(resource)}
        base.update({(SECTION, k): v for k, v in options.items()})
        run(registrar(ees, base).step())
        return json.loads(ees.calls('POST')[0].content)['easProf']

    def test_the_requirements_of_the_resource_are_the_attributes_of_the_profile_59da2c513744_736918b4e8ee_e0a0aaa6949a_5387b017dcf7(self):
        requirements = {'easId': 'urn:example:media-eas', 'easType': 'Media delivery', 'easFeatures': ['live', 'vod'],
                        'serviceKpi': {'maxRespTime': 20, 'avail': 99}, 'serviceArea': {'geoArs': [{'shape': 'POINT', 'point': {'lon': 6.1, 'lat': 46.2}}]},
                        'serviceAvailabilitySchedule': [{'dayOfWeek': 3, 'timeOfDayStart': '06:00:00Z', 'timeOfDayEnd': '23:00:00Z'}],
                        'serviceContinuityScenarios': ['EXE_ACT', 'EXE_INAC']}
        profile = self.registered_profile(edge_resources_configuration(**requirements))
        self.assertEqual(profile, {'easId': 'urn:example:media-eas', 'flexEasType': 'Media delivery', 'easFeats': ['live', 'vod'],
                                   'svcKpi': {'maxRespTime': 20, 'avail': 99}, 'svcArea': {'geoServAr': requirements['serviceArea']},
                                   'scheds': requirements['serviceAvailabilitySchedule'], 'svcContSupp': ['EXE_ACT', 'EXE_INAC'],
                                   'endPt': {'fqdn': 'as1.edge.example.net'}})

    def test_the_type_is_5gms_as_when_the_resource_does_not_say_59da2c513744_736918b4e8ee_e0a0aaa6949a(self):
        profile = self.registered_profile(edge_resources_configuration(easId='urn:example:media-eas'))
        self.assertEqual(profile['flexEasType'], '5GMS AS')

    def test_the_continuity_of_both_names_of_the_openapi_definition_is_taken_59da2c513744_736918b4e8ee_e0a0aaa6949a(self):
        # the text of clause 8.6.3.3 names serviceContinuityScenarios; the OpenAPI definition TS26510_Maf_Provisioning_EdgeResources.yaml has that and
        # serviceContinuitySupport, both with the ACRScenario of TS 29.558
        profile = self.registered_profile(edge_resources_configuration(easId='x', serviceContinuityScenarios=['EXE_ACT'],
                                                                       serviceContinuitySupport=['EXE_ACT', 'EXE_INAC']))
        self.assertEqual(profile['svcContSupp'], ['EXE_ACT', 'EXE_INAC'])

    def test_what_the_instance_is_configured_with_completes_the_resource_59da2c513744_736918b4e8ee_e0a0aaa6949a(self):
        # the requirements do not name the provider of this instance; the file of the profile gives it
        path = self.erc_file({'provId': 'provider-1', 'easFeats': ['live', 'vod', 'dvr']})
        profile = self.registered_profile(edge_resources_configuration(easId='urn:example:media-eas', easFeatures=['live', 'vod'], easProviderIds=['provider-1']),
                                          eas_profile_file=path)
        self.assertEqual(profile['provId'], 'provider-1')
        self.assertEqual(profile['easFeats'], ['live', 'vod', 'dvr'])

    def test_an_instance_that_does_not_meet_the_resource_does_not_register_59da2c513744_736918b4e8ee_e0a0aaa6949a(self):
        resource = edge_resources_configuration(easId='urn:example:media-eas', easType='Media delivery', easProviderIds=['provider-1'])
        other_file = self.erc_file({'provId': 'provider-2'})
        for name, options in (('another EASID', {'eas_id': 'urn:example:other'}), ('another type', {'eas_type': 'Other type'}),
                              ('a provider that is not acceptable', {'eas_profile_file': other_file})):
            with self.subTest(name):
                with self.assertRaises(edge.EdgeConfigError) as raised:
                    self.registered_profile(resource, **options)
                self.assertIn('requirement', str(raised.exception))
        # the same values as the resource's are fine
        self.registered_profile(resource, eas_id='urn:example:media-eas', eas_type='Media delivery')

    def test_a_resource_that_is_not_one_is_refused_59da2c513744_736918b4e8ee_e0a0aaa6949a(self):
        for content in ('not json', '[]', {'edgeManagementMode': 'EM_AF_DRIVEN'}, {'easRequirements': []}, {'easRequirements': {'easFeatures': []}},
                        {'easRequirements': {'nonsense': 1}}, {'easRequirements': {'easId': 5}}, {'easRequirements': {'easProviderIds': 'x'}}):
            with self.subTest(content=content):
                with self.assertRaises(edge.EdgeConfigError):
                    self.registered_profile(content)
        with self.assertRaises(edge.EdgeConfigError):
            edge.from_context(FakeContext({**MINIMAL, (SECTION, 'edge_resources_configuration_file'): '/nonexistent/edge-resources.json'}))

    def test_a_change_of_the_resource_is_sent_as_an_update_59da2c513744_736918b4e8ee_e0a0aaa6949a(self):
        ees = FakeEes()
        clock = Clock()
        path = self.erc_file(edge_resources_configuration(easId='urn:example:media-eas', easFeatures=['live']))
        ctx = FakeContext({(SECTION, 'ees_url'): EES, (SECTION, 'endpoint_fqdn'): 'as1.edge.example.net', (SECTION, 'edge_resources_configuration_file'): path})
        reg = edge.from_context(ctx, clock=clock, transport=ees.transport())
        run(reg.step())
        with open(path, 'w') as fh:
            json.dump(edge_resources_configuration(easId='urn:example:media-eas', easFeatures=['live', 'vod']), fh)
        clock.now += 10
        run(reg.step())
        self.assertEqual(json.loads(ees.calls('PUT')[0].content)['easProf']['easFeats'], ['live', 'vod'])


class DistributionWithEdgeResources(unittest.TestCase):
    '''M3: what the AS does with a distribution that names an Edge Resources Configuration (TS 26.510 clause 8.8.3.1)'''
    def context(self, edge_enabled):
        from rt_5gms_as.context import Context
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        path = os.path.join(d.name, 'as.conf')
        with open(path, 'w') as fh:
            fh.write(ConfigurationFile.BASE.format(d=d.name) + (ConfigurationFile.EDGE.format(ees=EES) if edge_enabled else ''))
        ctx = Context(path)
        ctx.setAppLog(logging.getLogger('test'))
        return ctx

    @staticmethod
    def chc(edge_id):
        from rt_5gms_as.openapi_5g.models.application_server_content_hosting_configuration import ApplicationServerContentHostingConfiguration as CHC
        from tests.unit.test_ingest_base_query import chc_dict
        body = chc_dict('http://origin.example.com/p')
        if edge_id is not None:
            body['distributionConfigurations'][0]['edgeResourcesConfigurationId'] = edge_id
        return CHC.model_validate(body)

    def test_an_as_that_is_not_edge_enabled_does_not_support_a_distribution_that_needs_eas_instances_59da2c513744_736918b4e8ee_e0a0aaa6949a(self):
        from rt_5gms_as.context import Context
        ctx = self.context(False)
        self.assertFalse(ctx.edgeEnabled())
        with self.assertRaises(Context.ConfigError) as raised:
            ctx.addContentHostingConfiguration('chc-1', self.chc('erc-1'))
        self.assertIn('edge-enabled', str(raised.exception))
        self.assertFalse(ctx.haveContentHostingConfiguration('chc-1'))

    def test_an_edge_enabled_as_supports_it_59da2c513744_736918b4e8ee_e0a0aaa6949a(self):
        ctx = self.context(True)
        self.assertTrue(ctx.edgeEnabled())
        ctx.addContentHostingConfiguration('chc-1', self.chc('erc-1'))
        self.assertTrue(ctx.haveContentHostingConfiguration('chc-1'))

    def test_a_distribution_without_the_reference_is_supported_by_any_as_59da2c513744_736918b4e8ee_e0a0aaa6949a(self):
        for edge_enabled in (False, True):
            with self.subTest(edge_enabled=edge_enabled):
                ctx = self.context(edge_enabled)
                ctx.addContentHostingConfiguration('chc-1', self.chc(None))
                self.assertTrue(ctx.haveContentHostingConfiguration('chc-1'))


class FakeProxy(object):
    '''A web proxy that does nothing, and keeps what the AS did to it'''
    def __init__(self, events):
        self.events = events

    def name(self):
        return 'fake'

    async def writeConfiguration(self):
        return True

    async def startDaemon(self):
        self.events.append('proxy started')
        return True

    async def wait(self):
        await asyncio.Event().wait()

    async def stopDaemon(self):
        self.events.append('proxy stopped')
        return True

    async def tidyConfiguration(self):
        return True

    def rapidStarts(self):
        return 0

    def daemonRunning(self):
        return True


class Application(unittest.TestCase):
    '''The application: the AS registers when it serves and deregisters at exit, before its web proxy is stopped'''
    def run_app(self, with_edge):
        import socket
        from unittest import mock
        from rt_5gms_as import app
        from rt_5gms_as.context import Context
        with socket.socket() as probe:
            probe.bind(('127.0.0.1', 0))
            port = probe.getsockname()[1]
        events = []
        ees = FakeEes()
        handler = ees.handler

        def recording(request):
            events.append('EES %s' % request.method)
            return handler(request)
        ees.handler = recording
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, 'as.conf')
            with open(path, 'w') as fh:
                fh.write(ConfigurationFile.BASE.format(d=d) + 'm3_listen = 127.0.0.1\nm3_port = %d\n' % port + (ConfigurationFile.EDGE.format(ees=EES) if with_edge else ''))
            ctx = Context(path)
            ctx.setAppLog(logging.getLogger('test'))
            ctx.setWebProxy(FakeProxy(events))
            original = edge.from_context

            async def scenario():
                task = asyncio.ensure_future(getattr(app, '__app')(ctx))
                for _ in range(100):
                    await asyncio.sleep(0.05)
                    if not with_edge or ees.registrations:
                        break
                # the AS serves: it is exited as a signal would exit it
                ctx.exitWithReturnCode(0)
                return await asyncio.wait_for(task, 10)
            with mock.patch.object(app.edge, 'from_context', lambda context: original(context, transport=ees.transport())):
                code = asyncio.run(scenario())
        return code, events, ees

    def test_the_as_registers_while_it_serves_and_deregisters_before_the_proxy_stops_69b0bbeff909(self):
        code, events, ees = self.run_app(True)
        self.assertEqual(code, 0)
        self.assertEqual(events, ['proxy started', 'EES POST', 'EES DELETE', 'proxy stopped'])
        self.assertEqual(ees.registrations, {})

    def test_an_as_that_is_not_edge_enabled_does_not_talk_to_an_ees_69b0bbeff909(self):
        code, events, ees = self.run_app(False)
        self.assertEqual(code, 0)
        self.assertEqual(events, ['proxy started', 'proxy stopped'])

    def test_a_section_that_is_not_usable_stops_the_start_69b0bbeff909(self):
        from rt_5gms_as import app
        from rt_5gms_as.context import Context
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, 'as.conf')
            with open(path, 'w') as fh:
                fh.write(ConfigurationFile.BASE.format(d=d) + '[5gms_as.edge]\nees_url = http://ees.example.net\n')
            ctx = Context(path)
            ctx.setAppLog(logging.getLogger('test'))
            events = []
            ctx.setWebProxy(FakeProxy(events))
            with self.assertLogs('test', level='ERROR') as logged:
                self.assertEqual(asyncio.run(getattr(app, '__app')(ctx)), 1)
            self.assertIn('TLS', logged.output[0])
            self.assertEqual(events, [])


class Credentials(unittest.TestCase):
    def test_the_as_presents_the_token_that_it_was_given_69b0bbeff909(self):
        # the OpenAPI definition of the API: security is none or oAuth2ClientCredentials (client credentials grant, RFC 6749 clause 4.4)
        ees = FakeEes()
        ees.token = 'tok-1'
        options = {**MINIMAL, (SECTION, 'oauth_client_id'): 'as1', (SECTION, 'oauth_client_secret'): 's3cret', (SECTION, 'oauth_token_url'): EES + '/oauth2/token'}
        reg = registrar(ees, options)
        run(reg.step())
        self.assertTrue(reg.registered)
        self.assertEqual(ees.calls('POST')[0].headers['authorization'], 'Bearer tok-1')

    def test_without_credentials_the_as_sends_no_token_69b0bbeff909(self):
        ees = FakeEes()
        run(registrar(ees).step())
        self.assertNotIn('authorization', ees.calls('POST')[0].headers)

    def test_the_tls_files_have_to_be_usable_69b0bbeff909(self):
        # a certification authority or a client certificate that cannot be read stops the start, instead of a registration that fails later
        for option in ('ca_file', 'client_certificate_file'):
            with self.subTest(option=option):
                with self.assertRaises(edge.EdgeConfigError):
                    edge.from_context(FakeContext({**MINIMAL, (SECTION, option): '/nonexistent/file.pem'}))

    def test_the_token_endpoint_has_to_be_named_69b0bbeff909(self):
        # "tokenUrl: '{tokenUrl}'" in the OpenAPI definition: no text gives the address of the authorization server, so it is not guessed
        with self.assertRaises(edge.EdgeConfigError):
            edge.from_context(FakeContext({**MINIMAL, (SECTION, 'oauth_client_id'): 'as1'}))


class ConfigurationFile(unittest.TestCase):
    BASE = '''[DEFAULT]
log_dir = {d}/log
run_dir = {d}/run
[5gms_as]
cache_dir = {d}/as/cache
certificates_cache = {d}/as/certificates
'''
    EDGE = '''[5gms_as.edge]
ees_url = {ees}
eas_id = urn:example:5gms-as
endpoint_fqdn = as1.edge.example.net
endpoint_ipv4 = 192.0.2.10, 192.0.2.11
'''

    def context(self, with_edge):
        from rt_5gms_as.context import Context
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        path = os.path.join(d.name, 'as.conf')
        with open(path, 'w') as fh:
            fh.write(self.BASE.format(d=d.name) + (self.EDGE.format(ees=EES) if with_edge else ''))
        ctx = Context(path)
        ctx.setAppLog(logging.getLogger('test'))
        return ctx

    def test_the_section_of_the_configuration_file_makes_the_as_edge_enabled_69b0bbeff909_641f06587d92(self):
        # the section 5gms_as.edge of a real configuration file, read through the Context of the AS
        ees = FakeEes()
        reg = edge.from_context(self.context(True), clock=Clock(), transport=ees.transport())
        run(reg.step())
        self.assertTrue(reg.registered)
        self.assertEqual(json.loads(ees.calls('POST')[0].content)['easProf']['endPt'], {'fqdn': 'as1.edge.example.net', 'ipv4Addrs': ['192.0.2.10', '192.0.2.11']})

    def test_without_the_section_the_as_is_not_edge_enabled_69b0bbeff909(self):
        self.assertIsNone(edge.from_context(self.context(False)))


if __name__ == '__main__':
    unittest.main()
