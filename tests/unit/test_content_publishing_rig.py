# Tests, with a private nginx, of the contribution of content to the 5GMSu AS by the DASH-IF push protocol and of its egest by pull (TS 26.512 V19.3.0
# clauses 10.4.2 and 8.5). They run only where an OpenResty binary is available (see nginx_rig.py).
# License: 5G-MAG Public License (v1.0)
import unittest

from tests.unit.nginx_rig import HAVE_NGINX, Proxy
from tests.unit.test_content_publishing import cpc_dict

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


if __name__ == '__main__':
    unittest.main()
