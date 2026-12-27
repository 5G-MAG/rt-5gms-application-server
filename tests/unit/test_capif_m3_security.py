'''Tests of the AEF_Security_API of the 5GMS AS at M3 (CAPIF-3): check-authentication of the API invokers and revoke-authorization of the CAPIF core
function. Case 72da2359668d of ProjectTrackers issue 515 (TS 26.501 clause 4.11.2.2: the 5GMS AS supports the CAPIF API provider domain functions
CAPIF-2/2e, CAPIF-3, CAPIF-4 and CAPIF-5). The AS is tested against a test double of the CAPIF core function only.'''
import json
import unittest

from fastapi import FastAPI
from fastapi.testclient import TestClient

from rt_5gms_as import capif, capif_security
from rt_5gms_as.oauth import Authorizer
from tests.unit.capif_support import CcfDouble, Directory, Key, HAVE_OPENSSL, capif_options, token
from tests.unit.test_oauth import FakeContext

PATH = '/3gpp-mas-configuration/v1/certificates'
CHECK = '/aef-security/v1/check-authentication'
REVOKE = '/aef-security/v1/revoke-authorization'


@unittest.skipUnless(HAVE_OPENSSL, 'needs the openssl program to make keys and signatures')
class SecurityTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.directory = Directory()
        path = cls.directory.__enter__()
        cls.key = Key(path, 'core')
        cls.options = capif_options(path, cls.key.public_path)

    @classmethod
    def tearDownClass(cls):
        cls.directory.__exit__()

    def setUp(self):
        self.ccf = CcfDouble()
        self.context = FakeContext({'5gms_as.capif': self.options})
        self.config = capif.CapifConfig.from_context(self.context)
        self.provider = capif.M3Provider(self.config, transport=self.ccf.transport())
        self.provider.aef_id = 'aef-1'
        self.provider.api_id = 'api-1'
        app = FastAPI()
        capif.add_routes(app, self.provider)
        self.client = TestClient(app)
        self.authorizer = Authorizer(self.context, capif=self.provider)

    def post(self, path, body, **kwargs):
        return self.client.post(path, content=json.dumps(body), headers={'Content-Type': 'application/json'}, **kwargs)

    def test_72da2359668d_the_as_fetches_the_credentials_of_an_invoker_from_the_core_function_stores_them_and_answers_200(self):
        response = self.post(CHECK, {'apiInvokerId': 'inv-1', 'supportedFeatures': '3'})
        self.assertEqual((response.status_code, response.json()), (200, {'supportedFeatures': '1'}))
        method, path, query, _, _ = self.ccf.requests[0]
        self.assertEqual((method, path, query), ('GET', '/capif/capif-security/v1/trustedInvokers/inv-1', 'authenticationInfo=true'))
        self.assertTrue(self.provider.security.credentials_known('inv-1'))
        # the credentials are there: the core function is not asked again
        self.assertEqual(self.post(CHECK, {'apiInvokerId': 'inv-1', 'supportedFeatures': '0'}).json(), {'supportedFeatures': '0'})
        self.assertEqual(len(self.ccf.requests), 1)

    def test_72da2359668d_what_the_core_function_does_not_give_is_passed_on(self):
        self.assertEqual(self.post(CHECK, {'apiInvokerId': 'unknown-invoker', 'supportedFeatures': '0'}).status_code, 404)
        self.ccf.fail[('GET', '/capif/capif-security')] = 403
        self.assertEqual(self.post(CHECK, {'apiInvokerId': 'inv-2', 'supportedFeatures': '0'}).status_code, 403)
        self.ccf.fail[('GET', '/capif/capif-security')] = 503
        self.assertEqual(self.post(CHECK, {'apiInvokerId': 'inv-3', 'supportedFeatures': '0'}).status_code, 503)
        import httpx
        self.ccf.fail[('GET', '/capif/capif-security')] = httpx.ConnectError('down')
        self.assertEqual(self.post(CHECK, {'apiInvokerId': 'inv-4', 'supportedFeatures': '0'}).status_code, 503)
        self.assertFalse(self.provider.security.credentials_known('inv-4'))

    def test_a_core_function_url_that_httpx_cannot_parse_is_a_core_function_that_gave_nothing(self):
        # httpx.InvalidURL is not an httpx.HTTPError: it went out of the handler of check-authentication
        self.config.core_url = 'http://[::1/capif'
        self.assertEqual(self.post(CHECK, {'apiInvokerId': 'inv-5', 'supportedFeatures': '0'}).status_code, 503)
        self.assertFalse(self.provider.security.credentials_known('inv-5'))
        self.assertEqual(self.ccf.requests, [])

    def test_72da2359668d_a_request_that_is_not_a_check_authentication_request_is_refused(self):
        for body in ({'supportedFeatures': '0'}, {'apiInvokerId': 'inv-1'}, {'apiInvokerId': '', 'supportedFeatures': '0'}, {'apiInvokerId': 'inv-1', 'supportedFeatures': 'xyz'}):
            response = self.post(CHECK, body)
            self.assertEqual(response.status_code, 400, body)
            self.assertEqual(response.headers['content-type'], 'application/problem+json')
        self.assertEqual(self.client.post(CHECK, content='{', headers={'Content-Type': 'application/json'}).status_code, 400)
        self.assertEqual(self.client.post(CHECK, content='x', headers={'Content-Type': 'text/plain'}).status_code, 415)
        response = self.client.get(CHECK)
        self.assertEqual((response.status_code, response.headers['allow']), (405, 'POST'))
        self.assertEqual(self.client.post('/aef-security/v1/other').status_code, 404)
        self.assertEqual(self.client.post('/aef-security/v2/check-authentication').status_code, 404)

    def revoke(self, **info):
        body = {'revokeInfo': dict({'apiInvokerId': 'inv-1', 'apiIds': ['api-1'], 'cause': 'OVERLIMIT_USAGE'}, **info), 'supportedFeatures': '1'}
        return self.post(REVOKE, body)

    def test_72da2359668d_after_revoke_authorization_the_invoker_is_not_served_for_the_api(self):
        good = 'Bearer ' + token(self.key)
        self.assertIsNone(self.authorizer.check('GET', PATH, good))
        response = self.revoke()
        self.assertEqual((response.status_code, response.json()), (200, {'supportedFeatures': '1'}))
        refused = self.authorizer.check('GET', PATH, good)
        self.assertEqual(refused.status_code, 401)
        self.assertIn('invalid_token', refused.headers['www-authenticate'])
        # another invoker is still served
        self.assertIsNone(self.authorizer.check('GET', PATH, 'Bearer ' + token(self.key, iss='inv-2')))

    def test_72da2359668d_a_revocation_for_another_api_or_another_exposing_function_revokes_nothing_here(self):
        good = 'Bearer ' + token(self.key)
        self.assertEqual(self.revoke(apiIds=['api-9']).status_code, 200)
        self.assertEqual(self.revoke(aefId='aef-9').status_code, 200)
        self.assertIsNone(self.authorizer.check('GET', PATH, good))

    def test_72da2359668d_with_capif_ext1_the_access_token_that_is_named_is_revoked_until_it_expires(self):
        named, other = token(self.key), token(self.key, exp=4102444800)
        self.assertEqual(self.revoke(accessToken=named).status_code, 200)
        self.assertEqual(self.authorizer.check('GET', PATH, 'Bearer ' + named).status_code, 401)
        self.assertIsNone(self.authorizer.check('GET', PATH, 'Bearer ' + other))
        # a token that the core function did not sign cannot be revoked; one that has expired needs no revocation
        self.assertEqual(self.revoke(accessToken=token(Key(self.directory.path, 'x'))).status_code, 400)
        self.assertEqual(self.revoke(accessToken=token(self.key, exp=1)).status_code, 200)
        # without the feature in the request the token is not looked at, the invoker is revoked
        body = {'revokeInfo': {'apiInvokerId': 'inv-2', 'apiIds': ['api-1'], 'cause': 'x', 'accessToken': other}, 'supportedFeatures': '0'}
        self.assertEqual(self.post(REVOKE, body).json(), {'supportedFeatures': '0'})
        self.assertEqual(self.authorizer.check('GET', PATH, 'Bearer ' + token(self.key, iss='inv-2')).status_code, 401)

    def test_72da2359668d_a_revocation_request_that_is_not_one_is_400(self):
        for body in ({}, {'supportedFeatures': '0'}, {'revokeInfo': {'apiInvokerId': 'inv-1', 'apiIds': [], 'cause': 'x'}, 'supportedFeatures': '0'},
                     {'revokeInfo': {'apiInvokerId': 'inv-1', 'apiIds': ['api-1']}, 'supportedFeatures': '0'},
                     {'revokeInfo': {'apiInvokerId': 'inv-1', 'apiIds': [1], 'cause': 'x'}, 'supportedFeatures': '0'}):
            self.assertEqual(self.post(REVOKE, body).status_code, 400, body)

    def test_72da2359668d_the_revocations_and_the_credentials_are_kept_in_bounds(self):
        security = self.provider.security
        for index in range(capif_security.MAX_REVOCATIONS):
            security.revoke_authorization({'revokeInfo': {'apiInvokerId': 'i-%d' % index, 'apiIds': ['api-1'], 'cause': 'x'}, 'supportedFeatures': '0'})
        self.assertEqual(self.revoke().status_code, 503)
        for index in range(capif_security.MAX_CREDENTIALS + 5):
            security.store_credentials('c-%d' % index, {})
        self.assertFalse(security.credentials_known('c-0'))
        self.assertTrue(security.credentials_known('c-%d' % (capif_security.MAX_CREDENTIALS + 4)))


if __name__ == '__main__':
    unittest.main()
