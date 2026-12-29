# The caching rules of a distribution configuration decide how long the web proxy serves a resource that it ingested for that distribution configuration
# (clause 7.6.4.2: the maxAge value applies relative to the time when a transport resource was ingested, and "At the time t_ingest + maxAge, the transport
# resource is considered stale and should not be served from the 5GMSd AS cache"). The distribution configurations of one Content Hosting Configuration are
# served at the same path prefix, on host names of their own, from the same cache of the web proxy: a resource that one sibling had cached under its rules is not
# served to another sibling past the maxAge of the rules of that other one. A real OpenResty and a mock origin serve the requests.
# License: 5G-MAG Public License (v1.0)
import time
import unittest

from tests.unit.nginx_rig import HAVE_NGINX, Origin, Proxy

HOST_A = 'siga.example.net'
HOST_B = 'sigb.example.net'
PREFIX = '/m4d/ps1/'


def caching(max_age):
    return {'cachingConfigurations': [{'urlPatternFilter': '.*', 'cachingDirectives': {'noCache': False, 'maxAge': max_age}}]}


def siblings(origin_port, dist_a, dist_b):
    def distribution(name, host, rules):
        return dict({'distributionId': name, 'canonicalDomainName': host, 'baseURL': 'http://%s%s' % (host, PREFIX)}, **rules)
    return {'name': 't', 'externalServiceId': 'com.example.t',
            'ingestConfiguration': {'mode': 'PULL', 'protocol': 'urn:3gpp:5gms:content-protocol:http-pull', 'baseURL': 'http://127.0.0.1:%d/media/' % origin_port},
            'distributionConfigurations': [distribution('siga', HOST_A, dist_a), distribution('sigb', HOST_B, dist_b)]}


@unittest.skipUnless(HAVE_NGINX, 'no openresty binary')
class SiblingCaching(unittest.TestCase):
    def setUp(self):
        self.origin = Origin()
        self.addCleanup(self.origin.stop)

    def publish(self, body):
        self.origin.routes['/media/seg.m4s'] = self.origin.answer(200, {'Content-Type': 'video/mp4'}, body)

    def test_a_resource_that_a_sibling_cached_for_a_long_time_is_not_served_to_a_sibling_past_its_own_max_age(self):
        proxy = Proxy({'c1': siblings(self.origin.port, caching(300), caching(1))})
        self.addCleanup(proxy.stop)
        self.publish(b'first')
        # the first sibling ingests the resource and keeps it for 300 s
        self.assertEqual(proxy.get(HOST_A, PREFIX + 'seg.m4s')[2], b'first')
        self.publish(b'second')
        # the first sibling serves what it ingested
        self.assertEqual(proxy.get(HOST_A, PREFIX + 'seg.m4s')[2], b'first')
        time.sleep(2.2)
        # the second sibling keeps a resource for 1 s: it has to ingest the resource that the origin has now
        self.assertEqual(proxy.get(HOST_B, PREFIX + 'seg.m4s')[2], b'second')
