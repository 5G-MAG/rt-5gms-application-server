# The caching directives of a distribution configuration with push-based ingest apply to the objects that its own location distributes (clause 7.6.4.2 and
# the cachingConfigurations of table 8.8.3.1-1 of the distribution configuration data type). The distribution configurations of one Content Hosting
# Configuration are served at the same path prefix, on host names of their own, by web proxy worker processes that serve all of them: each sibling gives
# the directives of its own caching configurations, whichever sibling a worker process served first. A real OpenResty serves the requests.
# License: 5G-MAG Public License (v1.0)
import unittest

from tests.unit.nginx_rig import HAVE_NGINX, Proxy

HOST_A = 'siga.example.net'
HOST_B = 'sigb.example.net'
INGEST = 'ingest.example.net'
PREFIX = '/m4d/ps1/'
# one request of each kind to every distribution, and as many rounds as it takes for a worker process that met one location to meet the other
ROUNDS = 30


def caching(**directives):
    return {'cachingConfigurations': [{'urlPatternFilter': '.*', 'cachingDirectives': directives}]}


def siblings_with_push_ingest(dist_a, dist_b):
    def distribution(name, host, rules):
        return dict({'distributionId': name, 'canonicalDomainName': host, 'baseURL': 'http://%s%s' % (host, PREFIX)}, **rules)
    return {'name': 't', 'externalServiceId': 'com.example.t',
            'ingestConfiguration': {'mode': 'PUSH', 'protocol': 'http://dashif.org/ingest/v1.2/interface-2', 'baseURL': 'http://%s/live1/' % INGEST},
            'distributionConfigurations': [distribution('siga', HOST_A, dist_a), distribution('sigb', HOST_B, dist_b)]}


@unittest.skipUnless(HAVE_NGINX, 'no openresty binary')
class SiblingPushDistributions(unittest.TestCase):
    def test_each_sibling_gives_the_caching_directives_of_its_own_caching_configurations_for_a_pushed_object(self):
        proxy = Proxy({'c1': siblings_with_push_ingest(caching(noCache=False, maxAge=3000), caching(noCache=True))})
        self.addCleanup(proxy.stop)
        self.assertEqual(proxy.send('PUT', INGEST, '/live1/seg.m4s', b'segment')[0], 200)
        wrong = []
        for number in range(ROUNDS):
            for host, expected in ((HOST_A, lambda value: value.startswith('max-age=') and 2900 < int(value[len('max-age='):]) <= 3000),
                                   (HOST_B, lambda value: value == 'no-cache, no-store, max-age=0')):
                status, headers, _ = proxy.get(host, PREFIX + 'seg.m4s')
                value = headers.get('cache-control', '')
                if status != 200 or not expected(value):
                    wrong.append((number, host, status, value))
        self.assertEqual(wrong, [])
