'''Tests of the access token of the CAPIF core function at reference point M3: the token is a JSON Web Token in the JWS Compact Serialization that
the CAPIF core function signs (TS 33.122 annex C, TS 29.222 table 8.5.4.2.8-1). Case 72da2359668d of ProjectTrackers issue 515 (TS 26.501 clause 4.11.2.2).'''
import time
import unittest

from tests.unit.capif_support import HAVE_OPENSSL, Directory, Key, token
from rt_5gms_as import capif_token


@unittest.skipUnless(HAVE_OPENSSL, 'needs the openssl program to make keys and signatures')
class TokenTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.directory = Directory()
        path = cls.directory.__enter__()
        cls.rsa = Key(path, 'rsa')
        cls.other = Key(path, 'other')
        cls.ec = {'ES256': Key(path, 'p256', 'prime256v1'), 'ES384': Key(path, 'p384', 'secp384r1'), 'ES512': Key(path, 'p521', 'secp521r1')}
        cls.certificate = cls.rsa.certificate_pem(path)

    @classmethod
    def tearDownClass(cls):
        cls.directory.__exit__()

    def validate(self, text, key=None, now=None):
        key = key or capif_token.load_public_key(self.rsa.public_pem)
        return capif_token.validate(text, key, time.time() if now is None else now)

    def test_72da2359668d_a_token_signed_by_the_core_function_is_accepted_with_every_algorithm_that_is_supported(self):
        for alg in ('RS256', 'RS384', 'RS512', 'PS256', 'PS384', 'PS512'):
            claims = self.validate(token(self.rsa, alg))
            self.assertEqual((claims.invoker_id, claims.scope), ('inv-1', '3gpp#aef-1:3gpp-mas-configuration'), alg)
        for alg, key in self.ec.items():
            claims = self.validate(token(key, alg), capif_token.load_public_key(key.public_pem))
            self.assertEqual(claims.invoker_id, 'inv-1', alg)

    def test_72da2359668d_the_key_may_be_given_as_a_certificate(self):
        self.assertEqual(self.validate(token(self.rsa), capif_token.load_public_key(self.certificate)).invoker_id, 'inv-1')

    def kind_of(self, text, key=None, now=None):
        with self.assertRaises(capif_token.TokenError) as raised:
            self.validate(text, key, now)
        return raised.exception.kind

    def test_72da2359668d_a_token_signed_by_another_key_is_refused(self):
        self.assertEqual(self.kind_of(token(self.other)), 'bad_signature')
        self.assertEqual(self.kind_of(token(self.rsa, signature=b'x' * 256)), 'bad_signature')
        self.assertEqual(self.kind_of(token(self.rsa, signature=b'')), 'bad_signature')

    def test_72da2359668d_a_token_whose_payload_was_changed_is_refused(self):
        head, _, tail = token(self.rsa).partition('.')
        other = token(self.rsa, scope='3gpp#aef-1:everything')
        self.assertEqual(self.kind_of(head + '.' + other.split('.')[1] + '.' + tail.split('.')[1]), 'bad_signature')

    def test_72da2359668d_a_key_of_another_kind_than_the_algorithm_is_refused(self):
        self.assertEqual(self.kind_of(token(self.ec['ES256'], 'ES256'), capif_token.load_public_key(self.rsa.public_pem)), 'bad_signature')
        self.assertEqual(self.kind_of(token(self.rsa, 'RS256'), capif_token.load_public_key(self.ec['ES256'].public_pem)), 'bad_signature')
        # a key on another curve than the one of the algorithm
        self.assertEqual(self.kind_of(token(self.ec['ES384'], 'ES384'), capif_token.load_public_key(self.ec['ES256'].public_pem)), 'bad_signature')

    def test_72da2359668d_an_unsigned_token_and_the_algorithms_that_are_not_supported_are_refused(self):
        for alg in ('none', 'HS256', 'RS1', ''):
            self.assertEqual(self.kind_of(token(self.rsa, header={'alg': alg}, signature=b'')), 'unsupported', alg)
        self.assertEqual(self.kind_of(token(self.rsa, header={'crit': ['exp']})), 'unsupported')

    def test_72da2359668d_what_is_not_a_compact_serialization_is_malformed(self):
        for text in ('', 'abc', 'a.b', 'a.b.c.d', '..', '!!!.e30.AAAA'):
            self.assertEqual(self.kind_of(text), 'malformed', text)
        for claims in ({'iss': None}, {'scope': 5}, {'exp': 'tomorrow'}, {'iss': 'a', 'client_id': 'b'}):
            self.assertEqual(self.kind_of(token(self.rsa, **claims)), 'malformed', claims)

    def test_72da2359668d_the_token_is_not_accepted_on_or_after_its_expiration_time(self):
        self.assertEqual(self.validate(token(self.rsa, exp=1000), now=999.0).invoker_id, 'inv-1')
        self.assertEqual(self.kind_of(token(self.rsa, exp=1000), now=1000.0), 'expired')
        self.assertEqual(self.kind_of(token(self.rsa, exp=1000), now=5000.0), 'expired')

    def test_72da2359668d_the_invoker_is_the_claim_iss_or_client_id(self):
        self.assertEqual(self.validate(token(self.rsa, iss=None, client_id='inv-2')).invoker_id, 'inv-2')
        self.assertEqual(self.validate(token(self.rsa, iss='inv-3', client_id='inv-3')).invoker_id, 'inv-3')

    def test_72da2359668d_a_token_of_the_resource_owner_model_is_recognised(self):
        self.assertFalse(self.validate(token(self.rsa)).resource_owner)
        self.assertTrue(self.validate(token(self.rsa, resOwnerId={'gpsi': 'msisdn-1'})).resource_owner)


class ScopeTest(unittest.TestCase):
    def test_72da2359668d_the_scope_names_the_api_of_the_exposing_function(self):
        permits = capif_token.scope_permits
        self.assertTrue(permits('3gpp#aef-1:3gpp-mas-configuration', 'aef-1', '3gpp-mas-configuration'))
        self.assertTrue(permits('3gpp#aef-0:other;aef-1:a,3gpp-mas-configuration,b', 'aef-1', '3gpp-mas-configuration'))
        self.assertTrue(permits('openid 3gpp#aef-1:3gpp-mas-configuration', 'aef-1', '3gpp-mas-configuration'))
        self.assertFalse(permits('3gpp#aef-2:3gpp-mas-configuration', 'aef-1', '3gpp-mas-configuration'))
        self.assertFalse(permits('3gpp#aef-1:3gpp-maf-session-handling', 'aef-1', '3gpp-mas-configuration'))
        self.assertFalse(permits('3gpp#aef-1:3gpp-mas-configuration_res', 'aef-1', '3gpp-mas-configuration'))
        self.assertFalse(permits('3gpp-mas-configuration', 'aef-1', '3gpp-mas-configuration'))
        self.assertFalse(permits('3gpp#aef-1:3gpp-mas-configuration', None, '3gpp-mas-configuration'))


if __name__ == '__main__':
    unittest.main()
