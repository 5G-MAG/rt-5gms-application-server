'''Tests of the authorisation of M3 by the access token of the CAPIF core function: the 5GMS AS as the resource server of the Mas_Configuration API.
Case 72da2359668d of ProjectTrackers issue 515 (TS 26.501 clause 4.11.2.2: the 5GMS AF presents an access token that the CAPIF core function issued).
The AS is tested against a key and signatures of openssl; no CAPIF core function is involved.'''
import base64
import json
import os
import unittest

from rt_5gms_as import capif
from rt_5gms_as.oauth import Authorizer
from tests.unit.capif_support import HAVE_OPENSSL, Directory, Key, capif_options, token
from tests.unit.test_oauth import FakeContext

PATH = '/3gpp-mas-configuration/v1/certificates'


def provider(directory, key_path, aef_id='aef-1', **sections):
    context = FakeContext({'5gms_as.capif': capif_options(directory, key_path, **sections)})
    config = capif.CapifConfig.from_context(context)
    result = capif.M3Provider(config)
    result.aef_id = aef_id
    return context, result


@unittest.skipUnless(HAVE_OPENSSL, 'needs the openssl program to make keys and signatures')
class M3CapifTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.directory = Directory()
        path = cls.directory.__enter__()
        cls.key = Key(path, 'core')
        cls.other = Key(path, 'other')

    @classmethod
    def tearDownClass(cls):
        cls.directory.__exit__()

    def authorizer(self, **kwargs):
        context, m3 = provider(self.directory.path, self.key.public_path, **kwargs)
        return Authorizer(context, capif=m3), m3

    def test_72da2359668d_capif_is_off_by_default(self):
        self.assertIsNone(capif.CapifConfig.from_context(FakeContext({})))
        self.assertIsNone(capif.CapifConfig.from_context(FakeContext({'5gms_as.capif': capif_options(self.directory.path, self.key.public_path, m3='false')})))
        self.assertIsNone(capif.CapifConfig.from_context(FakeContext({'5gms_as.capif': {'token_signing_key': self.key.public_path}})))
        self.assertIsNone(capif.CapifConfig.from_context(FakeContext({'5gms_as.capif': {'m3': 'false'}})))
        # without it the own authorizer decides, as before
        self.assertIsNone(Authorizer(FakeContext({})).check('GET', PATH, None))
        self.assertEqual(Authorizer(FakeContext({'5gms_as.oauth': {}})).check('GET', PATH, None).status_code, 401)

    def test_72da2359668d_capif_at_m3_needs_the_key_of_the_core_function(self):
        complete = capif_options(self.directory.path, self.key.public_path)
        for sections in ({'m3': 'true'}, dict(complete, token_signing_key='/nonexistent'), dict(complete, m3='yes')):
            with self.assertRaises(capif.CapifConfigError, msg=sections):
                capif.CapifConfig.from_context(FakeContext({'5gms_as.capif': sections}))
        with self.assertRaises(capif.CapifConfigError):
            # the private key is not a public key
            capif.CapifConfig.from_context(FakeContext({'5gms_as.capif': dict(complete, token_signing_key=os.path.join(self.directory.path, 'core.key'))}))

    def test_72da2359668d_a_request_with_a_token_of_the_core_function_goes_on(self):
        authz, _ = self.authorizer()
        self.assertTrue(authz.enabled())
        self.assertIsNone(authz.check('POST', PATH + '/c1', 'Bearer ' + token(self.key)))
        self.assertIsNone(authz.check('DELETE', PATH + '/c1', 'bearer ' + token(self.key)))

    def test_72da2359668d_a_request_without_a_token_is_401_without_an_error_code(self):
        authz, _ = self.authorizer()
        for header in (None, 'Basic dXNlcjpwdw==', ''):
            response = authz.check('GET', PATH, header)
            self.assertEqual(response.status_code, 401, header)
            self.assertEqual(response.headers['www-authenticate'], 'Bearer realm="5GMS AS"')

    def test_72da2359668d_a_token_that_the_core_function_did_not_sign_or_that_has_expired_is_401_invalid_token(self):
        authz, _ = self.authorizer()
        for text in (token(self.other), token(self.key, exp=1), 'nonsense', token(self.key, header={'alg': 'none'}, signature=b'')):
            response = authz.check('GET', PATH, 'Bearer ' + text)
            self.assertEqual(response.status_code, 401, text)
            self.assertIn('error="invalid_token"', response.headers['www-authenticate'])

    def test_72da2359668d_a_token_for_another_api_or_another_exposing_function_is_403_insufficient_scope(self):
        authz, _ = self.authorizer()
        for scope in ('3gpp#aef-1:3gpp-maf-session-handling', '3gpp#aef-2:3gpp-mas-configuration', 'openid'):
            response = authz.check('GET', PATH, 'Bearer ' + token(self.key, scope=scope))
            self.assertEqual(response.status_code, 403, scope)
            self.assertIn('error="insufficient_scope"', response.headers['www-authenticate'])

    def test_72da2359668d_before_the_registration_the_as_answers_503(self):
        context, m3 = provider(self.directory.path, self.key.public_path, aef_id=None)
        response = Authorizer(context, capif=m3).check('GET', PATH, 'Bearer ' + token(self.key))
        self.assertEqual(response.status_code, 503)
        self.assertEqual(json.loads(response.body)['status'], 503)

    def test_72da2359668d_the_own_access_tokens_of_the_as_are_not_taken_at_m3_with_capif(self):
        context = FakeContext({'5gms_as.capif': capif_options(self.directory.path, self.key.public_path), '5gms_as.oauth': {},
                               '5gms_as.oauth.client.af': {'secret': 's', 'scopes': '*'}})
        m3 = capif.M3Provider(capif.CapifConfig.from_context(context))
        m3.aef_id = 'aef-1'
        authz = Authorizer(context, capif=m3)
        own = Authorizer(context).token_endpoint('POST', 'application/x-www-form-urlencoded', b'grant_type=client_credentials',
                                                 'Basic ' + base64.b64encode(b'af:s').decode())
        own_token = json.loads(own.body)['access_token']
        self.assertEqual(authz.check('GET', PATH, 'Bearer ' + own_token).status_code, 401)
        self.assertIsNone(authz.check('GET', PATH, 'Bearer ' + token(self.key)))


if __name__ == '__main__':
    unittest.main()
