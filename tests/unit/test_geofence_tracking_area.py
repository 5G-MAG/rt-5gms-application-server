# Test of the geofencing locator type "tracking area code" (case 07627e4120a4 of the 5GMS AS audit; TS 26.510 table B.1-1)
# License: 5G-MAG Public License (v1.0)
import asyncio
import logging
import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

from rt_5gms_as.context import Context
from rt_5gms_as.openapi_5g.models.application_server_content_hosting_configuration import ApplicationServerContentHostingConfiguration as CHC
from rt_5gms_as.proxies.openresty import OpenRestyLocationConfig

TAC = 'urn:3gpp:media-delivery:locator-type:trackingAreaCode'
ISO = 'urn:3gpp:media-delivery:locator-type:iso3166'
TAI = 'tac-lb2a.tac-hb01.tac.epc.mnc001.mcc001.3gppnetwork.org'

BASE = '''[DEFAULT]
log_dir = {d}/log
run_dir = {d}/run
[5gms_as]
cache_dir = {d}/as/cache
docroot = {d}/as/docroots
certificates_cache = {d}/as/certificates
m3_listen = 127.0.0.1
m3_port = 7777
{extra}
'''


def chc(locator_type, locators):
    return CHC.model_validate({
        'name': 't', 'externalServiceId': 'com.example.t',
        'ingestConfiguration': {'mode': 'PULL', 'protocol': 'urn:3gpp:5gms:content-protocol:http-pull', 'baseURL': 'http://origin.example.net/media/'},
        'distributionConfigurations': [{'distributionId': 'd1', 'canonicalDomainName': 'as.example.net', 'baseURL': 'http://as.example.net/m4d/a/',
                                        'geoFencing': {'locatorType': locator_type, 'locators': locators}}]})


class Configuration(unittest.TestCase):
    '''implementation choice (the specification is silent): the AS learns the tracking area of a UE from a table of address ranges that the operator
    keeps, as it does for the ISO 3166 zone (option geo_ranges_file): the option geo_tracking_areas_file'''

    def context(self, extra):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        config = os.path.join(directory.name, 'as.conf')
        with open(config, 'w') as fh:
            fh.write(BASE.format(d=directory.name, extra=extra))
        ctx = Context(config)
        ctx.setAppLog(logging.getLogger('test'))
        return ctx

    def test_07627e4120a4_a_tracking_area_code_fence_is_accepted_when_the_ranges_of_the_tracking_areas_are_configured(self):
        ctx = self.context('geo_tracking_areas_file = /etc/rt-5gms/as/tracking-areas.csv')
        ctx.addContentHostingConfiguration('c1', chc(TAC, [TAI, TAI.upper()]))
        self.assertTrue(ctx.haveContentHostingConfiguration('c1'))

    def test_07627e4120a4_without_the_ranges_of_the_tracking_areas_the_fence_is_refused(self):
        # the ranges of the countries do not tell the tracking area of a UE
        ctx = self.context('geo_ranges_file = /etc/rt-5gms/as/geo-ranges.csv')
        with self.assertRaises(Context.ValueError):
            ctx.addContentHostingConfiguration('c1', chc(TAC, [TAI]))
        self.assertFalse(ctx.haveContentHostingConfiguration('c1'))

    def test_07627e4120a4_a_locator_that_is_no_tracking_area_identity_fqdn_is_refused(self):
        # TS 23.003 clause 19.4.2.3: tac-lb<TAC-low-byte>.tac-hb<TAC-high-byte>.tac.epc.mnc<MNC>.mcc<MCC>.3gppnetwork.org; the TAC values 0000 and FFFE are reserved
        ctx = self.context('geo_tracking_areas_file = /etc/rt-5gms/as/tracking-areas.csv')
        for locator in ('US', 'tac-lb2a.tac-hb01.tac.epc.mnc01.mcc001.3gppnetwork.org', 'tac-lb2g.tac-hb01.tac.epc.mnc001.mcc001.3gppnetwork.org',
                        'tac-lb2a.tac-hb01.tac.epc.mnc001.mcc001.example.org', 'tac-lb00.tac-hb00.tac.epc.mnc001.mcc001.3gppnetwork.org',
                        'tac-lbfe.tac-hbff.tac.epc.mnc001.mcc001.3gppnetwork.org'):
            with self.subTest(locator=locator):
                with self.assertRaises(Context.ValueError):
                    ctx.addContentHostingConfiguration('c1', chc(TAC, [TAI, locator]))
                self.assertFalse(ctx.haveContentHostingConfiguration('c1'))

    def test_07627e4120a4_the_iso_3166_fence_does_not_need_the_tracking_areas(self):
        ctx = self.context('geo_ranges_file = /etc/rt-5gms/as/geo-ranges.csv')
        ctx.addContentHostingConfiguration('c1', chc(ISO, ['NL']))
        self.assertTrue(ctx.haveContentHostingConfiguration('c1'))


class FakeContext:
    def __init__(self, options):
        self.options = options

    def appLog(self):
        return logging.getLogger('test')

    def getConfigVar(self, section, name, default=None):
        return self.options.get(name, default)


class WebProxyConfiguration(unittest.TestCase):
    OPTIONS = {'geo_ranges_file': '/etc/rt-5gms/as/geo-ranges.csv', 'geo_tracking_areas_file': '/etc/rt-5gms/as/tracking-areas.csv'}

    def text(self, locator_type, locators):
        locn = OpenRestyLocationConfig(FakeContext(self.OPTIONS), '/m4d/ps-1/', 'http://origin.example/media/', 'ps-1')
        locn.setGeoFencing(SimpleNamespace(locator_type=locator_type, locators=locators))
        return asyncio.run(locn.config(0))

    def test_07627e4120a4_a_tracking_area_code_fence_is_checked_against_the_ranges_of_the_tracking_areas(self):
        text = self.text(TAC, [TAI])
        self.assertIn('m4daccess.check_geo(cfg.geo, "/etc/rt-5gms/as/tracking-areas.csv")', text)
        self.assertIn(TAC, text)

    def test_07627e4120a4_an_iso_3166_fence_is_checked_against_the_ranges_of_the_countries(self):
        self.assertIn('m4daccess.check_geo(cfg.geo, "/etc/rt-5gms/as/geo-ranges.csv")', self.text(ISO, ['NL']))


if __name__ == '__main__':
    unittest.main()
