'''Tests of the 5GMS AS as API invoker of the Maf_SessionHandling API of the 5GMS AF at M3 with CAPIF: the onboarding at CAPIF-1e, the discovery of the API,
the negotiation of the security method, the initiation of the authentication at the API exposing function and the access token of the CAPIF core function
(TS 29.222 clauses 5.5.2.2.2, 5.2.2.2.2, 5.6.2.2.2, 6.2.2.2.2 and 5.6.2.3.2). Case 72da2359668d of ProjectTrackers issue 515 (TS 26.501 clause 4.11.2.4:
the 5GMS AS presents an access token that the CAPIF core function issued). The AS is tested against test doubles of the CAPIF core function and of the
5GMS AF only.'''
import asyncio
import json
import os
import time
import unittest
import urllib.parse

import httpx

from rt_5gms_as import capif, capif_invoker, m3d
from tests.unit.capif_support import CcfDouble, Directory, Key, HAVE_OPENSSL, capif_options
from tests.unit.test_oauth import FakeContext

AF = 'http://af.example:7777'
API = '3gpp-maf-session-handling'


def run(coroutine):
    return asyncio.run(coroutine)


class AfDouble(object):
    '''The AEF_Security_API and the Maf_SessionHandling API of the 5GMS AF as far as the invoker reaches them'''
    def __init__(self, ccf):
        self.requests = []
        self.check_status = 200
        self.ccf = ccf

    def handle(self, request):
        self.requests.append((request.method, request.url.path, dict(request.headers), request.content.decode()))
        if request.url.path == '/aef-security/v1/check-authentication':
            return httpx.Response(self.check_status, json={'supportedFeatures': '0'})
        return httpx.Response(200, json={})


class Fixture(object):
    def __init__(self, directory, key, **options):
        self.ccf = CcfDouble()
        self.ccf.signing_key = key
        self.af = AfDouble(self.ccf)
        # the AF as published at the core function
        self.ccf.published['api-9'] = {'apiName': API, 'apiId': 'api-9', 'aefProfiles': [{
            'aefId': 'aef-af', 'versions': [{'apiVersion': 'v1'}], 'securityMethods': ['OAUTH'],
            'interfaceDescriptions': [{'fqdn': 'af.example', 'port': 7777, 'securityMethods': ['OAUTH']}]}]}
        for name in ('invoker_public_key', 'invoker_private_key'):
            with open(os.path.join(directory, name), 'w') as f:
                f.write('-----BEGIN PUBLIC KEY-----\nMFkw\n-----END PUBLIC KEY-----\n')
        self.options = capif_options(directory, key.public_path, invoker_notification_destination='http://as.example/notify', invoker_onboarding_credential='onboard-me',
                                     invoker_public_key=os.path.join(directory, 'invoker_public_key'), invoker_private_key=os.path.join(directory, 'invoker_private_key'))
        self.options.update(options)
        self.config = capif.CapifConfig.from_context(FakeContext({'5gms_as.capif': self.options}))
        self.certificates = []          # the client certificate of each client that was made for the core function
        self.now = [time.time()]
        self.invoker = capif_invoker.CapifInvoker(self.config, API, transport=httpx.MockTransport(self.route), clock=lambda: self.now[0],
                                                  client_made=self.certificates.append)

    def route(self, request):
        return self.af.handle(request) if request.url.host == 'af.example' else self.ccf.handle(request)

    def paths(self, method=None):
        return [(m, p) for m, p, *_ in self.ccf.requests if method in (None, m)]


@unittest.skipUnless(HAVE_OPENSSL, 'needs the openssl program to make keys and signatures')
class InvokerTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.directory = Directory()
        cls.path = cls.directory.__enter__()
        cls.key = Key(cls.path, 'core')

    @classmethod
    def tearDownClass(cls):
        cls.directory.__exit__()

    def fixture(self, **options):
        return Fixture(self.path, self.key, **options)

    def test_72da2359668d_the_as_onboards_negotiates_initiates_the_authentication_and_gets_a_token_in_that_order(self):
        f = self.fixture()
        token = run(f.invoker.access_token(AF))
        self.assertEqual(f.paths(), [('POST', '/capif/api-invoker-management/v1/onboardedInvokers'), ('GET', '/capif/service-apis/v1/allServiceAPIs'),
                                     ('PUT', '/capif/capif-security/v1/trustedInvokers/inv-1'), ('POST', '/capif/capif-security/v1/securities/inv-1/token')])
        self.assertEqual([(m, p) for m, p, *_ in f.af.requests], [('POST', '/aef-security/v1/check-authentication')])
        # the check of the authentication is before the request for the token
        self.assertEqual(token.count('.'), 2)

    def test_72da2359668d_the_onboarding_request_has_what_the_core_function_needs(self):
        f = self.fixture()
        run(f.invoker.access_token(AF))
        _, _, _, headers, body = f.ccf.requests[0]
        details = json.loads(body)
        self.assertEqual(details['notificationDestination'], 'http://as.example/notify')
        self.assertIn('BEGIN PUBLIC KEY', details['onboardingInformation']['apiInvokerPublicKey'])
        self.assertEqual([a['apiName'] for a in details['apiList']['serviceAPIDescriptions']], [API])
        self.assertEqual(headers['authorization'], 'Bearer onboard-me')
        self.assertEqual(details['supportedFeatures'], '0')

    def test_72da2359668d_the_discovery_asks_for_the_api_by_name_and_version(self):
        f = self.fixture()
        run(f.invoker.access_token(AF))
        _, _, query, _, _ = f.ccf.requests[1]
        self.assertEqual(dict(urllib.parse.parse_qsl(query)), {'api-invoker-id': 'inv-1', 'api-name': API, 'api-version': 'v1'})

    def test_72da2359668d_the_security_method_request_offers_oauth_for_the_aef_that_the_discovery_gave(self):
        f = self.fixture()
        run(f.invoker.access_token(AF))
        body = json.loads(f.ccf.requests[2][4])
        self.assertEqual(body['securityInfo'], [{'aefId': 'aef-af', 'prefSecurityMethods': ['OAUTH']}])
        self.assertEqual(body['notificationDestination'], 'http://as.example/notify')

    def test_72da2359668d_the_token_request_is_the_client_credentials_grant_for_the_api_of_the_aef(self):
        f = self.fixture()
        run(f.invoker.access_token(AF))
        method, path, _, headers, body = f.ccf.requests[3]
        self.assertTrue(headers['content-type'].startswith('application/x-www-form-urlencoded'))
        self.assertEqual(dict(urllib.parse.parse_qsl(body)), {'grant_type': 'client_credentials', 'client_id': 'inv-1', 'client_secret': 'secret-1',
                                                              'scope': '3gpp#aef-af:' + API})

    def test_72da2359668d_the_access_token_is_kept_until_it_expires_and_a_new_one_is_asked_for_after_that_or_when_the_aef_refused_it(self):
        f = self.fixture()
        first = run(f.invoker.access_token(AF))
        self.assertEqual(run(f.invoker.access_token(AF)), first)
        self.assertEqual(f.paths('POST').count(('POST', '/capif/capif-security/v1/securities/inv-1/token')), 1)
        renewed = run(f.invoker.access_token(AF, renew=True))
        self.assertNotEqual(renewed, first)
        f.now[0] += 3600
        self.assertNotEqual(run(f.invoker.access_token(AF)), renewed)
        # onboarding, discovery, the security method and the authentication are done once
        self.assertEqual(len(f.paths('PUT')), 1)
        self.assertEqual(len(f.af.requests), 1)
        self.assertEqual(f.paths('POST').count(('POST', '/capif/api-invoker-management/v1/onboardedInvokers')), 1)

    def test_72da2359668d_the_requests_after_the_onboarding_present_the_certificate_that_the_core_function_issued(self):
        f = self.fixture()
        run(f.invoker.access_token(AF))
        self.assertEqual(f.certificates, [None, f.ccf.certificate])

    def error_of(self, f):
        with self.assertRaises(capif_invoker.CapifInvokerError) as raised:
            run(f.invoker.access_token(AF))
        return str(raised.exception)

    def test_72da2359668d_an_onboarding_that_is_refused_or_not_complete_gives_no_token(self):
        f = self.fixture()
        f.ccf.fail[('POST', '/capif/api-invoker-management')] = 403
        self.assertIn('403', self.error_of(f))
        self.assertEqual(f.paths(), [('POST', '/capif/api-invoker-management/v1/onboardedInvokers')])
        f = self.fixture()
        f.ccf.onboarding_status = 202
        self.assertIn('202', self.error_of(f))
        self.assertEqual(len(f.paths()), 1)

    def test_72da2359668d_nothing_is_sent_to_a_core_function_without_tls(self):
        f = self.fixture(core_url='http://ccf.example/capif')
        self.assertIn('https', self.error_of(f))
        self.assertEqual(f.ccf.requests, [])

    def test_72da2359668d_an_api_that_the_core_function_does_not_know_at_the_address_gives_no_token(self):
        f = self.fixture()
        f.ccf.published['api-9']['aefProfiles'][0]['interfaceDescriptions'][0]['port'] = 9999
        self.assertIn('discovered no AEF', self.error_of(f))
        self.assertEqual(len(f.af.requests), 0)

    def test_72da2359668d_the_address_may_be_given_by_the_domain_name_or_as_an_ip_address(self):
        for profile in ({'domainName': 'af.example:7777'}, {'interfaceDescriptions': [{'ipv4Addr': '192.0.2.5', 'port': 7777}]}):
            f = self.fixture()
            api = f.ccf.published['api-9']['aefProfiles'][0]
            del api['interfaceDescriptions']
            api.update(profile)
            if 'interfaceDescriptions' in profile:
                self.assertIn('discovered no AEF', self.error_of(f))
            else:
                self.assertEqual(run(f.invoker.access_token(AF)).count('.'), 2)

    def test_72da2359668d_a_security_method_other_than_oauth_gives_no_token(self):
        f = self.fixture()
        f.ccf.selected_method = 'PKI'
        self.assertIn('PKI', self.error_of(f))
        self.assertEqual(f.af.requests, [])

    def test_72da2359668d_an_aef_that_refuses_to_initiate_the_authentication_gives_no_token(self):
        f = self.fixture()
        f.af.check_status = 403
        self.assertIn('403', self.error_of(f))
        self.assertNotIn(('POST', '/capif/capif-security/v1/securities/inv-1/token'), f.paths())

    def test_72da2359668d_a_refused_token_request_or_a_token_that_is_not_a_bearer_token_is_an_error(self):
        f = self.fixture()
        f.ccf.fail[('POST', '/capif/capif-security/v1/securities')] = 400
        self.assertIn('400', self.error_of(f))
        f = self.fixture()
        f.ccf.token_type = 'mac'
        self.assertIn('Bearer', self.error_of(f))

    def test_72da2359668d_the_steps_that_failed_without_a_refusal_are_made_again_on_the_next_request(self):
        f = self.fixture()
        f.ccf.fail[('GET', '/capif/service-apis')] = httpx.ConnectError('down')
        self.error_of(f)
        self.assertEqual(run(f.invoker.access_token(AF)).count('.'), 2)
        self.assertEqual(f.paths('POST').count(('POST', '/capif/api-invoker-management/v1/onboardedInvokers')), 1)

    def test_72da2359668d_the_options_of_the_invoker(self):
        for missing in ('invoker_notification_destination', 'invoker_public_key', 'invoker_private_key'):
            options = self.fixture().options
            del options[missing]
            config = capif.CapifConfig.from_context(FakeContext({'5gms_as.capif': options}))
            with self.assertRaises(capif.CapifConfigError, msg=missing):
                capif_invoker.CapifInvoker(config, API)

    def test_72da2359668d_the_af_client_of_m3d_presents_the_token_of_the_core_function_and_asks_for_a_new_one_after_a_401(self):
        f = self.fixture()
        seen = []

        def handler(request):
            if request.url.host == 'af.example' and request.url.path.startswith('/3gpp-maf-session-handling/'):
                seen.append(request.headers.get('authorization'))
                return httpx.Response(401 if len(seen) == 1 else 200, json={})
            return f.route(request)
        client = m3d.AfClient(AF, transport=httpx.MockTransport(handler), capif=f.invoker)
        response = run(client.request('GET', client.sai_url('ext-1')))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(seen), 2)
        self.assertTrue(all(h.startswith('Bearer ') and h.count('.') == 2 for h in seen))
        self.assertNotEqual(seen[0], seen[1])
        self.assertEqual(f.paths('POST').count(('POST', '/capif/capif-security/v1/securities/inv-1/token')), 2)
        # with CAPIF the own client credentials are not used
        self.assertNotIn('/oauth2/token', [p for _, p, *_ in f.af.requests])

    def test_72da2359668d_without_a_token_the_af_client_gives_an_error_and_sends_nothing_to_the_af(self):
        f = self.fixture()
        f.ccf.fail[('POST', '/capif/api-invoker-management')] = 403
        client = m3d.AfClient(AF, transport=httpx.MockTransport(f.route), capif=f.invoker)
        with self.assertRaises(m3d.AfError):
            run(client.request('GET', client.sai_url('ext-1')))
        self.assertEqual(f.af.requests, [])

    def test_a_core_function_url_that_httpx_cannot_parse_is_a_failed_request_and_not_an_exception_of_httpx(self):
        # httpx.InvalidURL is not an httpx.HTTPError: it went out of the invoker as it is
        f = self.fixture()
        f.config.core_url = 'https://[::1/capif'
        with self.assertRaises(capif_invoker.CapifInvokerError):
            run(f.invoker.access_token(AF))
        self.assertEqual(f.ccf.requests, [])
        client = m3d.AfClient(AF, transport=httpx.MockTransport(f.route), capif=f.invoker)
        with self.assertRaises(m3d.AfError):
            run(client.request('GET', client.sai_url('ext-1')))

    def test_an_api_root_that_httpx_cannot_parse_is_a_failed_step_of_the_invoker(self):
        # the apiRoot of the AF (the af_url of the configuration of M3d) names the API exposing function to discover
        f = self.fixture()
        for api_root in ('http://[::1/x', 'http://af.example:abc/', 'http://af\x00.example/'):
            with self.subTest(api_root=api_root):
                with self.assertRaises(capif_invoker.CapifInvokerError):
                    run(f.invoker.access_token(api_root))
                client = m3d.AfClient(api_root, transport=httpx.MockTransport(f.route), capif=f.invoker)
                with self.assertRaises(m3d.AfError):
                    run(client.request('GET', client.sai_url('ext-1')))
        self.assertEqual(f.af.requests, [])

    def test_an_aef_profile_with_a_domain_name_that_httpx_cannot_parse_is_a_discovery_answer_that_is_not_what_the_api_defines(self):
        f = self.fixture()
        f.ccf.published['api-9']['aefProfiles'][0]['domainName'] = 'af.example:abc'
        with self.assertRaises(capif_invoker.CapifInvokerError):
            run(f.invoker.access_token(AF))
        self.assertEqual(f.af.requests, [])


if __name__ == '__main__':
    unittest.main()
