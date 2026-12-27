# Tests, through the whole AS (M3 provisioning, the real OpenResty at M4d, HTTP requests of a client), of the URL signing of an M4d service location:
# TS 26.512 V19.3.0 clause 7.6.4.5 and the urlSignature of the distribution configuration (TS 26.510 V19.2.0 table 8.8.3.1-1). Each test carries the
# identifiers of the requirement rows that it proves. The token of the requests is computed here, from the text of the clause, and not with the code of the AS.
# License: 5G-MAG Public License (v1.0)
import base64
import hashlib
import time
import unittest

from tests.unit.as_rig import RealAS

HOST = 'as.example.net'
PASSPHRASE = 'secret1'
UE = '127.0.0.2'
OTHER_UE = '127.0.0.3'


def digest_of(url, expiry, passphrase=PASSPHRASE, expiry_name='exp', passphrase_name='pp', ip_name=None, ip=None, order=('expiry', 'ip', 'passphrase'), algorithm=hashlib.sha512):
    '''clause 7.6.4.5: token := SHA512(url&UrlSignature.tokenExpiryName=token_expiry&UrlSignature.ipAddressName=ue_public_ip_address&UrlSignature.passphraseName=passphrase),
    the ip address and its name only for a URL that is limited to a UE'''
    parts = {'expiry': '%s=%s' % (expiry_name, expiry), 'passphrase': '%s=%s' % (passphrase_name, passphrase)}
    if ip_name:
        parts['ip'] = '%s=%s' % (ip_name, ip)
    return algorithm('&'.join([url] + [parts[name] for name in order if name in parts]).encode()).digest()


def base64url(raw, padding=False):
    text = base64.urlsafe_b64encode(raw).decode()
    return text if padding else text.rstrip('=')


def signature(**changes):
    sig = {'urlPattern': r'.*\.m4s', 'tokenName': 'tok', 'passphraseName': 'pp', 'passphrase': PASSPHRASE, 'tokenExpiryName': 'exp', 'useIPAddress': False}
    sig.update(changes)
    return {'urlSignature': sig}


def later(seconds=300):
    return str(int(time.time()) + seconds)


class UrlSigning(RealAS):
    def request(self, svc, token, expiry, path='seg.m4s', extra='', **kwargs):
        query = []
        if expiry is not None:
            query.append('exp=%s' % expiry)
        if token is not None:
            query.append('tok=%s' % token)
        query = '&'.join(query)
        if extra:
            query = extra + ('&' + query if query else '')
        return self.m4d(svc, path + ('?' + query if query else ''), **kwargs)

    def signed(self, svc, expiry=None, path='seg.m4s', **kwargs):
        '''(status, headers, body) of a request that carries the token that the Application Provider computes over the URL of the request'''
        expiry = expiry or later()
        return self.request(svc, base64url(digest_of(svc.url(path), expiry)), expiry, path, **kwargs)

    # ---- the validation of the query: clause 7.6.4.5, the steps 1 to 4 ----

    def test_108225e304f7_a_token_that_differs_from_the_computed_one_is_403_and_the_request_is_not_processed_further(self):
        # step 3: the AS computes the token over the URL, the expiry and the passphrase and compares it with the value of the parameter tokenName
        svc = self.provision(dist=signature())
        expiry = later()
        url = svc.url('seg.m4s')
        good = base64url(digest_of(url, expiry))
        self.assertEqual(self.request(svc, good, expiry)[0], 200)
        self.origin.log.clear()
        for name, wrong in (('another passphrase', digest_of(url, expiry, passphrase='secret2')), ('another expiry', digest_of(url, str(int(expiry) + 1))),
                            ('another URL', digest_of(svc.url('other.m4s'), expiry)), ('another passphrase parameter name', digest_of(url, expiry, passphrase_name='key'))):
            with self.subTest(name):
                status, headers, body = self.request(svc, base64url(wrong), expiry)
                self.assertEqual(status, 403)
                self.assertNotIn(b'segment', body)
        # the last character of a correct token changed: the values differ
        changed = good[:-1] + ('A' if good[-1] != 'A' else 'B')
        self.assertEqual(self.request(svc, changed, expiry)[0], 403)
        # terminate further processing: none of these requests went to the origin
        self.assertEqual(self.origin.log, [])

    def test_108225e304f7_the_token_is_computed_over_the_url_as_requested_also_when_the_as_rewrites_the_path(self):
        # "whether modified by the 5GMSd AS or not": a path rewrite rule changes the path that goes to the origin, not the URL of the signature
        svc = self.provision(dist=dict(signature(), pathRewriteRules=[{'requestPathPattern': '^/old/$', 'mappedPath': '/'}]))
        self.assertEqual(self.signed(svc, path='old/seg.m4s')[0], 200)
        self.assertEqual(self.origin.log[-1][1].split('?')[0], '/media/seg.m4s')
        expiry = later()
        rewritten = 'http://%s/media/seg.m4s' % HOST
        self.assertEqual(self.request(svc, base64url(digest_of(rewritten, expiry)), expiry, 'old/seg.m4s')[0], 403)

    def test_77bee4c17daa_a_token_that_is_absent_or_malformed_is_403(self):
        # step 1
        svc = self.provision(dist=signature())
        expiry = later()
        self.assertEqual(self.request(svc, None, expiry)[0], 403)
        for malformed in ('abc%24', '%20', 'a%20b', '%3D%3D', 'ab%2Fcd', 'ab%2Bcd', '===', 'a=b'):
            with self.subTest(malformed):
                self.assertEqual(self.request(svc, malformed, expiry)[0], 403)
        self.assertEqual(self.request(svc, '', expiry)[0], 403)
        self.assertEqual(self.origin.log, [])
        # the same request with the token is served
        self.assertEqual(self.signed(svc, expiry)[0], 200)

    def test_780f9dab71e5_an_expiry_that_is_absent_malformed_or_passed_is_403(self):
        # step 2, each time with the token that is right for the expiry that is presented, so that only the expiry can be the reason
        svc = self.provision(dist=signature())
        url = svc.url('seg.m4s')
        self.assertEqual(self.request(svc, base64url(digest_of(url, later())), None)[0], 403)
        for expiry in (str(int(time.time()) - 60), '0', '1', 'tomorrow', '12ab', '-5', '2999-01-01T00:00:00Z', '1.5', ''):
            with self.subTest(expiry):
                self.assertEqual(self.request(svc, base64url(digest_of(url, expiry)), expiry)[0], 403)
        self.assertEqual(self.origin.log, [])
        self.assertEqual(self.signed(svc)[0], 200)

    def test_780f9dab71e5_the_expiry_is_the_time_of_the_validity_of_the_signed_url(self):
        svc = self.provision(dist=signature())
        expiry = str(int(time.time()) + 2)
        self.assertEqual(self.signed(svc, expiry)[0], 200)
        time.sleep(3.2)
        self.assertEqual(self.signed(svc, expiry)[0], 403)

    def test_888a22d5b177_a_valid_token_gets_the_resource_or_an_error_for_the_resource_and_not_a_403(self):
        # step 4: 200 if the AS is able to serve the resource, else an appropriate error such as 404
        svc = self.provision(dist=signature())
        status, headers, body = self.signed(svc)
        self.assertEqual((status, body), (200, b'segment'))
        self.assertEqual(headers['content-type'], 'video/mp4')
        # a resource that the origin does not have is a 404 of the AS, which means that the token was valid
        self.assertEqual(self.signed(svc, path='missing.m4s')[0], 404)
        self.assertTrue(self.origin.log[-1][1].startswith('/media/missing.m4s'))

    # ---- the token, from the clause ----

    def test_24d14214b895_the_token_is_the_hash_of_the_url_and_the_expiry_and_the_passphrase_in_that_order(self):
        svc = self.provision(dist=signature())
        expiry = later()
        url = svc.url('seg.m4s')
        self.assertEqual(self.request(svc, base64url(digest_of(url, expiry, order=('expiry', 'passphrase'))), expiry)[0], 200)
        # the same fields in another order, or without the expiry or the passphrase, are another token
        self.assertEqual(self.request(svc, base64url(digest_of(url, expiry, order=('passphrase', 'expiry'))), expiry)[0], 403)
        self.assertEqual(self.request(svc, base64url(hashlib.sha512(('%s&pp=%s' % (url, PASSPHRASE)).encode()).digest()), expiry)[0], 403)
        self.assertEqual(self.request(svc, base64url(hashlib.sha512(('%s&exp=%s' % (url, expiry)).encode()).digest()), expiry)[0], 403)

    def test_46cd3b4585da_the_hash_is_sha_512(self):
        svc = self.provision(dist=signature())
        expiry = later()
        url = svc.url('seg.m4s')
        self.assertEqual(self.request(svc, base64url(digest_of(url, expiry)), expiry)[0], 200)
        for name in ('sha256', 'sha384', 'sha1', 'md5', 'sha3_512'):
            with self.subTest(name):
                self.assertEqual(self.request(svc, base64url(digest_of(url, expiry, algorithm=getattr(hashlib, name))), expiry)[0], 403)
        # SHA-512 of the first 32 bytes only is not SHA-512 either
        self.assertEqual(self.request(svc, base64url(digest_of(url, expiry)[:32]), expiry)[0], 403)

    def test_583c0eaa7ecf_the_expiry_is_an_additional_query_parameter_with_the_name_of_tokenExpiryName(self):
        svc = self.provision(dist=signature(tokenExpiryName='valid-until'))
        expiry = later()
        url = svc.url('seg.m4s')
        token = base64url(digest_of(url, expiry, expiry_name='valid-until'))
        self.assertEqual(self.m4d(svc, 'seg.m4s?v=1&valid-until=%s&tok=%s' % (expiry, token))[0], 200)
        # the expiry under another name is absent for the AS
        self.assertEqual(self.m4d(svc, 'seg.m4s?v=1&exp=%s&tok=%s' % (expiry, token))[0], 403)
        # and the token has to be of that name: a token over "exp=" does not match
        self.assertEqual(self.m4d(svc, 'seg.m4s?valid-until=%s&tok=%s' % (expiry, base64url(digest_of(url, expiry))))[0], 403)

    def test_21940561b621_the_expiry_is_the_number_of_seconds_since_the_epoch_of_posix(self):
        svc = self.provision(dist=signature())
        url = svc.url('seg.m4s')
        # seconds since 1970-01-01T00:00:00Z: a value in the future is valid, one in the past has expired
        self.assertEqual(self.request(svc, base64url(digest_of(url, later(3600))), later(3600))[0], 200)
        self.assertEqual(self.request(svc, base64url(digest_of(url, str(int(time.time()) - 3600))), str(int(time.time()) - 3600))[0], 403)
        # a date-time is not that representation, nor is a number of milliseconds taken as seconds of the far future that is expected to count
        self.assertEqual(self.request(svc, base64url(digest_of(url, '2999-01-01T00:00:00Z')), '2999-01-01T00:00:00Z')[0], 403)

    def test_a600a0a0655e_the_url_of_the_token_has_scheme_authority_and_path_and_no_query(self):
        svc = self.provision(dist=signature())
        expiry = later()
        url = svc.url('seg.m4s')
        # a query beside the proof does not change the token
        self.assertEqual(self.request(svc, base64url(digest_of(url, expiry)), expiry, extra='v=1&w=2')[0], 200)
        # the URL with the query, with another scheme or with another authority is another URL
        self.assertEqual(self.request(svc, base64url(digest_of(url + '?v=1', expiry)), expiry, extra='v=1')[0], 403)
        self.assertEqual(self.request(svc, base64url(digest_of(url.replace('http://', 'https://'), expiry)), expiry)[0], 403)
        self.assertEqual(self.request(svc, base64url(digest_of(url.replace(HOST, 'other.example.net'), expiry)), expiry)[0], 403)
        # the path is that of the request, without the prefix being taken off
        self.assertEqual(self.request(svc, base64url(digest_of('http://%s/seg.m4s' % HOST, expiry)), expiry)[0], 403)

    def test_c99faa0b6659_the_token_is_base64url_encoded_as_in_section_5_of_rfc_4648(self):
        svc = self.provision(dist=signature())
        url = svc.url('seg.m4s')
        # a digest with characters of the alphabet of the standard encoding that the URL-safe one replaces
        for offset in range(300, 320):
            expiry = later(offset)
            raw = digest_of(url, expiry)
            if '+' in base64.b64encode(raw).decode() and '/' in base64.b64encode(raw).decode():
                break
        else:
            self.fail('no digest with both characters')
        standard = base64.b64encode(raw).decode().rstrip('=')
        self.assertNotEqual(standard, base64url(raw))
        self.assertEqual(self.request(svc, base64url(raw), expiry)[0], 200)
        self.assertEqual(self.request(svc, base64url(raw, padding=True).replace('=', '%3D'), expiry)[0], 200)
        self.assertEqual(self.request(svc, standard.replace('+', '%2B').replace('/', '%2F'), expiry)[0], 403)
        self.assertEqual(self.request(svc, standard.replace('+', '-').replace('/', '_').replace('-', '%2B', 1), expiry)[0], 403)

    # ---- the shared secret, the names of the parameters ----

    def test_3274d08114c6_the_shared_secret_is_the_passphrase_of_the_content_hosting_configuration(self):
        svc = self.provision(dist=signature(passphrase='another-passphrase'))
        expiry = later()
        url = svc.url('seg.m4s')
        self.assertEqual(self.request(svc, base64url(digest_of(url, expiry, passphrase='another-passphrase')), expiry)[0], 200)
        self.assertEqual(self.request(svc, base64url(digest_of(url, expiry, passphrase=PASSPHRASE)), expiry)[0], 403)
        self.assertEqual(self.request(svc, base64url(digest_of(url, expiry, passphrase='')), expiry)[0], 403)

    def test_c2ecef10fd81_the_name_of_the_passphrase_in_the_token_is_passphraseName(self):
        svc = self.provision(dist=signature(passphraseName='secretkey'))
        expiry = later()
        url = svc.url('seg.m4s')
        self.assertEqual(self.request(svc, base64url(digest_of(url, expiry, passphrase_name='secretkey')), expiry)[0], 200)
        self.assertEqual(self.request(svc, base64url(digest_of(url, expiry, passphrase_name='pp')), expiry)[0], 403)

    def test_6ac64cc3e535_passphraseName_is_the_name_of_the_passphrase_in_the_token_and_has_only_unreserved_characters(self):
        svc = self.provision(dist=signature(passphraseName='Key_1.x~y-z'))
        expiry = later()
        self.assertEqual(self.request(svc, base64url(digest_of(svc.url('seg.m4s'), expiry, passphrase_name='Key_1.x~y-z')), expiry)[0], 200)
        # a name that would take the token apart (or the query) is not accepted at M3
        for name in ('a&b', 'a=b', 'a b', 'a?b', 'a#b', 'a%26b', ''):
            with self.subTest(name):
                self.provision(expect=400, dist=signature(passphraseName=name))

    def test_f41c4f81a6a9_the_passphrase_has_6_to_50_characters_and_is_not_sent_in_the_url(self):
        for length, expect in ((5, 400), (6, 201), (50, 201), (51, 400)):
            with self.subTest(length=length):
                svc = self.provision(expect=expect, dist=signature(passphrase='p' * length))
                if expect == 201:
                    expiry = later()
                    url = svc.url('seg.m4s')
                    # the request does not carry it: the proof is made of the expiry and the token
                    status, _, body = self.request(svc, base64url(digest_of(url, expiry, passphrase='p' * length)), expiry)
                    self.assertEqual((status, body), (200, b'segment'))
                    self.assertNotIn('p' * length, self.origin.log[-1][1])
                    self.assertEqual(self.request(svc, base64url(digest_of(url, expiry, passphrase='p' * (length - 1))), expiry)[0], 403)

    def test_d09408cf062e_urlSignature_permits_only_signed_urls_in_the_scope_of_its_distribution_configuration(self):
        # "only correctly signed and valid URLs are permitted to access the content resources within the scope of the enclosing distribution configuration"
        signed = self.provision(dist=signature())
        plain = self.provision()
        self.assertEqual(self.m4d(signed, 'seg.m4s')[0], 403)
        self.assertEqual(self.signed(signed)[0], 200)
        self.assertEqual(self.m4d(plain, 'seg.m4s')[0], 200)
        # what the pattern of the signature does not match is outside of its scope
        self.assertEqual(self.m4d(signed, 'other.bin')[0], 200)

    # ---- limited to a UE ----

    def ip_signature(self, **changes):
        return signature(useIPAddress=True, ipAddressName='ue', **changes)

    def test_9f0a8effdbb6_with_useIPAddress_the_public_address_of_the_ue_is_part_of_the_token(self):
        svc = self.provision(dist=self.ip_signature())
        expiry = later()
        url = svc.url('seg.m4s')
        with_ue = base64url(digest_of(url, expiry, ip_name='ue', ip=UE))
        self.assertEqual(self.request(svc, with_ue, expiry, source=UE)[0], 200)
        # a token without the address is not the token of the clause, from whichever address
        without = base64url(digest_of(url, expiry))
        self.assertEqual(self.request(svc, without, expiry, source=UE)[0], 403)
        self.assertEqual(self.request(svc, without, expiry)[0], 403)

    def test_96c14ef9bb57_access_is_allowed_only_when_the_request_is_made_from_the_address_of_the_token(self):
        svc = self.provision(dist=self.ip_signature())
        expiry = later()
        token = base64url(digest_of(svc.url('seg.m4s'), expiry, ip_name='ue', ip=UE))
        self.assertEqual(self.request(svc, token, expiry, source=UE)[0], 200)
        # the same signed URL presented from another UE
        self.assertEqual(self.request(svc, token, expiry, source=OTHER_UE)[0], 403)
        self.assertEqual(self.request(svc, token, expiry)[0], 403)
        # without useIPAddress the address does not matter
        open_svc = self.provision(dist=signature())
        self.assertEqual(self.signed(open_svc, source=OTHER_UE)[0], 200)

    def test_20c5ad73137f_the_name_of_the_address_in_the_token_is_ipAddressName(self):
        svc = self.provision(dist=signature(useIPAddress=True, ipAddressName='client_ip'))
        expiry = later()
        url = svc.url('seg.m4s')
        self.assertEqual(self.request(svc, base64url(digest_of(url, expiry, ip_name='client_ip', ip=UE)), expiry, source=UE)[0], 200)
        self.assertEqual(self.request(svc, base64url(digest_of(url, expiry, ip_name='ue', ip=UE)), expiry, source=UE)[0], 403)

    def test_84364f927fb0_ipAddressName_is_needed_for_useIPAddress_and_the_address_is_not_in_the_url(self):
        # table 8.8.3.1-1: ipAddressName "The name of the token parameter that is encoded as part of the M4 authentication token if the useIPAddress flag is set to true"
        self.provision(expect=400, dist=signature(useIPAddress=True))
        svc = self.provision(dist=signature(useIPAddress=True, ipAddressName='ue'))
        expiry = later()
        # the request does not carry the address in its query
        self.assertEqual(self.request(svc, base64url(digest_of(svc.url('seg.m4s'), expiry, ip_name='ue', ip=UE)), expiry, source=UE)[0], 200)
        self.assertNotIn(UE, self.origin.log[-1][1])
        # an address that is put in the query takes the place of nothing: the address is the one of the connection
        forged = base64url(digest_of(svc.url('seg.m4s'), expiry, ip_name='ue', ip=OTHER_UE))
        self.assertEqual(self.request(svc, forged, expiry, extra='ue=' + OTHER_UE, source=UE)[0], 403)


if __name__ == '__main__':
    unittest.main()
