# Tests, through the whole AS (HTTP requests of an M3 client to the M3 server of the AS and to its token endpoint, HTTP requests of a Media Player at M4d from source addresses
# of 127.0.0.0/8 to the OpenResty of the AS, a mock origin), of the OAuth 2.0 authorisation of M3 (TS 26.501 clauses 5.4.2 and 5.4.3, TS 26.512 V19.3.0 clause 6.6.3) and of
# the geofencing of a distribution configuration (TS 26.510 V19.2.0 table 8.8.3.1-1 and annex B). Each test carries the identifiers of the requirement rows that it proves.
# License: 5G-MAG Public License (v1.0)
import base64
import os
import shutil
import tempfile
import unittest

from rt_5gms_as.oauth_scopes import OPERATION_SCOPES
from tests.unit.as_rig import ApplicationServer, RealAS, problem_of
from tests.unit.nginx_rig import chc_dict

HOSTING = '/content-hosting-configurations'
TEMPLATES = '/content-preparation-templates'
ISO = 'urn:3gpp:media-delivery:locator-type:iso3166'
TAC = 'urn:3gpp:media-delivery:locator-type:trackingAreaCode'
OAUTH = '''
[5gms_as.oauth]
token_lifetime = 3600
[5gms_as.oauth.client.af]
secret = af-secret
scopes = *
[5gms_as.oauth.client.limited]
secret = limited-secret
scopes = content-hosting-configuration_create content-hosting-configuration_enumerate content-preparation-template_create
'''


def basic(user, secret):
    return {'Authorization': 'Basic ' + base64.b64encode(('%s:%s' % (user, secret)).encode()).decode()}


class OAuthAtM3(RealAS):
    extra_sections = OAUTH

    def token(self, client, secret, scope=None, expect=200):
        form = {'grant_type': 'client_credentials'}
        if scope:
            form['scope'] = scope
        response = self.server.m3.post('http://127.0.0.1:%d/oauth2/token' % self.server.m3_port, data=form, headers=basic(client, secret))
        self.assertEqual(response.status_code, expect, response.text)
        return response

    @staticmethod
    def bearer(response):
        return {'Authorization': 'Bearer ' + response.json()['access_token']}

    def test_4a94f8b20112_4278f0cf37dd_36a91d13c20b_722deb4b82b8_outside_capif_the_as_provides_the_authorization_server_that_issues_access_tokens_to_its_clients(self):
        # TS 26.501 clause 5.4.3: "When deployed outside the scope of the CAPIF framework [33], the 5GMSd AS may provide the authorization server functionality."
        # clause 6.2.3.3 says the same of the 5GMSu AS in the Content Publishing procedure (4278f0cf37dd): the AS is one program with one token endpoint for the operations of
        # every one of its M3 APIs, so this test proves that sentence too; what the token then lets the AF do at a Content Publishing path is not tested here (uplink)
        response = self.token('af', 'af-secret')
        answer = response.json()
        self.assertEqual((answer['token_type'], answer['expires_in']), ('Bearer', 3600))
        self.assertTrue(answer['access_token'])
        self.assertEqual(response.headers['cache-control'], 'no-store')
        # the client credentials grant (RFC 6749 clause 4.4), authenticated with the secret of the client; a token for the scopes of the client only
        self.token('af', 'wrong', expect=401)
        self.token('nobody', 'af-secret', expect=401)
        self.assertEqual(self.token('limited', 'limited-secret', scope='content-hosting-configuration_create').json()['scope'], 'content-hosting-configuration_create')
        self.token('limited', 'limited-secret', scope='server-certificate_destroy', expect=400)
        other = self.server.m3.post('http://127.0.0.1:%d/oauth2/token' % self.server.m3_port, data={'grant_type': 'password'}, headers=basic('af', 'af-secret'))
        self.assertEqual((other.status_code, other.json()['error']), (400, 'unsupported_grant_type'))
        # each token is of its own
        self.assertNotEqual(self.token('af', 'af-secret').json()['access_token'], answer['access_token'])

    def test_d58bc224ca18_7e44be156e55_36a91d13c20b_722deb4b82b8_the_as_is_the_resource_server_that_checks_the_access_token_of_the_client_at_m3(self):
        # TS 26.501 clause 5.4.3: "In the context of the OAuth 2.0 architecture [35], the 5GMSd AS acts as resource server and the 5GMSd AF acts as client."
        # clause 6.2.3.3 has the sentence for the 5GMSu AS (7e44be156e55): the one M3 server of the AS checks the token of every operation of the API in the same code, so this
        # test proves it for the role; the operations at the Content Publishing paths (their own scopes in oauth_scopes.py) are not exercised here (uplink)
        url = TEMPLATES
        # no access token, an access token that the AS did not issue, a token that is no bearer credential: 401 and the challenge of RFC 6750
        refused = self.server.m3.get(url)
        self.assertEqual(refused.status_code, 401)
        self.assertEqual(refused.headers['www-authenticate'], 'Bearer realm="5GMS AS"')
        invalid = self.server.m3.get(url, headers={'Authorization': 'Bearer not-a-token'})
        self.assertEqual(invalid.status_code, 401)
        self.assertIn('error="invalid_token"', invalid.headers['www-authenticate'])
        self.assertEqual(self.server.m3.get(url, headers=basic('af', 'af-secret')).status_code, 401)
        # the AF as the client presents the token that the AS gave it, and every operation of the API is checked, not only the first
        headers = self.bearer(self.token('af', 'af-secret'))
        self.assertEqual(self.server.m3.get(url, headers=headers).status_code, 200)
        self.assertEqual(self.server.m3.get(HOSTING, headers=headers).status_code, 200)
        self.assertEqual(self.server.m3.get('/certificates').status_code, 401)
        self.assertEqual(self.server.m3.post(TEMPLATES + '/needs-token', content=b'{"replacements": [{"find": "a", "replace": "b"}]}',
                                             headers={'Content-Type': 'application/vnd.5gmag.content-processing+json'}).status_code, 401)
        self.assertNotIn('needs-token', self.server.m3.get(url, headers=headers).json())

    def test_9428a607d254_d1756844fd6f_the_access_token_obtained_by_the_af_is_presented_in_the_m3_request_and_its_scope_is_checked(self):
        # TS 26.501 clause 5.4.3: "The 5GMSd AF configures the related 5GMSd AS instance(s) via reference point M3d (which may realise CAPIF-2e) to prepare for media ingest
        # for that particular Content Hosting Configuration." with the access token that was obtained before (here the token of the AS, outside CAPIF)
        limited = self.bearer(self.token('limited', 'limited-secret'))
        body = chc_dict(self.origin.port, prefix='/m4d/oauth1/')
        # the token carries the scope of the operation: the Content Hosting Configuration is created and the media of its distribution is ingested
        created = self.server.m3.post(HOSTING + '/with-token', json=body, headers=limited)
        self.assertEqual(created.status_code, 201, created.text)
        self.assertEqual(self.server.m4d('as.example.net', '/m4d/oauth1/seg.m4s')[0::2], (200, b'segment'))
        # without the token or without the scope of the operation the AS refuses the operation: 401 and 403 with the scope that is needed, and nothing is done
        self.assertEqual(self.server.m3.post(HOSTING + '/without-token', json=dict(body, name='x')).status_code, 401)
        denied = self.server.m3.delete(HOSTING + '/with-token', headers=limited)
        self.assertEqual(denied.status_code, 403)
        self.assertIn('error="insufficient_scope"', denied.headers['www-authenticate'])
        self.assertIn('scope="content-hosting-configuration_destroy"', denied.headers['www-authenticate'])
        self.assertEqual(self.server.m4d('as.example.net', '/m4d/oauth1/seg.m4s')[0], 200)
        # the token of the client that has every scope does it
        everything = self.bearer(self.token('af', 'af-secret'))
        self.assertEqual(self.server.m3.delete(HOSTING + '/with-token', headers=everything).status_code, 204)
        self.assertEqual(self.server.m4d('as.example.net', '/m4d/oauth1/seg.m4s')[0], 404)

    def test_dd88a2543a8b_access_to_the_configuration_operations_is_authorised_by_oauth_2_0_when_it_is_configured_and_is_open_when_it_is_not(self):
        # TS 26.501 clause 4.11.2.2: access to the configuration operations of the 5GMS AS at reference point M3 may be authorised by means of the OAuth 2.0 framework of RFC 6749.
        # The AS of the class has it configured; an AS without the section does not ask for a token
        open_server = ApplicationServer()
        self.addCleanup(open_server.stop)
        self.assertEqual((open_server.m3.get('/certificates').status_code, open_server.m3.get(HOSTING).status_code), (200, 200))
        self.assertEqual(self.server.m3.get('/certificates').status_code, 401)
        self.assertEqual(self.server.m3.get('/certificates', headers=self.bearer(self.token('af', 'af-secret'))).status_code, 200)

    def test_216a3360df50_the_scope_of_the_access_token_decides_which_operation_on_which_resource_is_authorised(self):
        # TS 26.512 clause 6.6.3: based on the content of the access token, the 5GMS AS determines whether the 5GMS AF is authorised to invoke a given configuration operation in
        # terms of at least the targeted resource and HTTP method, and hence the underlying 5GMS feature. Each operation of the API has a scope of its own; a token with the scope
        # of one operation lets that one through (and the answer is not 401 or 403) and is refused with 403 at every other method and resource pair
        self.assertGreaterEqual(len(OPERATION_SCOPES), 21)
        for _, _, scope in OPERATION_SCOPES:
            headers = self.bearer(self.token('af', 'af-secret', scope=scope))
            for method, path, needed in OPERATION_SCOPES:
                with self.subTest(token=scope, method=method, path=path):
                    response = self.server.m3.request(method, path.replace('{afResourceId}', 'matrix'), headers=headers)
                    if needed == scope:
                        self.assertNotIn(response.status_code, (401, 403), response.text)
                    else:
                        self.assertEqual(response.status_code, 403, response.text)
                        self.assertIn('scope="%s"' % needed, response.headers['www-authenticate'])


class GeofenceAtM4d(RealAS):
    RANGES = '127.0.1.0/24 ES\n127.0.2.0/24 FR\n127.0.3.0/24 DE\n127.0.4.0/24 DE-BY\n127.0.5.0/24 DE-BW\n'
    TRACKING_AREAS = '127.0.6.0/24 tac-lb01.tac-hb02.tac.epc.mnc001.mcc001.3gppnetwork.org\n'

    @classmethod
    def setUpClass(cls):
        cls.files = tempfile.mkdtemp(prefix='geo-', dir=os.environ.get('TMPDIR'))
        with open(os.path.join(cls.files, 'ranges.txt'), 'w') as fh:
            fh.write(cls.RANGES)
        with open(os.path.join(cls.files, 'areas.txt'), 'w') as fh:
            fh.write(cls.TRACKING_AREAS)
        cls.extra_config = 'geo_ranges_file = %s/ranges.txt\ngeo_tracking_areas_file = %s/areas.txt' % (cls.files, cls.files)
        super().setUpClass()

    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(cls.files, ignore_errors=True)

    def status_from(self, svc, source):
        return self.m4d(svc, 'seg.m4s', source=source)[0]

    def test_70c6e4b49160_a_distribution_configuration_with_geofencing_gives_access_only_to_the_ues_of_the_indicated_areas(self):
        # table 8.8.3.1-1 (geoFencing): "Directives limiting access to the content to the indicated geographic areas (see NOTE 1)."
        open_to_all = self.provision()
        fenced = self.provision(dist={'geoFencing': {'locatorType': ISO, 'locators': ['ES']}})
        for source, country in (('127.0.1.5', 'ES'), ('127.0.2.5', 'FR'), ('127.0.3.5', 'DE'), ('127.0.9.9', 'no range')):
            with self.subTest(country=country):
                self.assertEqual(self.status_from(open_to_all, source), 200)
                self.assertEqual(self.status_from(fenced, source), 200 if country == 'ES' else 403)
        # the refusal is the one of the web proxy for a forbidden request, and the origin is not asked
        self.origin.log.clear()
        self.assertEqual(self.m4d(fenced, 'other.bin', source='127.0.2.9')[0], 403)
        self.assertEqual(self.origin.log, [])

    def test_2bc707ebe35e_the_locators_are_an_array_of_codes_from_which_access_is_allowed_and_it_has_at_least_one(self):
        # table 8.8.3.1-1 (locators): "Array of locators from which access to the resources is to be allowed. The format of the locator strings shall be determined by the
        # semantics of the term identifier indicated in locatorType."
        # at least one locator (1..1 array of strings): none or no array is 400
        for geo in ({'locatorType': ISO, 'locators': []}, {'locatorType': ISO}):
            with self.subTest(geo):
                problem_of(self, self.provision(expect=400, dist={'geoFencing': geo}).response, 400)
        # several locators: access from the area of each one; ISO 3166-1 alpha-2 codes and ISO 3166-2 codes (the format of the locator type iso3166)
        svc = self.provision(dist={'geoFencing': {'locatorType': ISO, 'locators': ['ES', 'DE-BY']}})
        for source, allowed in (('127.0.1.5', True), ('127.0.2.5', False), ('127.0.4.5', True), ('127.0.5.5', False), ('127.0.3.5', False)):
            with self.subTest(source=source):
                self.assertEqual(self.status_from(svc, source), 200 if allowed else 403)
        # the country code of a locator gives access to the subdivisions of the country, and a subdivision code is not widened to the country
        country = self.provision(dist={'geoFencing': {'locatorType': ISO, 'locators': ['DE']}})
        for source in ('127.0.3.5', '127.0.4.5', '127.0.5.5'):
            self.assertEqual(self.status_from(country, source), 200)
        self.assertEqual(self.status_from(country, '127.0.1.5'), 403)

    def test_b6840ddf943a_the_locator_type_is_a_term_identifier_that_the_as_can_evaluate_and_a_type_that_it_cannot_is_refused(self):
        # table 8.8.3.1-1 (locatorType): "The type of the members of the locators array shall be indicated using a fully-qualified term identifier URI from the controlled
        # vocabulary specified in clause B.1, or else from a vendor-specific vocabulary."
        # required (1..1)
        problem_of(self, self.provision(expect=400, dist={'geoFencing': {'locators': ['ES']}}).response, 400)
        # a vendor-specific type that this AS cannot evaluate is refused and not ignored (it would let everybody in)
        problem_of(self, self.provision(expect=400, dist={'geoFencing': {'locatorType': 'urn:example:vendor:locator-type:cells', 'locators': ['ES']}}).response, 400)
        # the types of the controlled vocabulary that the AS evaluates: country codes and tracking area codes (an FQDN of a tracking area identity), each by its own table
        area = 'tac-lb01.tac-hb02.tac.epc.mnc001.mcc001.3gppnetwork.org'
        by_area = self.provision(dist={'geoFencing': {'locatorType': TAC, 'locators': [area]}})
        self.assertEqual(self.status_from(by_area, '127.0.6.7'), 200)
        self.assertEqual(self.status_from(by_area, '127.0.1.5'), 403)
        by_country = self.provision(dist={'geoFencing': {'locatorType': ISO, 'locators': ['FR']}})
        self.assertEqual(self.status_from(by_country, '127.0.2.7'), 200)
        self.assertEqual(self.status_from(by_country, '127.0.6.7'), 403)


if __name__ == '__main__':
    unittest.main()
