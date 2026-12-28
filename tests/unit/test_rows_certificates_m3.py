# Tests, through the whole AS (HTTP requests of an M3 client to the M3 server of the AS, TLS connections and HTTP requests of a Media Player at M4d to the OpenResty of the AS, a
# mock origin), of the Server Certificates Configuration API of the AS: TS 26.512 clauses 4.5.2 and 9.2 and the OpenAPI file TS26512_Mas_Configuration_ServerCertificates.yaml.
# Each test carries the identifiers of the requirement rows that it proves. The certificates and the keys come from the openssl program (tests/unit/pem_support.py).
# License: 5G-MAG Public License (v1.0)
import http.client
import os
import socket
import ssl
import unittest

import yaml

from tests.unit.as_rig import ApplicationServer, M3, RealAS, problem_of
from tests.unit.nginx_rig import free_port
from tests.unit.pem_support import HAVE_OPENSSL, certificate_and_key

SPECS = os.path.expanduser('~/.local/share/standards/3gpp/Rel-19')
CERTS = '/certificates'
HOSTING = '/content-hosting-configurations'
PEM = {'Content-Type': 'application/x-pem-file'}


def api_methods():
    '''{path: the methods that the pinned OpenAPI file of the Server Certificates Configuration API defines for it}'''
    with open(os.path.join(SPECS, 'TS_26.512/19.3.0/TS26512_Mas_Configuration_ServerCertificates.yaml')) as fh:
        document = yaml.safe_load(fh)
    return {path: {method.upper() for method, operation in item.items() if isinstance(operation, dict)} for path, item in document['paths'].items()}


def problem_properties():
    '''The names and the types of the properties of ProblemDetails in the pinned OpenAPI file of TS 29.571'''
    with open(os.path.join(SPECS, 'TS_29.571/19.8.0/TS29571_CommonData.yaml')) as fh:
        return yaml.safe_load(fh)['components']['schemas']['ProblemDetails']['properties']


def bundle(kind='prime256v1', cn='as.example.net'):
    '''The PEM bundle of a certificate and its private key'''
    certificate, key = certificate_and_key(kind, cn)
    return certificate + key


def der(kind='prime256v1', cn='as.example.net'):
    return ssl.PEM_cert_to_DER_cert(certificate_and_key(kind, cn)[0])


class TlsAtM4d(http.client.HTTPSConnection):
    '''A TLS connection to the port of the AS for https with the server name of the service location (the certificate is not verified: the test compares it)'''
    def __init__(self, port, server_name):
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
        super().__init__(server_name, port, context=context, timeout=10)

    def connect(self):
        sock = socket.create_connection(('127.0.0.1', self.port), self.timeout)
        self.sock = self._context.wrap_socket(sock, server_hostname=self.host)

    def presented(self):
        '''The certificate (DER) that the AS presents for the server name'''
        self.connect()
        try:
            return self.sock.getpeercert(binary_form=True)
        finally:
            self.close()

    def get(self, path):
        '''(status, body) of a GET'''
        self.request('GET', path, headers={'Host': self.host})
        response = self.getresponse()
        try:
            return response.status, response.read()
        finally:
            self.close()


@unittest.skipUnless(HAVE_OPENSSL, 'no openssl program')
class CertificatesAtM3(RealAS):
    @classmethod
    def setUpClass(cls):
        cls.https_port = free_port()
        cls.extra_config = 'https_port = %d\n' % cls.https_port
        super().setUpClass()

    def create(self, name, pem=None, expect=201):
        '''A Server Certificate resource of the identifier name (destroyed when the test is over, after the Content Hosting Configurations that refer to it)'''
        response = self.server.m3.post(CERTS + '/' + name, content=(pem or bundle()).encode(), headers=PEM)
        self.assertEqual(response.status_code, expect, response.text)
        if expect == 201:
            self.addCleanup(lambda: self.server.m3.delete(CERTS + '/' + name))
        return response

    def service_location(self, certificate_id, host, name, expect=201):
        '''A Content Hosting Configuration whose distribution is served at https://host/m4d/<name>/ with the Server Certificate resource of the identifier'''
        return self.provision(expect=expect, host=host, dist={'baseURL': 'https://%s/m4d/%s/' % (host, name), 'certificateId': certificate_id})

    def test_3113fc69e20b_retrieval_of_an_individual_server_certificate_is_not_permitted(self):
        # TS 26.512 clause 4.5.2.4: retrieval of individual Server Certificate resources from the 5GMS AS is not permitted at reference point M3.
        # The pinned OpenAPI file has no GET for the resource; the AS answers 405 with the methods that it has, and the private key is not given back
        self.create('no-retrieval')
        defined = api_methods()[CERTS + '/{afResourceId}']
        self.assertEqual(defined, {'POST', 'PUT', 'DELETE'})
        for name in ('no-retrieval', 'never-there'):
            with self.subTest(resource=name):
                response = self.server.m3.get(CERTS + '/' + name)
                self.assertEqual(response.status_code, 405)
                self.assertEqual({m.strip() for m in response.headers['allow'].split(',')}, defined)
                self.assertNotIn('PRIVATE KEY', response.text)
                self.assertNotIn('CERTIFICATE', response.text)

    def test_724669f0f4f3_the_request_body_of_a_destroy_shall_be_empty(self):
        # TS 26.512 clause 4.5.2.6: the request body shall be empty. The OpenAPI file lists 413 for the operation: with a body the resource is not destroyed
        self.assertIn('413', self.operation_statuses(CERTS + '/{afResourceId}', 'delete'))
        self.create('body-on-delete')
        for body in (b'x', bundle().encode()):
            with self.subTest(body=body[:5]):
                response = self.server.m3.request('DELETE', CERTS + '/body-on-delete', content=body)
                problem_of(self, response, 413)
                self.assertIn('body-on-delete', self.server.m3.get(CERTS).json())
        self.assertEqual(self.server.m3.delete(CERTS + '/body-on-delete').status_code, 204)

    @staticmethod
    def operation_statuses(path, method):
        with open(os.path.join(SPECS, 'TS_26.512/19.3.0/TS26512_Mas_Configuration_ServerCertificates.yaml')) as fh:
            return set(yaml.safe_load(fh)['paths'][path][method]['responses'])

    def test_7d2744c5433c_the_target_resource_of_an_update_and_of_a_destroy_is_the_one_in_the_request_url(self):
        # TS 26.512 clause 4.5.2.5 and 4.5.2.6: the target resource shall be indicated in the request URL. Of two resources only the one in the URL is replaced or destroyed,
        # and a request to the collection URL has no target: it is not one of the operations of the API
        self.create('target-a', bundle(cn='a.example.net'))
        self.create('target-b', bundle(cn='b.example.net'))
        self.assertEqual(self.server.m3.put(CERTS + '/target-a', content=bundle('ed25519', 'a.example.net').encode(), headers=PEM).status_code, 200)
        # the other one is as it was: the same bundle is the no-op, the new bundle of the first one is a no-op now
        self.assertEqual(self.server.m3.put(CERTS + '/target-b', content=bundle(cn='b.example.net').encode(), headers=PEM).status_code, 204)
        self.assertEqual(self.server.m3.put(CERTS + '/target-a', content=bundle('ed25519', 'a.example.net').encode(), headers=PEM).status_code, 204)
        self.assertEqual(self.server.m3.delete(CERTS + '/target-b').status_code, 204)
        listed = self.server.m3.get(CERTS).json()
        self.assertIn('target-a', listed)
        self.assertNotIn('target-b', listed)
        for method in ('PUT', 'DELETE'):
            with self.subTest(method=method):
                self.assertEqual(self.server.m3.request(method, CERTS, content=bundle().encode() if method == 'PUT' else None, headers=PEM).status_code, 405)
        self.assertIn('target-a', self.server.m3.get(CERTS).json())

    def test_b3492f282a5e_6bec4e9e01f6_4d404e33d063_0d4678f7c010_a_distribution_that_references_a_server_certificate_has_it_presented_with_tls_at_m4(self):
        # TS 26.512 clause 9.2.1: X.509 server certificates may be referenced by a Content Hosting Configuration and subsequently presented by the 5GMS AS instance to 5GMS Clients
        # connecting to it at reference point M4 using Transport Layer Security. Two service locations on the port for https, each with a certificate of its own: the one that the
        # client connects to by its server name is presented (the identifier of the resource is nominated by the 5GMS AF), and the media is delivered through the connection
        self.create('presented-a', bundle(cn='a.tls.example.net'))
        self.create('presented-b', bundle('ed25519', 'b.tls.example.net'))
        self.service_location('presented-a', 'a.tls.example.net', 'presented-a')
        self.service_location('presented-b', 'b.tls.example.net', 'presented-b')
        self.assertEqual(TlsAtM4d(self.https_port, 'a.tls.example.net').presented(), der(cn='a.tls.example.net'))
        self.assertEqual(TlsAtM4d(self.https_port, 'b.tls.example.net').presented(), der('ed25519', 'b.tls.example.net'))
        self.assertEqual(TlsAtM4d(self.https_port, 'a.tls.example.net').get('/m4d/presented-a/seg.m4s'), (200, b'segment'))
        self.assertEqual(TlsAtM4d(self.https_port, 'b.tls.example.net').get('/m4d/presented-b/other.bin'), (200, b'other'))

    def test_c630c7f94bda_5c38b2aa436f_c8cd76ac6abf_e1c204147a9c_the_resources_are_in_a_flat_collection_that_is_enumerated_at_the_collection_url(self):
        # TS 26.512 clause 9.2.1: all Server Certificate resources are held by the 5GMS AS instance in a flat collection; clause 4.5.2.2: the request URL shall be that of the
        # Server Certificates collection; if the operation is successful, the 5GMS AS shall return an HTTP 200 (OK) response and the resource body shall be a JSON array of
        # Server Certificate resource identifiers. A resource has no collection below it
        self.create('flat-one')
        self.create('flat two ü')
        response = self.server.m3.get(CERTS)
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.headers['content-type'].startswith('application/json'))
        listed = response.json()
        self.assertIsInstance(listed, list)
        self.assertTrue(all(isinstance(item, str) for item in listed))
        self.assertLessEqual({'flat-one', 'flat two ü'}, set(listed))
        self.assertEqual(self.server.m3.get(CERTS + '/flat-one/certificates').status_code, 404)
        self.assertEqual(self.server.m3.post(CERTS + '/flat-one/inner', content=bundle().encode(), headers=PEM).status_code, 404)
        # the collection URL takes no other operation: the resources are created below it
        self.assertEqual(self.server.m3.post(CERTS, content=bundle().encode(), headers=PEM).status_code, 405)

    def test_486d183a553a_the_array_is_empty_when_no_server_certificate_resource_exists(self):
        # TS 26.512 clause 4.5.2.2: the array shall be empty if no Server Certificate resources currently exist in the collection
        server = ApplicationServer()
        self.addCleanup(server.stop)
        response = server.m3.get(CERTS)
        self.assertEqual((response.status_code, response.json()), (200, []))
        self.assertEqual(server.m3.post(CERTS + '/once', content=bundle().encode(), headers=PEM).status_code, 201)
        self.assertEqual(server.m3.get(CERTS).json(), ['once'])
        self.assertEqual(server.m3.delete(CERTS + '/once').status_code, 204)
        self.assertEqual(server.m3.get(CERTS).json(), [])

    def test_a513dbf010a3_7dd3cf0e34e9_0b63663d1bec_a_resource_is_created_from_a_pem_bundle_with_the_certificate_and_the_private_key(self):
        # TS 26.512 clause 4.5.2.3: the AF nominates the identifier as part of the request URL, and a representation of the resource, in the form of a PEM-formatted X.509 certificate
        # bundle that includes the private key, shall be provided as the request body; the answer is 201 with an empty body. Clause 4.5.2.1: each resource is represented by such a bundle
        self.assertIn('201', self.operation_statuses(CERTS + '/{afResourceId}', 'post'))
        certificate, key = certificate_and_key()
        response = self.create('created')
        self.assertEqual((response.content, response.headers['location']), (b'', str(self.server.m3.base_url).rstrip('/') + CERTS + '/created'))
        self.assertIn('created', self.server.m3.get(CERTS).json())
        # the certificate and the key, in the order of the bundle or in the other one, with a chain
        self.create('reversed', key + certificate)
        self.create('chain', certificate + certificate_and_key('rsa', 'ca.example.net')[0] + key)
        # a representation that is not the bundle of a certificate with its private key: the certificate alone, the key alone, text, nothing
        for name, content in (('cert-only', certificate), ('key-only', key), ('text', 'not a bundle'), ('empty', '')):
            with self.subTest(content=name):
                problem_of(self, self.server.m3.post(CERTS + '/' + name, content=content.encode(), headers=PEM), 400)
                self.assertNotIn(name, self.server.m3.get(CERTS).json())
        # the representation is the one of the media type of the OpenAPI file
        self.assertEqual(self.server.m3.post(CERTS + '/wrong-type', content=bundle().encode(), headers={'Content-Type': 'text/plain'}).status_code, 415)

    def test_db557a4c4462_46c32d7665c7_a_resource_is_replaced_by_a_pem_bundle_with_the_certificate_and_the_private_key(self):
        # TS 26.512 clause 4.5.2.5: the replacement resource representation, in the form of a PEM-formatted X.509 certificate bundle that includes the private key, shall be provided
        # as the request body; the answer is 200 with an empty body
        certificate, key = certificate_and_key('ed25519', 'replace.example.net')
        self.create('replaced')
        response = self.server.m3.put(CERTS + '/replaced', content=(certificate + key).encode(), headers=PEM)
        self.assertEqual((response.status_code, response.content), (200, b''))
        for name, content in (('cert-only', certificate), ('key-only', key), ('text', 'not a bundle'), ('empty', '')):
            with self.subTest(content=name):
                problem_of(self, self.server.m3.put(CERTS + '/replaced', content=content.encode(), headers=PEM), 400)
        # what was replaced is still the bundle that was accepted
        self.assertEqual(self.server.m3.put(CERTS + '/replaced', content=(certificate + key).encode(), headers=PEM).status_code, 204)

    def test_b1d43a85dc10_5828b404876c_a_resource_that_exists_cannot_be_created_again_and_the_error_is_a_problem_details_document(self):
        # TS 26.512 clause 4.5.2.3: if a Server Certificate resource already exists at the request URL an HTTP 409 (Conflict) error response shall be returned by the 5GMS AS. The
        # response body shall be a ProblemDetails document as specified in clause 5.2.4.1 of TS 29.571
        self.create('twice')
        response = self.server.m3.post(CERTS + '/twice', content=bundle('ed25519').encode(), headers=PEM)
        document = problem_of(self, response, 409)
        self.assertLessEqual(set(document), set(problem_properties()))
        self.assertIsInstance(document['status'], int)
        self.assertIsInstance(document['title'], str)

    def test_2c8910312ad4_9c7855a6a69c_d184f821df2e_60b66d992375_8b1ff9aefee4_53079a445621_an_update_or_a_destroy_of_a_resource_that_is_not_there_is_404_or_410_with_a_problem_details_document(self):
        # TS 26.512 clauses 4.5.2.5 and 4.5.2.6: if a Server Certificate resource previously existed at the request URL and was destroyed an HTTP 410 (Gone) error response should
        # be returned; otherwise, if no resource exists at the request URL an HTTP 404 (Not Found) error response shall be returned. In either case the response body shall be a
        # ProblemDetails document as specified in clause 5.2.4.1 of TS 29.571
        self.create('gone-soon')
        self.assertEqual(self.server.m3.delete(CERTS + '/gone-soon').status_code, 204)
        for status, name in ((404, 'never-existed'), (410, 'gone-soon')):
            for method, content in (('PUT', bundle().encode()), ('DELETE', None)):
                with self.subTest(status=status, method=method):
                    document = problem_of(self, self.server.m3.request(method, CERTS + '/' + name, content=content, headers=PEM if content else None), status)
                    self.assertLessEqual(set(document), set(problem_properties()))
        # clause 4.5.2.6: any subsequent attempt to recreate a Server Certificate resource with the same resource identifier shall fail as specified in clause 4.5.2.3; there
        # the creation fails with 410 (a resource that previously existed at the request URL and was destroyed) and a ProblemDetails document
        problem_of(self, self.server.m3.post(CERTS + '/gone-soon', content=bundle().encode(), headers=PEM), 410)

    def test_ea4673c4ba8e_a_replacement_bundle_identical_to_the_current_one_is_204_with_an_empty_body_and_changes_nothing(self):
        # TS 26.512 clause 4.5.2.5: if the replacement PEM bundle is identical to the current resource representation the 5GMS AS shall return an HTTP 204 (No Content)
        # response with an empty response body to indicate a "no-op". The pinned OpenAPI file has 204 for the operation
        self.assertIn('204', self.operation_statuses(CERTS + '/{afResourceId}', 'put'))
        self.create('no-op', bundle(cn='noop.tls.example.net'))
        self.service_location('no-op', 'noop.tls.example.net', 'no-op')
        # a bundle with Windows line ends is identical to itself, byte for byte
        crlf = bundle('ed25519', 'noop.tls.example.net').replace('\n', '\r\n')
        self.assertEqual(self.server.m3.put(CERTS + '/no-op', content=crlf.encode(), headers=PEM).status_code, 200)
        for _ in range(2):
            response = self.server.m3.put(CERTS + '/no-op', content=crlf.encode(), headers=PEM)
            self.assertEqual((response.status_code, response.content), (204, b''))
        # nothing changed: the certificate that the AS presents is still the one of the bundle
        self.assertEqual(TlsAtM4d(self.https_port, 'noop.tls.example.net').presented(), der('ed25519', 'noop.tls.example.net'))
        # a bundle that is not identical (here: a line end less) is a replacement, with 200 and an empty body
        response = self.server.m3.put(CERTS + '/no-op', content=crlf.rstrip().encode(), headers=PEM)
        self.assertEqual((response.status_code, response.content), (200, b''))

    def test_2c0622428e4a_a_destroy_that_succeeds_is_204_with_an_empty_body_and_the_certificate_is_gone(self):
        # TS 26.512 clause 4.5.2.6: if the operation is successful, the 5GMS AS shall return an HTTP 204 (No Content) response with an empty response body. The pinned OpenAPI file
        # has 204 for the operation
        self.assertIn('204', self.operation_statuses(CERTS + '/{afResourceId}', 'delete'))
        self.create('destroyed-now')
        stored = os.path.join(self.server.dir, 'as', 'certificates')
        self.assertIn('destroyed-now', os.listdir(stored))
        response = self.server.m3.delete(CERTS + '/destroyed-now')
        self.assertEqual((response.status_code, response.content), (204, b''))
        self.assertNotIn('destroyed-now', self.server.m3.get(CERTS).json())
        self.assertNotIn('destroyed-now', os.listdir(stored))

    def test_f08ea8f55ad9_a_server_certificate_that_a_content_hosting_configuration_references_is_not_destroyed(self):
        # TS 26.512 table 9.2.2-1 and clause 4.5.2.6: attempting to destroy a Server Certificate resource that is referenced by a Content Hosting Configuration or Content Publishing
        # Configuration is an error: an HTTP 409 (Conflict) error response shall be returned by the 5GMS AS with a ProblemDetails document
        self.create('in-use', bundle(cn='use.tls.example.net'))
        svc = self.service_location('in-use', 'use.tls.example.net', 'in-use')
        problem_of(self, self.server.m3.delete(CERTS + '/in-use'), 409)
        self.assertIn('in-use', self.server.m3.get(CERTS).json())
        # the certificate is still presented
        self.assertEqual(TlsAtM4d(self.https_port, 'use.tls.example.net').presented(), der(cn='use.tls.example.net'))
        # when the configuration is gone the destroy is not an error
        self.assertEqual(self.server.m3.delete(HOSTING + '/' + svc.id).status_code, 204)
        self.assertEqual(self.server.m3.delete(CERTS + '/in-use').status_code, 204)
        self.assertNotIn('in-use', self.server.m3.get(CERTS).json())

    def test_fceaa4254aa1_the_as_confirms_a_configuration_only_when_it_is_in_use(self):
        # TS 26.501 clause 7.2 step 3: the 5GMSd AS instance(s) confirm successful provisioning to the 5GMSd AF. The answer 201 of a
        # Content Hosting Configuration and the answer 200 of a replaced certificate come when the web proxy uses them: the next request of a client is served with them
        self.create('applied', bundle(cn='applied.tls.example.net'))
        self.service_location('applied', 'applied.tls.example.net', 'applied')
        self.assertEqual(TlsAtM4d(self.https_port, 'applied.tls.example.net').get('/m4d/applied/seg.m4s'), (200, b'segment'))
        self.assertEqual(TlsAtM4d(self.https_port, 'applied.tls.example.net').presented(), der(cn='applied.tls.example.net'))
        response = self.server.m3.put(CERTS + '/applied', content=bundle('ed25519', 'applied.tls.example.net').encode(), headers=PEM)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(TlsAtM4d(self.https_port, 'applied.tls.example.net').presented(), der('ed25519', 'applied.tls.example.net'))
        # a bundle that the web proxy cannot use is not confirmed: the answer is not a success and the certificate in use stays
        problem_of(self, self.server.m3.put(CERTS + '/applied', content=bundle().replace('BEGIN CERTIFICATE', 'BEGIN CERTIFICATX').encode(), headers=PEM), 400)
        self.assertEqual(TlsAtM4d(self.https_port, 'applied.tls.example.net').presented(), der('ed25519', 'applied.tls.example.net'))

    def test_046ce1cf043a_1750bbbba742_5e0a775368d6_db9e5e326349_the_operations_are_at_the_paths_of_the_api_below_the_base_path_of_version_v1(self):
        # TS 26.512 clause 6.1.2: the resource URI is {apiRoot}/{apiName}/{apiVersion}/{apiSpecificResourceUriPart}, with {apiVersion} set to "v1" in this release and the last
        # part as specified in clause 9; clause 9.2.2, table 9.2.2-1: the base path is {apiRoot}/3gpp-mas-configuration/{apiVersion}/certificates/ and the sub-resource path, if any,
        # is appended to it: GET of the collection, POST, PUT and DELETE of the resource. The procedures of clause 4.5.2 are realised by these operations
        root = 'http://127.0.0.1:%d/3gpp-mas-configuration' % self.server.m3_port
        self.assertEqual(M3, '/3gpp-mas-configuration/v1')
        self.assertEqual(self.server.m3.post(root + '/v1/certificates/by-path', content=bundle().encode(), headers=PEM).status_code, 201)
        self.addCleanup(lambda: self.server.m3.delete(root + '/v1/certificates/by-path'))
        self.assertIn('by-path', self.server.m3.get(root + '/v1/certificates').json())
        self.assertEqual(self.server.m3.put(root + '/v1/certificates/by-path', content=bundle('ed25519').encode(), headers=PEM).status_code, 200)
        # no other version has the API: an API version in the URI that is not supported is answered with 400 and the cause INVALID_API (TS 29.500 clause 5.2.7.2); no other place has it
        for url in (root + '/v2/certificates', root + '/v3/certificates', root + '/certificates'):
            with self.subTest(url=url):
                self.assertEqual(problem_of(self, self.server.m3.get(url), 400)['cause'], 'INVALID_API')
        for url in (root + '/v1/certificate', 'http://127.0.0.1:%d/certificates' % self.server.m3_port):
            with self.subTest(url=url):
                self.assertEqual(self.server.m3.get(url).status_code, 404)
        # the table: the collection takes GET, the resource POST, PUT and DELETE, nothing else
        for path, allowed in ((root + '/v1/certificates', {'GET'}), (root + '/v1/certificates/by-path', {'POST', 'PUT', 'DELETE'})):
            for method in ('GET', 'POST', 'PUT', 'DELETE', 'PATCH'):
                if method not in allowed:
                    with self.subTest(path=path, method=method):
                        self.assertEqual(self.server.m3.request(method, path, content=b'', headers=PEM).status_code, 405)
        self.assertEqual(api_methods(), {'/certificates': {'GET'}, '/certificates/{afResourceId}': {'POST', 'PUT', 'DELETE'}})
        # the other APIs of the AS are below the same version
        for part in ('content-hosting-configurations', 'content-preparation-templates'):
            with self.subTest(part=part):
                self.assertEqual(self.server.m3.get(root + '/v1/' + part).status_code, 200)
                self.assertEqual(problem_of(self, self.server.m3.get(root + '/v2/' + part), 400)['cause'], 'INVALID_API')
