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


if __name__ == '__main__':
    unittest.main()
