# Tests of the HTTP versions and the ports of the endpoints of the AS at reference points M2d, M4d and M10d: HTTP/1.1 at the endpoints of the whole AS (a child process with
# OpenResty, HTTP and TLS clients), HTTP/3 over QUIC with TLS 1.3 (the QUIC client of the openssl program), the default listening ports in what the AS writes for its web proxy,
# and the push of objects to a downstream AS (a mock of it records the messages) (TS 26.512 clauses 6.0.2.2 and 6.2.1.2).
# Each test carries the identifiers of the requirement rows that it proves.
# License: 5G-MAG Public License (v1.0)
import asyncio
import http.client
import http.server
import logging
import os
import shutil
import ssl
import subprocess
import tempfile
import threading
import time
import unittest

from rt_5gms_as.context import Context
from rt_5gms_as.proxies.openresty import OpenRestyServerConfig
from tests.unit.as_rig import ApplicationServer, RealAS
from tests.unit.nginx_rig import OPENRESTY, chc_dict, free_port
from tests.unit.pem_support import HAVE_OPENSSL
from tests.unit.test_rows_certificates_m3 import CERTS, PEM, TlsAtM4d, bundle, der

PUSH_INTERFACE_2 = 'http://dashif.org/ingest/v1.2/interface-2'


def _quic_available():
    '''Whether this machine can run the QUIC test: the openssl program has a QUIC client (3.2 or later) and the web proxy is built with the HTTP/3 module'''
    if not HAVE_OPENSSL:
        return False
    try:
        client = subprocess.run(['openssl', 's_client', '-help'], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=20).stdout.decode('utf-8', 'replace')
        proxy = subprocess.run([OPENRESTY, '-V'], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=20).stdout.decode('utf-8', 'replace')
    except (OSError, subprocess.SubprocessError):
        return False
    return '-quic' in client and '--with-http_v3_module' in proxy
HOSTING = '/content-hosting-configurations'


class Alpn11(TlsAtM4d):
    '''A TLS connection that asks for HTTP/1.1 by ALPN, and tells the HTTP version of the response'''
    def __init__(self, port, server_name):
        super().__init__(port, server_name)
        self._context.set_alpn_protocols(['http/1.1'])

    def exchange(self, path):
        '''(status, HTTP version of the response, negotiated protocol, TLS version) of a GET'''
        self.connect()
        try:
            negotiated, tls = self.sock.selected_alpn_protocol(), self.sock.version()
            self.request('GET', path, headers={'Host': self.host})
            response = self.getresponse()
            response.read()
            return response.status, response.version, negotiated, tls
        finally:
            self.close()


@unittest.skipUnless(HAVE_OPENSSL, 'no openssl program')
class EndpointsOfTheAs(RealAS):
    @classmethod
    def setUpClass(cls):
        cls.https_port = free_port()
        cls.extra_config = 'https_port = %d\nhttp3 = true\n' % cls.https_port
        super().setUpClass()

    def https_location(self, name, host):
        self.assertEqual(self.server.m3.post(CERTS + '/' + name, content=bundle(cn=host).encode(), headers=PEM).status_code, 201)
        self.addCleanup(lambda: self.server.m3.delete(CERTS + '/' + name))
        return self.provision(host=host, dist={'baseURL': 'https://%s/m4d/%s/' % (host, name), 'certificateId': name})

    def test_1515fd5091eb_ab0d12b5b0ee_the_as_exposes_http_1_1_endpoints_at_m2_m4_and_m10(self):
        # TS 26.512 clause 6.2.1.2: implementations of the 5GMS AS shall expose HTTP/1.1 endpoints at reference points M2, M4 and M10, and for pull-based content ingest the 5GMSd AS shall
        # expose an HTTP/1.1-based origin endpoint at reference point M10d (the endpoint that a downstream AS pulls from is the service location of the distribution). The messages are HTTP/1.1
        # ones: the version of the response, a connection that is kept for the next request, a request body in chunks, and the same over TLS
        svc = self.provision()
        conn = http.client.HTTPConnection('127.0.0.1', self.server.http_port, timeout=10)
        sockets = []
        for round_ in (1, 2):
            conn.request('GET', svc.prefix + 'seg.m4s', headers={'Host': svc.host})
            sockets.append(conn.sock)
            response = conn.getresponse()
            self.assertEqual((response.status, response.version, response.read()), (200, 11, b'segment'))
        # the second request went over the connection of the first one
        self.assertIsNotNone(sockets[0])
        self.assertIs(sockets[1], sockets[0])
        conn.close()
        # M2: the ingest endpoint of a configuration with push-based ingest takes an object in chunks of HTTP/1.1 chunked transfer coding
        host = 'ingest.versions.example.net'
        push = self.provision(protocol=PUSH_INTERFACE_2, ingest={'mode': 'PUSH', 'baseURL': 'http://%s/live/' % host})
        conn = http.client.HTTPConnection('127.0.0.1', self.server.http_port, timeout=10)
        conn.request('PUT', '/live/chunked.m4s', body=iter([b'chunk-one,', b'chunk-two']), headers={'Host': host}, encode_chunked=True)
        response = conn.getresponse()
        self.assertEqual((response.status, response.version), (200, 11))
        response.read()
        conn.close()
        self.assertEqual(self.m4d(push, 'chunked.m4s')[0::2], (200, b'chunk-one,chunk-two'))
        # M4 over TLS: the protocol that is negotiated for HTTP/1.1 and a response of that version
        self.https_location('versions', 'tls.versions.example.net')
        self.assertEqual(Alpn11(self.https_port, 'tls.versions.example.net').exchange('/m4d/versions/seg.m4s'), (200, 11, 'http/1.1', 'TLSv1.3'))

    def quic_handshake(self, host):
        '''(output, errors) of the QUIC client of the openssl program for the first of up to 10 attempts that completes a handshake. A packet to a QUIC endpoint that the web proxy has just
        reloaded can reach the socket of a worker that is shutting down and is then lost, so a client that gets no answer in 4 seconds tries again from another port; an endpoint
        that does not exist answers none of the attempts'''
        text = errors = ''
        for _ in range(10):
            attempt = subprocess.Popen(['openssl', 's_client', '-quic', '-alpn', 'h3', '-connect', '127.0.0.1:%d' % self.https_port, '-servername', host],
                                       stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            try:
                out, err = attempt.communicate(b'', timeout=4)
            except subprocess.TimeoutExpired:
                attempt.kill()
                out, err = attempt.communicate()
            text, errors = out.decode(errors='replace'), err.decode(errors='replace')
            if 'ALPN protocol: h3' in text:
                break
        return text, errors

    @unittest.skipUnless(_quic_available(), 'needs the QUIC client of openssl 3.2 or later and a web proxy with the HTTP/3 module')
    def test_9dc961c780bf_the_as_exposes_http_3_endpoints_where_quic_has_a_tls_1_3_handshake_for_the_service_locations_with_a_certificate(self):
        # TS 26.512 clause 6.2.1.2: implementations of the 5GMS AS should expose HTTP/3 endpoints at reference point M4. In HTTP/3, the QUIC protocol or its multipath variant may be
        # used for transport, and in both cases TLS is used for the initial handshake and key exchange. With the option http3 the service location with a certificate has a QUIC
        # endpoint on the UDP port of the same number as its https port, with the application protocol h3 and the TLS 1.3 handshake; the HTTP/1.1 answers advertise it
        host = 'h3.versions.example.net'
        self.https_location('h3', host)
        text, errors = self.quic_handshake(host)
        self.assertIn('ALPN protocol: h3', text, text + errors)
        self.assertIn('TLSv1.3', text)
        presented = text[text.index('-----BEGIN CERTIFICATE-----'):text.index('-----END CERTIFICATE-----') + len('-----END CERTIFICATE-----')]
        self.assertEqual(ssl.PEM_cert_to_DER_cert(presented), der(cn=host))
        connection = TlsAtM4d(self.https_port, host)
        connection.request('GET', '/m4d/h3/seg.m4s', headers={'Host': host})
        response = connection.getresponse()
        response.read()
        self.assertEqual(response.getheader('Alt-Svc'), 'h3=":%d"; ma=86400' % self.https_port)
        connection.close()

    def test_9dc961c780bf_a_service_location_without_a_certificate_has_no_http_3_endpoint(self):
        # QUIC needs TLS: a service location of http has no QUIC endpoint, and the answer does not advertise one
        svc = self.provision()
        conn = http.client.HTTPConnection('127.0.0.1', self.server.http_port, timeout=10)
        conn.request('GET', svc.prefix + 'seg.m4s', headers={'Host': svc.host})
        response = conn.getresponse()
        response.read()
        self.assertIsNone(response.getheader('Alt-Svc'))
        conn.close()


class DefaultPorts(unittest.TestCase):
    BASE = '''[DEFAULT]
log_dir = {d}/log
run_dir = {d}/run
[5gms_as]
cache_dir = {d}/as/cache
docroot = {d}/as/docroots
certificates_cache = {d}/as/certificates
{extra}
'''

    def context(self, extra=''):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        path = os.path.join(directory.name, 'as.conf')
        with open(path, 'w') as fh:
            fh.write(self.BASE.format(d=directory.name, extra=extra))
        ctx = Context(path)
        ctx.setAppLog(logging.getLogger('test'))
        return ctx

    def test_9a39d6a4a10d_the_service_locations_are_exposed_at_the_default_ports_of_http_and_https(self):
        # TS 26.512 clause 6.0.2.2: the 5GMS AS shall expose all service locations at reference point M4 via the default listening port number(s) for the version(s) of HTTP
        # specified in clause 6.2.1.2 for use at this reference point (HTTP/1.1: 80 for http and 443 for https). Without the options for the ports the web proxy is written to
        # listen on them, with the TLS of the certificate on 443 only
        ctx = self.context()
        plain = asyncio.run(OpenRestyServerConfig(ctx, {'as.example.net'}, False, None).config(0))
        secure = asyncio.run(OpenRestyServerConfig(ctx, {'as.example.net'}, False, '/path/to/certificate.pem').config(0))
        self.assertIn('listen 80;', plain)
        self.assertIn('listen [::]:80;', plain)
        self.assertNotIn('ssl', plain.split('server_name')[0])
        self.assertIn('listen 443 ssl;', secure)
        self.assertIn('listen [::]:443 ssl;', secure)
        self.assertNotIn('listen 80', secure)
        # the ports are options and what is configured is what is used
        other = self.context('http_port = 8080\nhttps_port = 8443')
        self.assertIn('listen 8080;', asyncio.run(OpenRestyServerConfig(other, {'as.example.net'}, False, None).config(0)))
        self.assertIn('listen 8443 ssl;', asyncio.run(OpenRestyServerConfig(other, {'as.example.net'}, False, '/path/to/certificate.pem').config(0)))


class Downstream(http.server.ThreadingHTTPServer):
    '''A downstream AS at reference point M10d that only records what is pushed to it: (method, path, HTTP version, body)'''
    daemon_threads = True

    def __init__(self):
        self.received = []
        super().__init__(('127.0.0.1', 0), self.Handler)
        threading.Thread(target=self.serve_forever, daemon=True).start()

    class Handler(http.server.BaseHTTPRequestHandler):
        protocol_version = 'HTTP/1.1'

        def log_message(self, *args):
            pass

        def handle_push(self):
            if self.headers.get('Transfer-Encoding', '').lower() == 'chunked':
                body = b''
                while True:
                    size = int(self.rfile.readline().strip() or b'0', 16)
                    if size == 0:
                        self.rfile.readline()
                        break
                    body += self.rfile.read(size)
                    self.rfile.readline()
            else:
                body = self.rfile.read(int(self.headers.get('Content-Length', 0)))
            self.server.received.append((self.command, self.path, self.request_version, body))
            self.send_response(200)
            self.send_header('Content-Length', '0')
            self.end_headers()

        do_POST = do_PUT = handle_push


@unittest.skipUnless(os.path.exists(os.path.expanduser('~/.cache/ebu-5gms-build/openresty/nginx/sbin/nginx')) or shutil.which('openresty'), 'no openresty binary')
class PushToDownstream(unittest.TestCase):
    def test_36bd9afb8c24_the_as_pushes_each_object_to_the_downstream_as_with_an_http_1_1_post_at_m10d(self):
        # TS 26.512 clause 6.2.1.2 (push-based content ingest into the 5GMSd AS): the 5GMSd AS may use any supported HTTP protocol version to push content at reference point M10d.
        # The AS that pushes the content of an encoder on to a downstream AS sends each object with an HTTP/1.1 POST to the distribution baseURL, with the body of the object
        downstream = Downstream()
        self.addCleanup(downstream.server_close)
        self.addCleanup(downstream.shutdown)
        server = ApplicationServer()
        self.addCleanup(server.stop)
        host = 'ingest.push.example.net'
        body = chc_dict(1, host='127.0.0.1', prefix='/m4d/pushsource/', protocol=PUSH_INTERFACE_2, ingest={'mode': 'PUSH', 'baseURL': 'http://%s/live/' % host},
                        dist={'baseURL': 'http://127.0.0.1:%d/m4d/pushsource/' % server.http_port})
        body['distributionConfigurations'].append({'distributionId': 'to-down', 'mode': 'PUSH', 'baseURL': 'http://127.0.0.1:%d/in/' % downstream.server_address[1]})
        self.assertEqual(server.m3.post(HOSTING + '/push-source', json=body).status_code, 201)
        for name, content in (('one.m4s', b'first object'), ('sub/two.m4s', b'second object' * 1000)):
            conn = http.client.HTTPConnection('127.0.0.1', server.http_port, timeout=10)
            conn.request('PUT', '/live/' + name, body=content, headers={'Host': host})
            self.assertEqual(conn.getresponse().status, 200)
            conn.close()
        deadline = time.time() + 15
        while len(downstream.received) < 2 and time.time() < deadline:
            time.sleep(0.1)
        self.assertEqual(sorted(downstream.received), [('POST', '/in/one.m4s', 'HTTP/1.1', b'first object'), ('POST', '/in/sub/two.m4s', 'HTTP/1.1', b'second object' * 1000)])
