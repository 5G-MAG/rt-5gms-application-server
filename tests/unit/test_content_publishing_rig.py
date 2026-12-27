# Tests, with a private nginx, of the contribution of content to the 5GMSu AS by the DASH-IF push protocol and of its egest by pull (TS 26.512 V19.3.0
# clauses 10.4.2 and 8.5). They run only where an OpenResty binary is available (see nginx_rig.py).
# License: 5G-MAG Public License (v1.0)
import http.server
import socketserver
import threading
import time
import unittest

from tests.unit.nginx_rig import HAVE_NGINX, Proxy
from tests.unit.test_content_publishing import cpc_dict

IF1 = 'http://dashif.org/ingest/v1.2/interface-1'
M4U = 'up.example.net'
M2U = 'as.example.net'


@unittest.skipUnless(HAVE_NGINX, 'no openresty binary')
class ContributionAndEgestByPull(unittest.TestCase):
    def start(self, **changes):
        self.proxy = Proxy({}, cpcs={'p1': cpc_dict(**changes)})
        self.addCleanup(self.proxy.stop)
        return self.proxy

    def test_a_contributed_object_is_published_at_the_egest_base_url_f3c6e608aea3(self):
        # clause 8.5: the prefix ContributionConfiguration.baseURL of its URL at M4u is replaced with that of EgestConfiguration.baseURL
        proxy = self.start()
        self.assertEqual(proxy.get(M2U, '/m2u/ps1/asset/seg1.m4s')[0], 404)
        for method in ('PUT', 'POST'):
            self.assertEqual(proxy.send(method, M4U, '/m4u/ps1/asset/seg1.m4s', b'one')[0], 200)
            status, headers, body = proxy.get(M2U, '/m2u/ps1/asset/seg1.m4s')
            self.assertEqual((status, body), (200, b'one'))

    def test_the_egest_base_url_is_an_http_1_1_origin_endpoint_d9e2ad000d8f_397f1ec22bf7(self):
        # clause 6.2.1.2: "The 5GMSu AS shall expose an HTTP/1.1-based origin endpoint" at reference points M2u and M10u for pull-based content egest
        proxy = self.start()
        self.assertEqual(proxy.send('PUT', M4U, '/m4u/ps1/asset/seg1.m4s', b'one')[0], 200)
        conn = proxy.connection()
        conn.request('GET', '/m2u/ps1/asset/seg1.m4s', headers={'Host': M2U})
        response = conn.getresponse()
        self.assertEqual((response.version, response.status, response.read()), (11, 200, b'one'))
        conn.close()

    def egest(self, *caching):
        return dict(cpc_dict()['egestConfiguration'], cachingConfigurations=list(caching))

    def test_the_caching_directives_are_signalled_at_the_egest_base_url_4ed661647e1b_e383c0d69420(self):
        # table 8.9.3.1-1: noCache marks the media resources as not to be cached, maxAge is the time-to-live signalled, counted from the contribution
        proxy = self.start(egestConfiguration=self.egest({'urlPatternFilter': r'\.mpd$', 'cachingDirectives': {'noCache': True}},
                                                         {'urlPatternFilter': r'\.m4s$', 'cachingDirectives': {'maxAge': 60}}))
        for name in ('live.mpd', 'seg1.m4s', 'other.bin'):
            self.assertEqual(proxy.send('PUT', M4U, '/m4u/ps1/' + name, b'x')[0], 200)
        self.assertEqual(proxy.get(M2U, '/m2u/ps1/live.mpd')[1].get('cache-control'), 'no-cache, no-store, max-age=0')
        self.assertIn(proxy.get(M2U, '/m2u/ps1/seg1.m4s')[1].get('cache-control'), ['max-age=%d' % age for age in range(55, 61)])
        self.assertNotIn('max-age', proxy.get(M2U, '/m2u/ps1/other.bin')[1].get('cache-control', ''))

    def test_a_shorter_lifetime_that_the_streamer_gave_the_object_takes_precedence_04a1a5e458f6(self):
        proxy = self.start(egestConfiguration=self.egest({'urlPatternFilter': r'\.m4s$', 'cachingDirectives': {'maxAge': 60}}))
        self.assertEqual(proxy.send('PUT', M4U, '/m4u/ps1/short.m4s', b'x', headers={'Cache-Control': 'max-age=5'})[0], 200)
        self.assertEqual(proxy.send('PUT', M4U, '/m4u/ps1/long.m4s', b'x', headers={'Cache-Control': 'max-age=600'})[0], 200)
        self.assertIn(proxy.get(M2U, '/m2u/ps1/short.m4s')[1].get('cache-control'), ['max-age=%d' % age for age in range(0, 6)])
        self.assertIn(proxy.get(M2U, '/m2u/ps1/long.m4s')[1].get('cache-control'), ['max-age=%d' % age for age in range(55, 61)])


class Receiver(object):
    '''The egest endpoint of an Application Provider (or of an upstream AS): keeps the requests that it received as (method, path, body, headers)'''
    def __init__(self):
        self.log = []
        receiver = self

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = 'HTTP/1.1'

            def log_message(self, *args):
                pass

            def handle_upload(self):
                length = int(self.headers.get('Content-Length', '0'))
                receiver.log.append((self.command, self.path, self.rfile.read(length), dict(self.headers)))
                self.send_response(200)
                self.send_header('Content-Length', '0')
                self.end_headers()

            do_PUT = do_POST = handle_upload

        class Server(socketserver.ThreadingMixIn, http.server.HTTPServer):
            daemon_threads = True

        self.server = Server(('127.0.0.1', 0), Handler)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def wait(self, count):
        deadline = time.time() + 10
        while time.time() < deadline and len(self.log) < count:
            time.sleep(0.1)
        return sorted(self.log, key=lambda entry: entry[1])

    def stop(self):
        self.server.shutdown()
        self.server.server_close()


@unittest.skipUnless(HAVE_NGINX, 'no openresty binary')
class ContributionAndEgestByPush(unittest.TestCase):
    def start(self, entry_points=None):
        self.receiver = Receiver()
        self.addCleanup(self.receiver.stop)
        egest = {'mode': 'PUSH', 'protocol': IF1, 'baseURL': 'http://127.0.0.1:%d/ap/up1/' % self.receiver.port}
        changes = {'egestConfiguration': egest}
        if entry_points is not None:
            changes['contributionConfigurations'] = [dict(cpc_dict()['contributionConfigurations'][0], entryPoint={'relativePath': entry_points[0], 'contentType': 'application/dash+xml'})]
            egest['entryPoint'] = {'relativePath': entry_points[1], 'contentType': 'application/dash+xml'}
        self.proxy = Proxy({}, cpcs={'p1': cpc_dict(**changes)})
        self.addCleanup(self.proxy.stop)
        return self.proxy

    def test_a_contributed_object_is_published_with_put_at_the_egest_base_url_f3c6e608aea3_8658e710eb90(self):
        # clauses 8.6 and 5.1: the prefix of the URL at M4u is replaced by the egest baseURL; push-based and initiated by the AS using the HTTP PUT method
        proxy = self.start()
        self.assertEqual(proxy.send('PUT', M4U, '/m4u/ps1/asset/seg1.m4s', b'one')[0], 200)
        self.assertEqual(proxy.send('POST', M4U, '/m4u/ps1/asset/seg2.m4s', b'two', chunks=[b't', b'wo'])[0], 200)
        got = self.receiver.wait(2)
        self.assertEqual([(entry[0], entry[1], entry[2]) for entry in got], [('PUT', '/ap/up1/asset/seg1.m4s', b'one'), ('PUT', '/ap/up1/asset/seg2.m4s', b'two')])

    def test_the_entry_point_is_published_at_the_egest_entry_point_3046329d3772(self):
        proxy = self.start(('in/manifest.mpd', 'live/main.mpd'))
        self.assertEqual(proxy.send('PUT', M4U, '/m4u/ps1/in/manifest.mpd', b'<MPD/>')[0], 200)
        self.assertEqual(proxy.send('PUT', M4U, '/m4u/ps1/in/seg1.m4s', b'one')[0], 200)
        got = self.receiver.wait(2)
        self.assertEqual([(entry[0], entry[1], entry[2]) for entry in got], [('PUT', '/ap/up1/in/seg1.m4s', b'one'), ('PUT', '/ap/up1/live/main.mpd', b'<MPD/>')])


@unittest.skipUnless(HAVE_NGINX, 'no openresty binary')
class ChainedAtM10u(unittest.TestCase):
    '''Two AS instances (each with a private nginx) with Content Publishing Configurations that are chained (TS 26.510 V19.2.0 clause 5.2.9.2)'''
    def downstream(self, **changes):
        proxy = Proxy({}, cpcs={'down': cpc_dict(**changes)})
        self.addCleanup(proxy.stop)
        return proxy

    def test_an_upstream_as_pulls_the_objects_that_the_downstream_as_published_efb421e8d041_7929ebd94836(self):
        down = self.downstream(egestConfiguration={'mode': 'PULL', 'protocol': 'urn:3gpp:5gms:content-protocol:http-pull', 'baseURL': 'http://127.0.0.1/m2u/down1/'})
        contribution = {'contributionId': 'c1', 'mode': 'PULL', 'baseURL': 'http://127.0.0.1:%d/m2u/down1/' % down.port}
        up = Proxy({}, cpcs={'up': cpc_dict(contributionConfigurations=[contribution])})
        self.addCleanup(up.stop)
        # another object for the 404: the upstream AS caches the answer of the downstream AS (the default caching rule keeps any status for a minute)
        self.assertEqual(up.get(M2U, '/m2u/ps1/asset/seg0.m4s')[0], 404)
        self.assertEqual(down.send('PUT', M4U, '/m4u/ps1/asset/seg1.m4s', b'one')[0], 200)
        status, headers, body = up.get(M2U, '/m2u/ps1/asset/seg1.m4s')
        self.assertEqual((status, body), (200, b'one'))

    def test_a_downstream_as_pushes_to_the_contribution_of_the_upstream_as_de8af5734ca4_2a19ee94f425(self):
        contribution = dict(cpc_dict()['contributionConfigurations'][0], canonicalDomainName='127.0.0.1', baseURL='http://127.0.0.1/m4u/up1/')
        up = Proxy({}, cpcs={'up': cpc_dict(contributionConfigurations=[contribution])})
        self.addCleanup(up.stop)
        down = Proxy({}, cpcs={'down': cpc_dict(egestConfiguration={'mode': 'PUSH', 'protocol': IF1, 'baseURL': 'http://127.0.0.1:%d/m4u/up1/' % up.port})})
        self.addCleanup(down.stop)
        self.assertEqual(down.send('PUT', M4U, '/m4u/ps1/asset/seg1.m4s', b'one')[0], 200)
        deadline = time.time() + 10
        got = (404, {}, b'')
        while time.time() < deadline and got[0] != 200:
            got = up.get(M2U, '/m2u/ps1/asset/seg1.m4s')
            time.sleep(0.1)
        self.assertEqual((got[0], got[2]), (200, b'one'))


if __name__ == '__main__':
    unittest.main()
