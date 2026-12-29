# The caching rules of a distribution configuration decide how long the web proxy serves a resource that it ingested for that distribution configuration
# (clause 7.6.4.2: the maxAge value applies relative to the time when a transport resource was ingested, and "At the time t_ingest + maxAge, the transport
# resource is considered stale and should not be served from the 5GMSd AS cache"). The distribution configurations of one Content Hosting Configuration are
# served at the same path prefix, on host names of their own, from the same cache of the web proxy: a resource that one sibling had cached under its rules is not
# served to another sibling past the maxAge of the rules of that other one. A real OpenResty and a mock origin serve the requests.
# License: 5G-MAG Public License (v1.0)
import asyncio
import time
import unittest

from rt_5gms_as.proxies.openresty import OpenRestyWebProxy
from tests.unit.nginx_rig import HAVE_NGINX, Origin, Proxy, chc_dict

HOST_A = 'siga.example.net'
HOST_B = 'sigb.example.net'
PREFIX = '/m4d/ps1/'


def caching(max_age, pattern='.*', no_cache=False, codes=None):
    directives = {'noCache': no_cache, 'maxAge': max_age}
    if codes is not None:
        directives['statusCodeFilters'] = codes
    return {'cachingConfigurations': [{'urlPatternFilter': pattern, 'cachingDirectives': directives}]}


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

    def hits(self, path='/media/seg.m4s'):
        return len([entry for entry in self.origin.log if entry[1].split('?')[0] == path])

    def test_a_resource_that_a_sibling_cached_under_other_rules_is_not_served_to_a_sibling_with_the_same_max_age(self):
        # a digest of the maxAge values alone would not tell these siblings apart: what differs is the pattern, the status codes or the noCache of the rule
        # (a noCache rule without a status code filter keeps the resource out of the cache and reads nothing from it, so a filter is what lets a noCache rule
        # meet an entry of the sibling). The first sibling caches the 404 of a resource that the origin does not have yet, for 300 s.
        cases = (('urlPatternFilter', caching(300, r'.*\.m4s', codes=[404]), caching(300, r'.*\.mpd', codes=[404])),
                 ('statusCodeFilters', caching(300, codes=[404]), caching(300, codes=[200])),
                 ('noCache', caching(300, codes=[404]), caching(300, no_cache=True, codes=[404])))
        for differs, rules_a, rules_b in cases:
            with self.subTest(differs=differs):
                proxy = Proxy({'c1': siblings(self.origin.port, rules_a, rules_b)})
                self.addCleanup(proxy.stop)
                self.origin.routes.pop('/media/seg.m4s', None)
                self.origin.log.clear()
                self.assertEqual(proxy.get(HOST_A, PREFIX + 'seg.m4s')[0], 404)
                self.publish(b'first')
                # the first sibling keeps what it ingested
                self.assertEqual(proxy.get(HOST_A, PREFIX + 'seg.m4s')[0], 404)
                self.assertEqual(self.hits(), 1)
                # the second sibling has other rules: it ingests the resource that the origin has now
                self.assertEqual(proxy.get(HOST_B, PREFIX + 'seg.m4s')[::2], (200, b'first'))

    def test_a_purge_removes_the_entries_of_the_siblings_and_of_no_other_session(self):
        # the cache keys of the two siblings differ in the digest at their start, the session after the first bar is the one of the Content Hosting Configuration
        other = chc_dict(self.origin.port, host='other.example.net', prefix='/m4d/ps2/')
        proxy = Proxy({'c1': siblings(self.origin.port, caching(300), caching(5)), 'c2': other})
        self.addCleanup(proxy.stop)
        self.publish(b'first')
        for host, path in ((HOST_A, PREFIX + 'seg.m4s'), (HOST_B, PREFIX + 'seg.m4s'), (HOST_B, PREFIX + 'seg.m4s?v=1'), ('other.example.net', '/m4d/ps2/seg.m4s')):
            self.assertEqual(proxy.get(host, path)[::2], (200, b'first'))
        self.assertEqual(self.hits(), 4)

        def entries():
            return sorted((session, path) for (_file, session, path) in asyncio.run(OpenRestyWebProxy(proxy.context)._getCacheFilesAndKeys()))
        self.assertEqual(entries(), [('c1', PREFIX + 'seg.m4s'), ('c1', PREFIX + 'seg.m4s'), ('c1', PREFIX + 'seg.m4s?v=1'), ('c2', '/m4d/ps2/seg.m4s')])
        # one path: the entry of each sibling
        self.assertEqual(asyncio.run(OpenRestyWebProxy(proxy.context).purgePath('c1', PREFIX + 'seg.m4s')), 2)
        self.assertEqual(entries(), [('c1', PREFIX + 'seg.m4s?v=1'), ('c2', '/m4d/ps2/seg.m4s')])
        # the whole session: what is left of it, and not the entry of the other session
        self.assertEqual(asyncio.run(OpenRestyWebProxy(proxy.context).purgeAll('c1')), 1)
        self.assertEqual(entries(), [('c2', '/m4d/ps2/seg.m4s')])
        # what was purged is ingested again, what was not is served from the cache
        self.origin.log.clear()
        for host, path in ((HOST_A, PREFIX + 'seg.m4s'), (HOST_B, PREFIX + 'seg.m4s'), ('other.example.net', '/m4d/ps2/seg.m4s')):
            self.assertEqual(proxy.get(host, path)[::2], (200, b'first'))
        self.assertEqual(self.hits(), 2)
