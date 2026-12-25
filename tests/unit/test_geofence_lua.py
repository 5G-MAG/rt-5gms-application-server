'''Test of the geofencing check of an M4d service location (TS 26.512 V19.3.0 clause 7.6.4.6, TS 26.510 table B.1-1)'''

import os
import shutil
import subprocess
import tempfile
import unittest

import rt_5gms_as

RESTY = shutil.which('resty') or ('/usr/local/openresty/bin/resty' if os.path.exists('/usr/local/openresty/bin/resty') else None)
PROXIES = os.path.join(os.path.dirname(os.path.abspath(rt_5gms_as.__file__)), 'proxies')

SCRIPT = '''
package.path = "%s/?.lua;" .. package.path
local m = require "m4daccess"
local geo = {locators = {%s}%s}
print(tostring(m.check_geo(geo, "%s", "%s")))
'''

TAC = 'urn:3gpp:media-delivery:locator-type:trackingAreaCode'


@unittest.skipIf(RESTY is None, 'the resty command of OpenResty is not available')
class Geofencing(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.ranges = os.path.join(self.dir, 'ranges.csv')
        with open(self.ranges, 'w') as f:
            f.write('192.0.2.0/24,US\n198.51.100.0/24,NL\n')

    def allowed(self, locators, address, ranges=None, locator_type=None):
        script = SCRIPT % (PROXIES, ','.join('"%s"' % x for x in locators), ', locatorType = "%s"' % locator_type if locator_type else '',
                           ranges or self.ranges, address)
        out = subprocess.run([RESTY, '-e', script], capture_output=True, text=True, timeout=60, cwd=self.dir)
        self.assertEqual(out.returncode, 0, out.stderr)
        return out.stdout.strip() == 'true'

    def test_a_country_code_locator_gives_access_to_a_ue_of_that_country(self):
        self.assertTrue(self.allowed(['US'], '192.0.2.7'))
        self.assertTrue(self.allowed(['nl', 'US'], '192.0.2.7'))
        self.assertFalse(self.allowed(['NL'], '192.0.2.7'))

    def test_a_subdivision_locator_does_not_widen_access_to_the_whole_country(self):
        self.assertFalse(self.allowed(['US-CA'], '192.0.2.7'))
        self.assertTrue(self.allowed(['US-CA', 'US'], '192.0.2.7'))

    def test_a_subdivision_locator_gives_access_to_a_ue_in_that_subdivision(self):
        # TS 26.510 V19.2.0 table B.1-1: an ISO 3166-2 code is a valid locator; the ranges file can name the subdivision of a range
        ranges = os.path.join(self.dir, 'subdivisions.csv')
        with open(ranges, 'w') as f:
            f.write('192.0.2.0/24,US\n192.0.2.0/25,US-CA\n198.51.100.0/24,gb-eng\n')
        self.assertTrue(self.allowed(['US-CA'], '192.0.2.7', ranges))
        self.assertTrue(self.allowed(['us-ca'], '192.0.2.7', ranges))
        # the country contains the subdivision
        self.assertTrue(self.allowed(['US'], '192.0.2.7', ranges))
        self.assertFalse(self.allowed(['US-NY'], '192.0.2.7', ranges))
        self.assertFalse(self.allowed(['NL'], '192.0.2.7', ranges))
        # outside the subdivision the zone is the country
        self.assertFalse(self.allowed(['US-CA'], '192.0.2.200', ranges))
        self.assertTrue(self.allowed(['GB'], '198.51.100.9', ranges))
        self.assertTrue(self.allowed(['GB-ENG'], '198.51.100.9', ranges))

    def test_an_address_of_an_unknown_zone_is_refused(self):
        self.assertFalse(self.allowed(['US'], '203.0.113.9'))

    def test_07627e4120a4_a_tracking_area_code_locator_gives_access_to_a_ue_in_that_tracking_area(self):
        # TS 26.510 V19.2.0 table B.1-1: the FQDN representation of a Tracking Area Code; the file of ranges says the tracking area of each range
        tai_a = 'tac-lb2a.tac-hb01.tac.epc.mnc001.mcc001.3gppnetwork.org'
        tai_b = 'tac-lb2b.tac-hb01.tac.epc.mnc001.mcc001.3gppnetwork.org'
        ranges = os.path.join(self.dir, 'tracking-areas.csv')
        with open(ranges, 'w') as f:
            f.write('192.0.2.0/24,%s\n192.0.2.128/25,%s\n2001:db8::/32,%s\n' % (tai_a, tai_b, tai_a.upper()))
        self.assertTrue(self.allowed([tai_a], '192.0.2.7', ranges, TAC))
        self.assertTrue(self.allowed([tai_b, tai_a], '192.0.2.7', ranges, TAC))
        self.assertFalse(self.allowed([tai_b], '192.0.2.7', ranges, TAC))
        # the longest prefix gives the tracking area, the names of the DNS are not case sensitive
        self.assertTrue(self.allowed([tai_b], '192.0.2.200', ranges, TAC))
        self.assertFalse(self.allowed([tai_a], '192.0.2.200', ranges, TAC))
        self.assertTrue(self.allowed([tai_a.upper()], '2001:db8::5', ranges, TAC))
        self.assertTrue(self.allowed([tai_a], '2001:db8::5', ranges, TAC))
        # an address that no range holds, and a country code in place of a tracking area
        self.assertFalse(self.allowed([tai_a], '203.0.113.9', ranges, TAC))
        self.assertFalse(self.allowed(['US'], '192.0.2.7', ranges, TAC))

    def test_07627e4120a4_the_ranges_of_the_countries_do_not_serve_a_tracking_area_code_fence(self):
        # a file of countries holds no tracking area: the zone of the address is not a tracking area identity
        self.assertFalse(self.allowed(['tac-lb2a.tac-hb01.tac.epc.mnc001.mcc001.3gppnetwork.org'], '192.0.2.7', None, TAC))


if __name__ == '__main__':
    unittest.main()
