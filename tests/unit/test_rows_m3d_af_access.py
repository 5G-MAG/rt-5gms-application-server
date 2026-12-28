# Tests, through the whole AS (a child process with OpenResty and the reporter, a mock AF at reference point M3d), of how the AS invokes the Maf_SessionHandling API of the AF:
# the access token of the OAuth 2.0 client credentials grant, the Service Access Information cited by the external service identifier and got with conditional requests, and
# the HTTP and TLS version of the requests (TS 26.510 clauses 5.3.2, 7.1.1, 7.1.4.3 and 7.4.3, TS 26.512 clauses 4.5.6 and 4.5.9 and TS 26.501 clause 5.5.5).
# The mock AF is the authorization server and the resource server at once, as clause 7.4.3 of TS 26.510 has it when CAPIF is not used.
# Each test carries the identifiers of the requirement rows that it proves.
# License: 5G-MAG Public License (v1.0)
import base64
import json
import os
import shutil
import ssl
import subprocess
import tempfile
import time
import urllib.parse

from tests.unit.test_m3d import config_entry
from tests.unit.test_rows_cmcd_m4d import API, CmcdRig
from tests.unit.test_rows_metrics_reports import MockAf

CLIENT = ('as-m3', 's3cret')
SCOPE = 'service-access-information_retrieve metrics-report_submit'
PREFIX = API + '/service-access-information/'


class M3dAf(MockAf):
    '''The MockAf with what the tests below need of an authorization server and resource server: access tokens by the client credentials grant that the operations of the API
    can require, validators (ETag or Last-Modified) of the Service Access Information with the answer 304 to the conditional requests, and a record of the HTTP version
    and the TLS version of each request'''
    require_token = False
    context = None

    def __init__(self):
        self.issued = []        # the access tokens that were handed out
        self.valid = set()      # the ones that the resource server accepts
        self.token_log = []     # (time, header fields in lower case, body) of the requests at the token endpoint
        self.rejected = []      # (method, path) of the requests that were answered with 401
        self.seen = []          # (method, path, HTTP version, TLS version) of every request
        self.answers = []       # (path, status) of the answers to a GET of Service Access Information
        self.validators = {}    # external service identifier -> the validator header fields of its answers
        super().__init__()

    @property
    def url(self):
        return '%s://127.0.0.1:%d' % ('https' if self.context else 'http', self.server_address[1])

    def get_request(self):
        sock, address = super().get_request()
        if self.context is not None:
            sock = self.context.wrap_socket(sock, server_side=True)
        return sock, address

    class Handler(MockAf.Handler):
        def parse_request(self):
            ok = super().parse_request()
            if ok:
                self.server.seen.append((self.command, self.path, self.request_version, self.connection.version() if isinstance(self.connection, ssl.SSLSocket) else None))
            return ok

        def reply(self, status, headers=None, body=b''):
            self.send_response(status)
            for name, value in (headers or {}).items():
                self.send_header(name, value)
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def authorised(self):
            if not self.server.require_token:
                return True
            if self.headers.get('Authorization') in {'Bearer ' + token for token in self.server.valid}:
                return True
            self.rfile.read(int(self.headers.get('Content-Length', 0)))
            self.server.rejected.append((self.command, self.path))
            self.reply(401, {'WWW-Authenticate': 'Bearer'})
            return False

        def do_GET(self):
            if not self.authorised():
                return
            if not self.path.startswith(PREFIX):
                return super().do_GET()
            external = urllib.parse.unquote(self.path[len(PREFIX):])
            body = self.server.sai.get(external)
            if body is None:
                return super().do_GET()
            validators = self.server.validators.get(external, {'ETag': '"v1"'})
            self.server.log.append((time.time(), 'GET', self.path, dict(self.headers), b''))
            etag, modified = validators.get('ETag'), validators.get('Last-Modified')
            if etag:
                unchanged = self.headers.get('If-None-Match') == etag
            else:
                unchanged = modified is not None and self.headers.get('If-Modified-Since') == modified
            headers = dict(validators, **{'Cache-Control': 'max-age=5'})
            if unchanged:
                self.server.answers.append((self.path, 304))
                return self.reply(304, headers)
            self.server.answers.append((self.path, 200))
            self.reply(200, dict(headers, **{'Content-Type': 'application/json'}), json.dumps(body).encode())

        def do_POST(self):
            if self.path != '/oauth2/token':
                if not self.authorised():
                    return
                return super().do_POST()
            # RFC 6749 clause 4.4.2: the access token request of the client credentials grant, the client authenticates with the HTTP Basic scheme (clause 2.3.1)
            body = self.rfile.read(int(self.headers.get('Content-Length', 0)))
            self.server.token_log.append((time.time(), {k.lower(): v for k, v in self.headers.items()}, body))
            expected = 'Basic ' + base64.b64encode(('%s:%s' % CLIENT).encode()).decode()
            if self.headers.get('Authorization') != expected:
                return self.reply(401, {'Content-Type': 'application/json'}, b'{"error":"invalid_client"}')
            if urllib.parse.parse_qs(body.decode()).get('grant_type') != ['client_credentials']:
                return self.reply(400, {'Content-Type': 'application/json'}, b'{"error":"unsupported_grant_type"}')
            token = 'tok-%d' % (len(self.server.issued) + 1)
            self.server.issued.append(token)
            self.server.valid.add(token)
            self.reply(200, {'Content-Type': 'application/json', 'Cache-Control': 'no-store'},
                       ('{"access_token":"%s","token_type":"Bearer","expires_in":3600}' % token).encode())

    def header_of(self, method, path_start, index=-1):
        '''The header fields (in lower case) of the request that the AF accepted, the one at the index of those of the method below the path'''
        found = [e for e in self.log if e[1] == method and e[2].startswith(path_start)]
        return {k.lower(): v for k, v in found[index][3].items()}


class AuthAf(M3dAf):
    '''The AF whose operations need an access token'''
    require_token = True


class Authorization(CmcdRig):
    af_class = AuthAf
    m3d_options = 'oauth_client_id = %s\noauth_client_secret = %s\noauth_scope = %s\n' % (CLIENT + (SCOPE,))

    def test_5e9b4709edde_f7f7644a62d3_8be7c9c8d7bf_45399da036fc_the_as_is_the_client_that_gets_an_access_token_by_the_client_credentials_grant_before_it_invokes_the_af(self):
        # TS 26.510 clause 7.4.3: when OAuth 2.0 is used independently of CAPIF, the Media AF plays the role of both authorization server and resource server, the Media AS plays
        # the role of client and shall obtain an access token from the authorization server using the client credentials grant (RFC 6749 clause 4.4) prior to invoking the
        # operations on the resource server at reference point M3. The AF here refuses every call without a token that it handed out. The client data of the in-band reports then
        # crosses the trust boundary at M3d to this AF: for metrics reporting by the AS the AF is the resource server and the AS the client (TS 26.501 clause 5.5.5, steps 0b and 1b)
        svc, psid = self.service('token', config_entry('object'))
        self.assertEqual(self.m4d(svc, 'seg.m4s', headers={'CMCD-Session': 'sid="t1"', 'CMCD-Object': 'br=700,ot=v'})[0], 200)
        (path, report), = self.reports(psid)
        self.assertEqual(self.data_of([(path, report)]), {('mrc-object', 't1'): {'cmcdObjectInfo': {'br': 700, 'ot': 'v'}}})
        # the first request that the AF got was the one at its token endpoint, the one for the grant of the client credentials of the configuration
        self.assertEqual(self.af.seen[0][:2], ('POST', '/oauth2/token'))
        started, fields, body = self.af.token_log[0]
        self.assertEqual(fields['authorization'], 'Basic ' + base64.b64encode(('%s:%s' % CLIENT).encode()).decode())
        self.assertEqual(fields['content-type'], 'application/x-www-form-urlencoded')
        # the scope is optional in the request (RFC 6749 clause 4.4.2); the one of the configuration is passed on
        self.assertEqual(urllib.parse.parse_qs(body.decode()), {'grant_type': ['client_credentials'], 'scope': [SCOPE]})
        # the token is presented as the bearer token of the Service Access Information request and of the metrics report, nothing was invoked without it, and it is kept
        self.assertEqual(self.af.rejected, [])
        self.assertEqual(self.af.issued, ['tok-1'])
        self.assertLess(started, self.af.log[0][0])
        for method, start in (('GET', PREFIX), ('POST', API + '/provisioning-sessions/')):
            with self.subTest(method=method):
                self.assertEqual(self.af.header_of(method, start)['authorization'], 'Bearer tok-1')

    def test_8be7c9c8d7bf_the_as_gets_a_new_token_when_the_af_does_not_accept_the_one_it_has_and_calls_again(self):
        # TS 26.510 clause 7.4.3: the access token that the AS presents is the one of the authorization server; when the resource server does not accept it (401) the AS gets
        # another one from the token endpoint and the operation is invoked again with it
        svc, psid = self.service('renew', config_entry('object'))
        self.assertEqual(self.m4d(svc, 'seg.m4s', headers={'CMCD-Session': 'sid="r1"', 'CMCD-Object': 'br=1'})[0], 200)
        self.assertEqual(self.data_of(self.reports(psid)), {('mrc-object', 'r1'): {'cmcdObjectInfo': {'br': 1}}})
        issued = len(self.af.issued)
        # the AF no longer accepts the tokens that it handed out
        self.af.valid.clear()
        self.assertEqual(self.m4d(svc, 'seg.m4s', headers={'CMCD-Session': 'sid="r2"', 'CMCD-Object': 'br=2'})[0], 200)
        reports = self.reports(psid, count=2)
        self.assertEqual(self.data_of(reports), {('mrc-object', 'r1'): {'cmcdObjectInfo': {'br': 1}}, ('mrc-object', 'r2'): {'cmcdObjectInfo': {'br': 2}}})
        self.assertGreater(len(self.af.issued), issued)
        self.assertTrue(self.af.rejected)
        # the report was accepted with a token that the token endpoint handed out after the first one (the AS may fetch more than one new token while the
        # requests that it has in hand are refused, so it is not always the last one that was handed out)
        self.assertIn(self.af.header_of('POST', API + '/provisioning-sessions/')['authorization'], ['Bearer ' + token for token in self.af.issued[1:]])


class ServiceAccessInformationRequests(CmcdRig):
    af_class = M3dAf

    def test_fee6534c5c32_the_service_access_information_is_requested_for_the_external_service_identifier_of_the_configuration(self):
        # TS 26.512 clause 4.5.6: the 5GMSd AS shall obtain Service Access Information from the 5GMSd AF using the operations of clause 5.3.2 of TS 26.510 at reference point
        # M3d, citing an external service identifier; the Service Access Information is that of the Provisioning Session tagged with the same external service identifier.
        # Each configuration cites its own identifier (one of them has characters that are escaped in a path), also when the AF has no Service Access Information for it
        self.provision()
        first, first_psid = self.service('one', config_entry('object'))
        self.af.sai['ext one/2'] = self.af.sai['ext.one'] | {'provisioningSessionId': 'ps-two'}
        self.af.sai['ext one/2']['clientMetricsReportingConfigurations'] = [config_entry('request', serverAddresses=[self.af.url + API + '/'])]
        second = self.provision(external_service_id='ext one/2')
        self.assertTrue(self.af.waiting_for('GET', PREFIX + 'ext%20one%2F2'), self.server.output())
        self.assertTrue(self.af.waiting_for('GET', PREFIX + 'com.example.t'), self.server.output())
        paths = {e[2] for e in self.af.log if e[1] == 'GET'}
        self.assertLessEqual({PREFIX + 'ext%20one%2F2', PREFIX + 'ext.one', PREFIX + 'com.example.t'}, paths)
        # what each one got is what its reports follow: the Provisioning Session and the configurations of its own Service Access Information
        self.assertEqual(self.m4d(first, 'seg.m4s', headers={'CMCD-Session': 'sid="f1"', 'CMCD-Object': 'br=11', 'CMCD-Request': 'mtp=12'})[0], 200)
        self.assertEqual(self.m4d(second, 'seg.m4s', headers={'CMCD-Session': 'sid="f2"', 'CMCD-Object': 'br=21', 'CMCD-Request': 'mtp=22'})[0], 200)
        (first_path, first_report), = self.reports(first_psid)
        (second_path, second_report), = self.reports('ps-two')
        self.assertEqual(self.data_of([(first_path, first_report)]), {('mrc-object', 'f1'): {'cmcdObjectInfo': {'br': 11}}})
        self.assertEqual(self.data_of([(second_path, second_report)]), {('mrc-request', 'f2'): {'cmcdRequestInfo': {'mtp': 22}}})

    def test_19a4e3ab915e_the_as_repeats_the_request_of_the_service_access_information_with_the_validator_that_the_af_gave_and_keeps_what_it_has_on_304(self):
        # TS 26.510 clauses 7.1.1 and 7.1.4.3: the endpoints of the AF support the conditional requests If-None-Match and If-Modified-Since, and API clients should not
        # revalidate their cached copy before the indicated time-to-live period has elapsed. The AS is the client of the Service Access Information endpoint: it sends the entity tag
        # with If-None-Match, or the time of the last modification with If-Modified-Since when there is no entity tag, not before the time to live (max-age=5) has gone, and the
        # Service Access Information that it has stays when the answer is 304
        etag_service, etag_psid = self.service('etag', config_entry('object'))
        date_service, date_psid = self.service('date', config_entry('request'))
        self.af.validators['ext.etag'] = {'ETag': '"v7"'}
        self.af.validators['ext.date'] = {'Last-Modified': 'Tue, 01 Dec 2026 10:00:00 GMT'}
        # the answers of the first request had the validators of the mock itself ("v1" and none), so the tests start from the next time that the AS asks
        for external in ('ext.etag', 'ext.date'):
            self.assertTrue(self.af.waiting_for('GET', PREFIX + external, count=4, timeout=60), self.server.output())
        etag_gets = [e for e in self.af.log if e[1] == 'GET' and e[2] == PREFIX + 'ext.etag']
        date_gets = [e for e in self.af.log if e[1] == 'GET' and e[2] == PREFIX + 'ext.date']
        first = {k.lower(): v for k, v in etag_gets[0][3].items()}
        self.assertNotIn('if-none-match', first)
        self.assertNotIn('if-modified-since', first)
        # the answer that has the validator: the next request of the AS carries it, and the AF answers 304 to it
        carried = [{k.lower(): v for k, v in e[3].items()} for e in etag_gets[1:]]
        self.assertIn('"v7"', [c.get('if-none-match') for c in carried])
        self.assertIn((PREFIX + 'ext.etag', 304), self.af.answers)
        carried = [{k.lower(): v for k, v in e[3].items()} for e in date_gets[1:]]
        self.assertIn('Tue, 01 Dec 2026 10:00:00 GMT', [c.get('if-modified-since') for c in carried])
        self.assertIn((PREFIX + 'ext.date', 304), self.af.answers)
        self.assertNotIn('if-none-match', carried[-1])
        # not before the time to live of 5 seconds
        for gets in (etag_gets, date_gets):
            self.assertTrue(all(later[0] - earlier[0] >= 4.5 for earlier, later in zip(gets, gets[1:])), [e[0] for e in gets])
        # after an answer 304 the AS still has the configurations: the client data is reported
        self.assertEqual(self.m4d(etag_service, 'seg.m4s', headers={'CMCD-Session': 'sid="c1"', 'CMCD-Object': 'br=31'})[0], 200)
        self.assertEqual(self.data_of(self.reports(etag_psid)), {('mrc-object', 'c1'): {'cmcdObjectInfo': {'br': 31}}})


def tls_material():
    '''A self-signed certificate for 127.0.0.1 and its key as files in a temporary folder (made by the openssl program), and the folder'''
    folder = tempfile.mkdtemp(prefix='m3d-tls-')
    key, cert = os.path.join(folder, 'key.pem'), os.path.join(folder, 'cert.pem')
    subprocess.run(['openssl', 'req', '-x509', '-newkey', 'ec', '-pkeyopt', 'ec_paramgen_curve:prime256v1', '-nodes', '-keyout', key, '-out', cert,
                    '-subj', '/CN=127.0.0.1', '-addext', 'subjectAltName=IP:127.0.0.1', '-days', '2'], check=True, capture_output=True)
    return folder, cert, key


class TlsAf(M3dAf):
    '''The AF at M3d with HTTPS, TLS 1.3 only'''
    def __init__(self):
        self.folder, self.cert, key = tls_material()
        self.context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.context.minimum_version = ssl.TLSVersion.TLSv1_3
        self.context.load_cert_chain(self.cert, key)
        super().__init__()


class HttpsAtM3d(CmcdRig):
    @staticmethod
    def af_class():
        af = TlsAf()
        HttpsAtM3d.previous = os.environ.get('SSL_CERT_FILE')
        # the AS trusts the certificate of the AF (the certificate store of the child process)
        os.environ['SSL_CERT_FILE'] = af.cert
        return af

    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        if HttpsAtM3d.previous is None:
            os.environ.pop('SSL_CERT_FILE', None)
        else:
            os.environ['SSL_CERT_FILE'] = HttpsAtM3d.previous
        shutil.rmtree(cls.af.folder, ignore_errors=True)

    def test_b3ca58edabe0_the_as_invokes_the_af_with_http_1_1_over_https_with_tls_1_3(self):
        # TS 26.510 clause 7.1.1: TLS version 1.3 shall be supported and HTTPS interactions should be used on these interfaces in preference to cleartext HTTP; the Media AS may use
        # any supported HTTP protocol version at reference point M3. The AF here speaks HTTPS with TLS 1.3 as the lowest version
        svc, psid = self.service('tls', config_entry('object'))
        self.assertEqual(self.m4d(svc, 'seg.m4s', headers={'CMCD-Session': 'sid="s1"', 'CMCD-Object': 'br=41'})[0], 200)
        self.assertEqual(self.data_of(self.reports(psid)), {('mrc-object', 's1'): {'cmcdObjectInfo': {'br': 41}}})
        self.assertTrue(self.af.seen)
        self.assertEqual({(method, version, tls) for method, _, version, tls in self.af.seen}, {('GET', 'HTTP/1.1', 'TLSv1.3'), ('POST', 'HTTP/1.1', 'TLSv1.3')})
