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
        if request.method == 'DELETE':
            if registration is None:
                return httpx.Response(404, json={'title': 'Not Found', 'status': 404})
            del self.registrations[match.group(1)]
            return httpx.Response(204)
        return httpx.Response(405)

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

    def test_the_section_of_the_configuration_file_makes_the_as_edge_enabled_69b0bbeff909(self):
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
