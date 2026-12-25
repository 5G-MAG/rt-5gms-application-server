# Helpers of the tests of CAPIF at M3: the keys and the signatures come from the openssl program (an implementation that is independent of the code under test).
# License: 5G-MAG Public License (v1.0)
import base64
import json
import os
import shutil
import subprocess
import tempfile
import time

HAVE_OPENSSL = shutil.which('openssl') is not None


def b64u(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b'=').decode()


def _run(*args, stdin=None):
    return subprocess.run(args, input=stdin, check=True, capture_output=True).stdout


class Key(object):
    '''A key pair made by openssl: kind is rsa or the name of a curve (prime256v1, secp384r1, secp521r1)'''
    def __init__(self, directory: str, name: str, kind: str = 'rsa'):
        self.kind = kind
        self.private_path = os.path.join(directory, name + '.key')
        self.public_path = os.path.join(directory, name + '.pub')
        if kind == 'rsa':
            _run('openssl', 'genpkey', '-algorithm', 'RSA', '-pkeyopt', 'rsa_keygen_bits:2048', '-out', self.private_path)
        else:
            _run('openssl', 'genpkey', '-algorithm', 'EC', '-pkeyopt', 'ec_paramgen_curve:' + kind, '-out', self.private_path)
        _run('openssl', 'pkey', '-in', self.private_path, '-pubout', '-out', self.public_path)
        with open(self.public_path) as f:
            self.public_pem = f.read()

    def certificate_pem(self, directory: str) -> str:
        path = os.path.join(directory, os.path.basename(self.private_path) + '.crt')
        _run('openssl', 'req', '-new', '-x509', '-key', self.private_path, '-subj', '/CN=ccf', '-days', '2', '-out', path)
        with open(path) as f:
            return f.read()

    def sign(self, alg: str, data: bytes) -> bytes:
        digest = '-sha' + alg[2:]
        if alg.startswith('RS'):
            return _run('openssl', 'dgst', digest, '-sign', self.private_path, stdin=data)
        if alg.startswith('PS'):
            return _run('openssl', 'dgst', digest, '-sign', self.private_path, '-sigopt', 'rsa_padding_mode:pss', '-sigopt', 'rsa_pss_saltlen:-1',
                        '-sigopt', 'rsa_mgf1_md:sha' + alg[2:], stdin=data)
        der = _run('openssl', 'dgst', digest, '-sign', self.private_path, stdin=data)
        # the DER of ECDSA-Sig-Value as the two integers one after the other (JSON Web Algorithms, ECDSA)
        size = {'ES256': 32, 'ES384': 48, 'ES512': 66}[alg]
        assert der[0] == 0x30
        index = 2 if der[1] < 0x80 else 2 + (der[1] & 0x7f)
        values = []
        for _ in range(2):
            assert der[index] == 0x02
            length = der[index + 1]
            values.append(int.from_bytes(der[index + 2:index + 2 + length], 'big'))
            index += 2 + length
        return b''.join(v.to_bytes(size, 'big') for v in values)


def token(key: Key, alg: str = 'RS256', header=None, signature=None, **claims) -> str:
    '''A JSON Web Token in the JWS Compact Serialization signed with key; claims default to a token for the invoker "inv-1" that is valid for an hour'''
    body = {'iss': 'inv-1', 'scope': '3gpp#aef-1:3gpp-mas-configuration', 'exp': int(time.time()) + 3600}
    body.update(claims)
    head = {'alg': alg, 'typ': 'JWT'}
    head.update(header or {})
    signing_input = b64u(json.dumps(head).encode()) + '.' + b64u(json.dumps(body).encode())
    sig = signature if signature is not None else key.sign(alg, signing_input.encode())
    return signing_input + '.' + b64u(sig)


class Directory(object):
    def __enter__(self):
        self.path = tempfile.mkdtemp(prefix='capif-test-')
        return self.path

    def __exit__(self, *args):
        shutil.rmtree(self.path, ignore_errors=True)


def capif_options(directory: str, token_signing_key: str, **extra) -> dict:
    '''A complete section 5gms_as.capif: CAPIF supported at M3 with a registration at the double of the CAPIF core function'''
    provider_key = os.path.join(directory, 'provider.pub')
    with open(provider_key, 'w') as f:
        f.write('-----BEGIN PUBLIC KEY-----\nMFkw\n-----END PUBLIC KEY-----\n')
    options = {'m3': 'true', 'token_signing_key': token_signing_key, 'core_url': 'https://ccf.example/capif/', 'registration_security': 'reg-sec',
               'registration_public_key': provider_key}
    options.update(extra)
    return options


ROLES = ('AEF', 'APF', 'AMF')
PROTOCOLS = ('HTTP_1_1', 'HTTP_2', 'MQTT', 'WEBSOCKET')
FORMATS = ('JSON', 'XML', 'PROTOBUF3')
METHODS = ('PSK', 'PKI', 'OAUTH')
GRANTS = ('CLIENT_CREDENTIALS', 'AUTHORIZATION_CODE', 'AUTHORIZATION_CODE_WITH_PKCE')


def problems_enrolment(d):
    '''What the APIProviderEnrolmentDetails of the CAPIF_API_Provider_Management_API requires in a POST (TS 29.222 clause 8.9)'''
    if not isinstance(d, dict) or not isinstance(d.get('regSec'), str):
        return ['regSec is required']
    found = []
    if 'apiProvDomId' in d:
        found.append('apiProvDomId shall not be present in the POST')
    functions = d.get('apiProvFuncs')
    if functions is not None and (not isinstance(functions, list) or not functions):
        found.append('apiProvFuncs needs at least one item')
    for f in functions or []:
        if 'apiProvFuncId' in f:
            found.append('apiProvFuncId shall not be present in the POST')
        if f.get('apiProvFuncRole') not in ROLES:
            found.append('apiProvFuncRole is required: AEF, APF or AMF')
        if not isinstance(f.get('regInfo'), dict) or not isinstance(f['regInfo'].get('apiProvPubKey'), str):
            found.append('regInfo.apiProvPubKey is required')
    return found


def problems_api(d):
    '''What the ServiceAPIDescription of the CAPIF_Publish_Service_API requires in a POST (TS 29.222 clause 8.2)'''
    if not isinstance(d, dict) or not isinstance(d.get('apiName'), str):
        return ['apiName is required']
    found = []
    if 'apiId' in d:
        found.append('apiId shall not be present in the POST')
    profiles = d.get('aefProfiles')
    if profiles is not None and (not isinstance(profiles, list) or not profiles):
        found.append('aefProfiles needs at least one item')
    for a in profiles or []:
        if not isinstance(a.get('aefId'), str):
            found.append('aefId is required')
        if not isinstance(a.get('versions'), list) or not a['versions'] or not all(isinstance(v.get('apiVersion'), str) for v in a['versions']):
            found.append('versions with an apiVersion are required')
        if ('domainName' in a) == ('interfaceDescriptions' in a):
            found.append('exactly one of domainName and interfaceDescriptions is required')
        if 'protocol' in a and a['protocol'] not in PROTOCOLS:
            found.append('protocol')
        if 'dataFormat' in a and a['dataFormat'] not in FORMATS:
            found.append('dataFormat')
        if any(m not in METHODS for m in a.get('securityMethods', [])):
            found.append('securityMethods')
        if any(g not in GRANTS for g in a.get('grantTypes', [])):
            found.append('grantTypes')
        for i in a.get('interfaceDescriptions', []):
            if not any(k in i for k in ('ipv4Addr', 'ipv6Addr', 'fqdn')):
                found.append('an interface description names an address')
            if any(m not in METHODS for m in i.get('securityMethods', [])):
                found.append('interface securityMethods')
    return found


class CcfDouble(object):
    '''A test double of the CAPIF core function over an httpx transport: it answers only what the 5GMS AS calls, with the bodies that the OpenAPI files of
    TS 29.222 describe, and checks the required members. A request that does not pass is answered 400. Nothing here is a CAPIF core function.'''
    ROOT = 'https://ccf.example/capif'

    def __init__(self):
        self.requests = []          # (method, path, query, headers, body text)
        self.registrations = {}
        self.published = {}
        self.fail = {}              # (method, path prefix) -> status or an exception to raise, once
        self.counter = 0
        # the invoker side: the invokers that were onboarded, the certificate that the double gives them, the key that signs the access tokens
        self.invokers = {}
        self.certificate = '-----BEGIN CERTIFICATE-----\nMIIB\n-----END CERTIFICATE-----\n'
        self.onboarding_status = 201
        self.selected_method = None
        self.signing_key = None
        self.tokens = 0
        self.expires_in = 3600
        self.token_type = 'Bearer'

    def transport(self):
        import httpx
        return httpx.MockTransport(self.handle)

    @staticmethod
    def json_response(status, body=None, location=None):
        import httpx
        headers = {'content-type': 'application/json'} if body is not None else {}
        if location:
            headers['location'] = location
        return httpx.Response(status, content=json.dumps(body).encode() if body is not None else b'', headers=headers)

    def handle(self, request):
        import httpx
        path = request.url.path
        body = request.content.decode('utf-8', 'replace')
        self.requests.append((request.method, path, request.url.query.decode(), dict(request.headers), body))
        for (method, prefix), what in list(self.fail.items()):
            if request.method == method and path.startswith(prefix):
                del self.fail[(method, prefix)]
                if isinstance(what, Exception):
                    raise what
                return self.json_response(what, {'title': 'failure', 'status': what})
        root = httpx.URL(self.ROOT).path
        parts = path[len(root):].strip('/').split('/') if path.startswith(root + '/') else []
        try:
            doc = json.loads(body) if body else None
        except ValueError:
            doc = None
        result = self.provider(request, parts, doc)
        return result if result is not None else self.json_response(404, {'title': 'Not Found', 'status': 404})

    def provider(self, request, parts, doc):
        if parts[:3] == ['api-provider-management', 'v1', 'registrations']:
            if request.method == 'POST' and len(parts) == 3:
                bad = problems_enrolment(doc)
                if bad:
                    return self.json_response(400, {'title': 'Bad Request', 'status': 400, 'detail': '; '.join(bad)})
                self.counter += 1
                rid = 'reg-%d' % self.counter
                for f in doc.get('apiProvFuncs', []):
                    f['apiProvFuncId'] = '%s-%d' % (f['apiProvFuncRole'].lower(), self.counter)
                doc['apiProvDomId'] = 'dom-%d' % self.counter
                self.registrations[rid] = doc
                return self.json_response(201, doc, self.ROOT + '/api-provider-management/v1/registrations/' + rid)
            if request.method == 'DELETE' and len(parts) == 4 and parts[3] in self.registrations:
                del self.registrations[parts[3]]
                return self.json_response(204)
        elif parts[:2] == ['published-apis', 'v1'] and len(parts) >= 4 and parts[3] == 'service-apis':
            known = {f['apiProvFuncId'] for r in self.registrations.values() for f in r.get('apiProvFuncs', []) if f['apiProvFuncRole'] == 'APF'}
            if request.method == 'POST' and len(parts) == 4 and parts[2] in known:
                bad = problems_api(doc)
                if bad:
                    return self.json_response(400, {'title': 'Bad Request', 'status': 400, 'detail': '; '.join(bad)})
                self.counter += 1
                sid = 'api-%d' % self.counter
                doc['apiId'] = sid
                self.published[sid] = doc
                return self.json_response(201, doc, self.ROOT + '/published-apis/v1/%s/service-apis/%s' % (parts[2], sid))
            if request.method == 'DELETE' and len(parts) == 5 and parts[4] in self.published:
                del self.published[parts[4]]
                return self.json_response(204)
        elif parts[:3] == ['capif-security', 'v1', 'trustedInvokers'] and len(parts) == 4 and request.method == 'GET':
            # Obtain_API_Invoker_Info: the security information of an API invoker with the authentication information
            if parts[3] == 'unknown-invoker':
                return self.json_response(404, {'title': 'Not Found', 'status': 404})
            if request.url.query.decode() != 'authenticationInfo=true':
                return self.json_response(400, {'title': 'Bad Request', 'status': 400})
            return self.json_response(200, {'securityInfo': [{'aefId': 'aef-1', 'prefSecurityMethods': ['OAUTH'], 'authenticationInfo': 'x'}],
                                            'notificationDestination': 'http://invoker.example.net/notify'})
        return self.invoker(request, parts, doc)

    def invoker(self, request, parts, doc):
        '''The CAPIF-1e and CAPIF-2e operations of an API invoker: onboarding, discovery, the security method and the access token'''
        if parts == ['api-invoker-management', 'v1', 'onboardedInvokers'] and request.method == 'POST':
            problems = []
            if not isinstance(doc, dict) or not isinstance(doc.get('notificationDestination'), str):
                problems.append('notificationDestination is required')
            elif not isinstance(doc.get('onboardingInformation'), dict) or not isinstance(doc['onboardingInformation'].get('apiInvokerPublicKey'), str):
                problems.append('onboardingInformation.apiInvokerPublicKey is required')
            if problems:
                return self.json_response(400, {'title': 'Bad Request', 'status': 400, 'detail': '; '.join(problems)})
            self.counter += 1
            doc['apiInvokerId'] = 'inv-%d' % self.counter
            doc['onboardingInformation']['apiInvokerCertificate'] = self.certificate
            doc['onboardingInformation']['onboardingSecret'] = 'secret-%d' % self.counter
            self.invokers[doc['apiInvokerId']] = doc
            return self.json_response(self.onboarding_status, doc, self.ROOT + '/api-invoker-management/v1/onboardedInvokers/' + doc['apiInvokerId'])
        if parts == ['service-apis', 'v1', 'allServiceAPIs'] and request.method == 'GET':
            query = dict(request.url.params)
            if query.get('api-invoker-id') not in self.invokers:
                return self.json_response(403, {'title': 'Forbidden', 'status': 403})
            found = [api for api in self.published.values() if api['apiName'] == query.get('api-name')]
            return self.json_response(200, {'serviceAPIDescriptions': found})
        if parts[:3] == ['capif-security', 'v1', 'trustedInvokers'] and len(parts) == 4 and request.method == 'PUT':
            invoker = parts[3]
            if invoker not in self.invokers or not isinstance(doc, dict) or not isinstance(doc.get('notificationDestination'), str) or not doc.get('securityInfo'):
                return self.json_response(400, {'title': 'Bad Request', 'status': 400})
            for info in doc['securityInfo']:
                if not info.get('prefSecurityMethods') or not (info.get('aefId') or info.get('apiId')):
                    return self.json_response(400, {'title': 'Bad Request', 'status': 400})
                info['selSecurityMethod'] = self.selected_method if self.selected_method is not None else info['prefSecurityMethods'][0]
            return self.json_response(201, doc, self.ROOT + '/capif-security/v1/trustedInvokers/' + invoker)
        if parts[:3] == ['capif-security', 'v1', 'securities'] and len(parts) == 5 and parts[4] == 'token':
            return self.token(request, parts[3])
        return None

    def token(self, request, invoker):
        import urllib.parse
        form = {k: v[0] for k, v in urllib.parse.parse_qs(request.content.decode()).items()}
        content_type = request.headers.get('content-type', '')
        if request.method != 'POST' or not content_type.startswith('application/x-www-form-urlencoded'):
            return self.json_response(400, {'error': 'invalid_request'})
        if invoker not in self.invokers or form.get('grant_type') != 'client_credentials':
            return self.json_response(400, {'error': 'unsupported_grant_type'})
        if form.get('client_id') != invoker or form.get('client_secret') != self.invokers[invoker]['onboardingInformation']['onboardingSecret']:
            return self.json_response(401, {'error': 'invalid_client'})
        if not form.get('scope', '').startswith('3gpp#'):
            return self.json_response(400, {'error': 'invalid_scope'})
        self.tokens += 1
        text = token(self.signing_key, iss=invoker, scope=form['scope'], exp=int(time.time()) + self.expires_in, jti=self.tokens)
        return self.json_response(200, {'access_token': text, 'token_type': self.token_type, 'expires_in': self.expires_in, 'scope': form['scope']})
