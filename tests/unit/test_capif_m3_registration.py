'''Tests of the registration of the 5GMS AS at the CAPIF core function (CAPIF-5) and of the publication of the Mas_Configuration API (CAPIF-4).
Case 72da2359668d of ProjectTrackers issue 515 (TS 26.501 clause 4.11.2.2: the 5GMS AS supports the CAPIF API provider domain functions and exposes
the Mas_Configuration service at CAPIF-2/2e). The AS is tested against a test double of the CAPIF core function (tests/unit/capif_support.py) only.'''
import asyncio
import httpx
import json
import os
import unittest

from rt_5gms_as import capif
from tests.unit.capif_support import CcfDouble, Directory, Key, HAVE_OPENSSL, capif_options
from tests.unit.test_oauth import FakeContext


def run(coroutine):
    return asyncio.run(coroutine)


class Fixture(object):
    def __init__(self, directory, **options):
        self.key = Key(directory, 'core') if HAVE_OPENSSL else None
        self.options = capif_options(directory, self.key.public_path, **options)
        self.context = FakeContext({'5gms_as.capif': self.options})
        self.config = capif.CapifConfig.from_context(self.context)
        self.provider = capif.M3Provider(self.config)
        self.ccf = CcfDouble()
        self.sleeps = []

    def registration(self, interface=('ipv4Addr', '192.0.2.7', 7777)):
        async def sleep(seconds):
            self.sleeps.append(seconds)
        return capif.M3Registration(self.config, self.provider, interface, transport=self.ccf.transport(), sleep=sleep)


@unittest.skipUnless(HAVE_OPENSSL, 'needs the openssl program to make keys')
class RegistrationTest(unittest.TestCase):
    def setUp(self):
        self.directory = Directory()
        self.fixture = Fixture(self.directory.__enter__())

    def tearDown(self):
        self.directory.__exit__()

    async def started(self, registration):
        await registration.start()
        await registration.wait()

    def test_72da2359668d_the_as_registers_its_three_provider_functions_and_learns_its_aef_id(self):
        f = self.fixture
        registration = f.registration()
        self.assertIsNone(f.provider.aef_id)
        run(self.started(registration))
        method, path, _, headers, body = f.ccf.requests[0]
        self.assertEqual((method, path), ('POST', '/capif/api-provider-management/v1/registrations'))
        details = json.loads(body)
        self.assertEqual(details['regSec'], 'reg-sec')
        self.assertEqual(sorted(x['apiProvFuncRole'] for x in details['apiProvFuncs']), ['AEF', 'AMF', 'APF'])
        self.assertTrue(all('BEGIN PUBLIC KEY' in x['regInfo']['apiProvPubKey'] for x in details['apiProvFuncs']))
        self.assertEqual(f.provider.aef_id, 'aef-1')
        self.assertTrue(registration.registered())

    def test_72da2359668d_the_as_publishes_the_mas_configuration_api_with_the_interface_of_m3(self):
        f = self.fixture
        run(self.started(f.registration()))
        method, path, _, _, body = f.ccf.requests[1]
        self.assertEqual((method, path), ('POST', '/capif/published-apis/v1/apf-1/service-apis'))
        api = json.loads(body)
        self.assertEqual(api['apiName'], '3gpp-mas-configuration')
        profile = api['aefProfiles'][0]
        self.assertEqual(profile['aefId'], 'aef-1')
        self.assertEqual(profile['versions'], [{'apiVersion': 'v1'}])
        self.assertEqual(profile['securityMethods'], ['OAUTH'])
        self.assertEqual(profile['grantTypes'], ['CLIENT_CREDENTIALS'])
        self.assertEqual(profile['interfaceDescriptions'][0]['ipv4Addr'], '192.0.2.7')
        self.assertEqual(profile['interfaceDescriptions'][0]['port'], 7777)
        self.assertEqual(len(f.ccf.published), 1)
        self.assertEqual(f.provider.api_id, 'api-2')

    def test_72da2359668d_the_interface_may_be_a_name_or_an_ipv6_address(self):
        for kind, host in (('fqdn', 'as.example.net'), ('ipv6Addr', '2001:db8::7')):
            f = Fixture(self.directory.path)
            run(self.started(f.registration((kind, host, 8080))))
            self.assertEqual(json.loads(f.ccf.requests[1][4])['aefProfiles'][0]['interfaceDescriptions'][0][kind], host)

    def test_72da2359668d_a_registration_that_the_core_function_refuses_is_not_repeated(self):
        f = self.fixture
        f.ccf.fail[('POST', '/capif/api-provider-management')] = 403
        registration = f.registration()
        run(self.started(registration))
        self.assertEqual(len(f.ccf.requests), 1)
        self.assertIsNone(f.provider.aef_id)
        self.assertEqual(f.sleeps, [])

    def test_72da2359668d_no_answer_or_a_server_error_is_tried_again_after_30_seconds(self):
        f = self.fixture
        f.ccf.fail[('POST', '/capif/api-provider-management')] = httpx.ConnectError('down')
        run(self.started(f.registration()))
        self.assertEqual(f.sleeps, [30])
        self.assertEqual(f.provider.aef_id, 'aef-1')
        f = Fixture(self.directory.path)
        f.ccf.fail[('POST', '/capif/api-provider-management')] = 503
        run(self.started(f.registration()))
        self.assertEqual(f.sleeps, [30])
        self.assertEqual(f.provider.aef_id, 'aef-1')

    def test_a_core_function_url_that_httpx_cannot_parse_is_a_failed_try_and_the_registration_is_tried_again(self):
        # httpx.InvalidURL is not an httpx.HTTPError: it ended the task of the registration, which then was never tried again
        class Stop(Exception):
            pass
        f = self.fixture
        f.config.core_url = 'http://[::1/capif'
        sleeps = []

        async def sleep(seconds):
            sleeps.append(seconds)
            raise Stop()
        registration = capif.M3Registration(f.config, f.provider, ('ipv4Addr', '192.0.2.7', 7777), transport=f.ccf.transport(), sleep=sleep)
        with self.assertRaises(Stop):
            run(self.started(registration))
        self.assertEqual(sleeps, [30])
        self.assertEqual(f.ccf.requests, [])
        self.assertFalse(registration.registered())

    BAD_LOCATIONS = ('http://[::1/capif/registrations/r1', '//[zz]/capif/registrations/r1', 'https://ccf.example:abc/capif/registrations/r1')

    @staticmethod
    def with_location(ccf, location):
        '''The double answers a 201 with the Location header that is given, as the core function that made the resource would send it'''
        real = ccf.provider

        def provider(request, parts, doc):
            response = real(request, parts, doc)
            if response is not None and response.status_code == 201:
                response.headers['location'] = location
            return response
        ccf.provider = provider

    def test_a_location_of_the_registration_that_is_not_a_url_is_a_failed_registration_that_is_logged_and_not_repeated(self):
        # httpx.InvalidURL of the Location ended the task of the registration, which gave no line in the log; the core function had made the registration (201),
        # so it is not made again: that would leave one registration more at the core function with every try
        for location in self.BAD_LOCATIONS:
            with self.subTest(location=location):
                f = Fixture(self.directory.path)
                self.with_location(f.ccf, location)
                registration = f.registration()
                with self.assertLogs('rt-5gms-as', level='ERROR') as logged:
                    run(self.started(registration))
                self.assertEqual(len(logged.records), 1)
                self.assertIn('Location', logged.records[0].getMessage())
                self.assertEqual([m for m, *_ in f.ccf.requests], ['POST'])
                self.assertEqual(f.sleeps, [])
                self.assertFalse(registration.registered())
                self.assertIsNone(f.provider.aef_id)
                # ending the AS has nothing to deregister, and does not fail
                run(registration.stop())

    def test_a_location_of_the_publication_that_is_not_a_url_is_a_failed_publication_that_is_logged_and_not_repeated(self):
        for location in self.BAD_LOCATIONS:
            with self.subTest(location=location):
                f = Fixture(self.directory.path)
                real = f.ccf.provider

                def provider(request, parts, doc, real=real, location=location):
                    response = real(request, parts, doc)
                    if response is not None and response.status_code == 201 and parts[0] == 'published-apis':
                        response.headers['location'] = location
                    return response
                f.ccf.provider = provider
                registration = f.registration()
                with self.assertLogs('rt-5gms-as', level='ERROR') as logged:
                    run(self.started(registration))
                self.assertEqual(len(logged.records), 1)
                self.assertIn('Location', logged.records[0].getMessage())
                self.assertEqual([(m, p) for m, p, *_ in f.ccf.requests],
                                 [('POST', '/capif/api-provider-management/v1/registrations'), ('POST', '/capif/published-apis/v1/apf-1/service-apis')])
                self.assertEqual(f.sleeps, [])
                self.assertTrue(registration.registered())
                self.assertFalse(registration.published())
                # the registration is still removed when the AS ends
                run(registration.stop())
                self.assertEqual(f.ccf.requests[-1][:2], ('DELETE', '/capif/api-provider-management/v1/registrations/reg-1'))

    def test_72da2359668d_a_publication_that_failed_is_tried_again_without_registering_again(self):
        f = self.fixture
        f.ccf.fail[('POST', '/capif/published-apis')] = 500
        run(self.started(f.registration()))
        posts = [(m, p) for m, p, *_ in f.ccf.requests if m == 'POST']
        self.assertEqual([p for _, p in posts].count('/capif/api-provider-management/v1/registrations'), 1)
        self.assertEqual([p for _, p in posts].count('/capif/published-apis/v1/apf-1/service-apis'), 2)
        self.assertEqual(f.sleeps, [30])

    def test_72da2359668d_when_the_as_ends_the_publication_is_withdrawn_and_the_registration_is_removed(self):
        f = self.fixture
        registration = f.registration()

        async def scenario():
            await registration.start()
            await registration.wait()
            await registration.stop()
        run(scenario())
        deletes = [p for m, p, *_ in f.ccf.requests if m == 'DELETE']
        self.assertEqual(deletes, ['/capif/published-apis/v1/apf-1/service-apis/api-2', '/capif/api-provider-management/v1/registrations/reg-1'])
        self.assertEqual((f.ccf.registrations, f.ccf.published), ({}, {}))
        self.assertIsNone(f.provider.aef_id)

    def test_72da2359668d_ending_without_a_registration_sends_nothing(self):
        f = self.fixture
        run(f.registration().stop())
        self.assertEqual(f.ccf.requests, [])

    def test_72da2359668d_the_configuration_of_the_registration(self):
        directory = self.directory.path
        base = self.fixture.options
        for missing in ('core_url', 'registration_security', 'registration_public_key'):
            options = {k: v for k, v in base.items() if k != missing}
            with self.assertRaises(capif.CapifConfigError, msg=missing):
                capif.CapifConfig.from_context(FakeContext({'5gms_as.capif': options}))
        for options in (dict(base, core_url='ftp://ccf'), dict(base, registration_public_key=os.path.join(directory, 'none')), dict(base, interface_port='x')):
            with self.assertRaises(capif.CapifConfigError, msg=options):
                capif.CapifConfig.from_context(FakeContext({'5gms_as.capif': options}))
        config = self.fixture.config
        self.assertEqual(config.core_url, CcfDouble.ROOT)
        self.assertIsNone(config.registration_certificate)

    def test_72da2359668d_the_interface_is_the_configured_one_or_the_m3_listener(self):
        context = FakeContext({'5gms_as.capif': dict(self.fixture.options, interface_host='as.example.net', interface_port='8443')})
        config = capif.CapifConfig.from_context(context)
        self.assertEqual(config.interface(None, None), ('fqdn', 'as.example.net', 8443))
        config = self.fixture.config
        self.assertEqual(config.interface('192.0.2.9', 7777), ('ipv4Addr', '192.0.2.9', 7777))
        self.assertEqual(config.interface('2001:db8::9', 7777), ('ipv6Addr', '2001:db8::9', 7777))
        self.assertEqual(config.interface('localhost', 7777), ('fqdn', 'localhost', 7777))
        for wildcard in ('0.0.0.0', '::', '', None):
            with self.assertRaises(capif.CapifConfigError, msg=wildcard):
                config.interface(wildcard, 7777)


if __name__ == '__main__':
    unittest.main()
