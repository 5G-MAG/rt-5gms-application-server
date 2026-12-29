# Distribution configurations of one Content Hosting Configuration that the web proxy serves at the same path (on host names of their own) each keep their own
# rules: the URL signature, the geofence and the domain name alias of the distribution configuration apply "within the scope of the enclosing distribution
# configuration" (table 8.8.3.1-1 of the distribution configuration data type), and the 5GMSd AS answers a request that fails the signature of that
# distribution with 403 (clause 7.6.4.5). The web proxy runs several worker processes, and every one of them must apply the rules of the location that the
# request met, whichever location it met first. A real OpenResty with its worker processes serves the requests of every test.
# License: 5G-MAG Public License (v1.0)
import os
import shutil
import subprocess
import tempfile
import unittest

import rt_5gms_as
from tests.unit.nginx_rig import HAVE_NGINX, Origin, Proxy
from tests.unit.test_rows_url_signature import base64url, digest_of, later

RESTY = shutil.which('resty')
PROXIES = os.path.join(os.path.dirname(os.path.abspath(rt_5gms_as.__file__)), 'proxies')

HOST_A = 'siga.example.net'
HOST_B = 'sigb.example.net'
PREFIX = '/m4d/ps1/'
# one request of each kind to every distribution, and as many rounds as it takes for a worker process that met one location to meet the other
ROUNDS = 30


def signature(passphrase, suffix):
    return {'urlSignature': {'urlPattern': r'.*\.m4s', 'tokenName': 'tok' + suffix, 'passphraseName': 'pp' + suffix, 'passphrase': passphrase,
                             'tokenExpiryName': 'exp' + suffix, 'useIPAddress': False}}


def siblings(origin_port, dist_a, dist_b):
    '''A Content Hosting Configuration with two distribution configurations at the same path of two host names; the rules of each are given'''
    def distribution(name, host, rules):
        return dict({'distributionId': name, 'canonicalDomainName': host, 'baseURL': 'http://%s%s' % (host, PREFIX)}, **rules)
    return {'name': 't', 'externalServiceId': 'com.example.t',
            'ingestConfiguration': {'mode': 'PULL', 'protocol': 'urn:3gpp:5gms:content-protocol:http-pull', 'baseURL': 'http://127.0.0.1:%d/media/' % origin_port},
            'distributionConfigurations': [distribution('siga', HOST_A, dist_a), distribution('sigb', HOST_B, dist_b)]}


@unittest.skipUnless(HAVE_NGINX, 'no openresty binary')
class SiblingDistributions(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.origin = Origin()
        cls.origin.routes = {'/media/seg.m4s': cls.origin.answer(200, {'Content-Type': 'video/mp4'}, b'segment')}
        cls.proxies = []

    @classmethod
    def tearDownClass(cls):
        for proxy in cls.proxies:
            proxy.stop()
        cls.origin.stop()

    def serve(self, dist_a, dist_b, extra_config=''):
        proxy = Proxy({'siblings': siblings(self.origin.port, dist_a, dist_b)}, extra_config)
        self.proxies.append(proxy)
        return proxy

    @staticmethod
    def url(host, path='seg.m4s'):
        return 'http://%s%s%s' % (host, PREFIX, path)

    def signed(self, proxy, host, passphrase, suffix, extra_headers=None):
        '''The status of a request of the distribution at the host with a token that is computed from the passphrase, with the parameter names of the suffix'''
        expiry = later()
        token = base64url(digest_of(self.url(host), expiry, passphrase=passphrase, expiry_name='exp' + suffix, passphrase_name='pp' + suffix))
        query = 'exp%s=%s&tok%s=%s' % (suffix, expiry, suffix, token)
        return proxy.get(host, PREFIX + 'seg.m4s?' + query, headers=extra_headers)[0]

    def test_the_url_signature_of_each_sibling_is_checked_with_its_own_passphrase(self):
        proxy = self.serve(signature('secret-of-a', 'a'), signature('secret-of-b', 'b'))
        wrong = []
        for number in range(ROUNDS):
            for host, own, own_suffix, other, other_suffix in ((HOST_A, 'secret-of-a', 'a', 'secret-of-b', 'b'), (HOST_B, 'secret-of-b', 'b', 'secret-of-a', 'a')):
                # the URL that is signed with the secret of the distribution is served, the one that is signed with the secret of the sibling is 403
                if self.signed(proxy, host, own, own_suffix) != 200:
                    wrong.append((number, host, 'own secret', 'not served'))
                if self.signed(proxy, host, other, own_suffix) != 403:
                    wrong.append((number, host, 'secret of the sibling', 'served'))
        self.assertEqual(wrong, [])

    def test_a_request_without_a_signature_is_403_at_a_distribution_that_has_one_whatever_its_sibling_has(self):
        # the sibling has a geofence and no signature: the rules of the sibling must not open the distribution that needs the signed URL
        files = tempfile.mkdtemp(prefix='geo-', dir=os.environ.get('TMPDIR'))
        self.addCleanup(shutil.rmtree, files, ignore_errors=True)
        with open(os.path.join(files, 'ranges.txt'), 'w') as fh:
            fh.write('127.0.0.0/8 DE\n')
        proxy = self.serve(signature('secret-of-a', 'a'), {'geoFencing': {'locatorType': 'urn:3gpp:media-delivery:locator-type:iso3166', 'locators': ['DE']}},
                           'geo_ranges_file = %s/ranges.txt\n' % files)
        # the sibling is served to the UEs in DE
        self.assertEqual(proxy.get(HOST_B, PREFIX + 'seg.m4s')[0], 200)
        statuses = set()
        for number in range(ROUNDS):
            proxy.get(HOST_B, PREFIX + 'seg.m4s')
            statuses.add(proxy.get(HOST_A, PREFIX + 'seg.m4s')[0])
        self.assertEqual(statuses, {403})


@unittest.skipUnless(HAVE_NGINX, 'no openresty binary')
class SiblingGeofence(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.origin = Origin()
        cls.origin.routes = {'/media/seg.m4s': cls.origin.answer(200, {'Content-Type': 'video/mp4'}, b'segment')}
        cls.files = tempfile.mkdtemp(prefix='geo-', dir=os.environ.get('TMPDIR'))
        with open(os.path.join(cls.files, 'ranges.txt'), 'w') as fh:
            fh.write('127.0.0.0/8 DE\n')
        cls.proxy = Proxy({'siblings': siblings(cls.origin.port, {'geoFencing': {'locatorType': 'urn:3gpp:media-delivery:locator-type:iso3166', 'locators': ['DE']}},
                                                {'geoFencing': {'locatorType': 'urn:3gpp:media-delivery:locator-type:iso3166', 'locators': ['FR']}})},
                          'geo_ranges_file = %s/ranges.txt\n' % cls.files)

    @classmethod
    def tearDownClass(cls):
        cls.proxy.stop()
        cls.origin.stop()
        shutil.rmtree(cls.files, ignore_errors=True)

    def test_the_geofence_of_each_sibling_limits_its_own_distribution(self):
        # the UEs are in DE (the file of ranges): the first distribution has access, the second one does not
        wrong = []
        for number in range(ROUNDS):
            for host, expected in ((HOST_A, 200), (HOST_B, 403)):
                status = self.proxy.get(host, PREFIX + 'seg.m4s')[0]
                if status != expected:
                    wrong.append((number, host, status))
        self.assertEqual(wrong, [])


@unittest.skipUnless(HAVE_NGINX, 'no openresty binary')
class SiblingAliases(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.origin = Origin()
        cls.origin.routes = {'/media/seg.m4s': cls.origin.answer(200, {'Content-Type': 'video/mp4'}, b'segment')}
        cls.proxy = Proxy({'siblings': siblings(cls.origin.port, {'domainNameAlias': 'alias-a.example.org'}, {'domainNameAlias': 'alias-b.example.org'})})

    @classmethod
    def tearDownClass(cls):
        cls.proxy.stop()
        cls.origin.stop()

    def allowed_origin(self, host, origin):
        status, headers, _ = self.proxy.get(host, PREFIX + 'seg.m4s', headers={'Origin': origin})
        self.assertEqual(status, 200)
        return headers.get('access-control-allow-origin')

    def test_the_domain_name_alias_of_each_sibling_is_the_origin_that_its_own_distribution_allows(self):
        wrong = []
        for number in range(ROUNDS):
            for host, own, other in ((HOST_A, 'http://alias-a.example.org', 'http://alias-b.example.org'), (HOST_B, 'http://alias-b.example.org', 'http://alias-a.example.org')):
                if self.allowed_origin(host, own) != own:
                    wrong.append((number, host, 'own alias', 'not allowed'))
                if self.allowed_origin(host, other) is not None:
                    wrong.append((number, host, 'alias of the sibling', 'allowed'))
        self.assertEqual(wrong, [])


@unittest.skipIf(RESTY is None, 'the resty command of OpenResty is not available')
class RulesOfOneWorker(unittest.TestCase):
    SCRIPT = '''
package.path = "%s/?.lua;" .. package.path
local m4daccess = require "m4daccess"
local a = [==[{"signature": {"passphrase": "secret-of-a"}, "geo": null, "cors": ["a.example.org"]}]==]
local b = [==[{"signature": {"passphrase": "secret-of-b"}, "geo": null, "cors": ["b.example.org"]}]==]
-- the same identifier, as the siblings of one Content Hosting Configuration have the same path prefix
local first = m4daccess.cfg("session:/m4d/ps1/", a)
local second = m4daccess.cfg("session:/m4d/ps1/", b)
print(table.concat({first.signature.passphrase, second.signature.passphrase, first.cors[1], second.cors[1], tostring(first == m4daccess.cfg("session:/m4d/ps1/", a)), tostring(first.geo == nil)}, " "))
'''

    def test_a_worker_that_has_the_rules_of_one_sibling_decodes_those_of_the_next_one_with_the_same_identifier(self):
        out = subprocess.run([RESTY, '-e', self.SCRIPT % PROXIES], capture_output=True, text=True, timeout=60)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(out.stdout.split(), ['secret-of-a', 'secret-of-b', 'a.example.org', 'b.example.org', 'true', 'true'])
