# Tests of the Media AS for the delivery of 5GMS content via MBS (TS 26.501 clauses 5.12.3 and 5.12.4, TS 26.512 clauses 4.7.2.1 and 4.14):
# the Media AF directs the Media AS at M3 with the state of the MBS User Service of each distribution configuration and the location of the Media Server
# in the MBSTF Client, the Media AS rewrites the presentation manifest of the distribution (mbs_delivery.py, contentprep.lua) and pushes the objects to the
# ingest endpoint that the MBSF assigned.
# License: 5G-MAG Public License (v1.0)
import asyncio
import json
import logging
import os
import shutil
import subprocess
import tempfile
import types
import unittest
from unittest import mock

import rt_5gms_as
from rt_5gms_as import mbs_delivery
from rt_5gms_as.app import M3_PATH_PREFIX
from rt_5gms_as.context import Context
from rt_5gms_as.exceptions import NoProblemException, ProblemException
from rt_5gms_as.openapi_5g.models.application_server_content_hosting_configuration import ApplicationServerContentHostingConfiguration as CHC
from rt_5gms_as.proxies.openresty import OpenRestyWebProxy
from rt_5gms_as.server import M3Server

from tests.unit.nginx_rig import CONFIG, chc_dict
from tests.unit.test_reload_failure import FakeProxy, bare_proxy

RESTY = shutil.which('resty') or ('/usr/local/openresty/bin/resty' if os.path.exists('/usr/local/openresty/bin/resty') else None)
PROXIES = os.path.join(os.path.dirname(os.path.abspath(rt_5gms_as.__file__)), 'proxies')
IF1 = 'http://dashif.org/ingest/v1.2/interface-1'
PUSH = {'mode': 'PUSH', 'protocol': IF1, 'baseURL': 'http://ingest.example.net/live1/'}
LOCAL = 'http://localhost:8080/m4d/ps1/'
STATE = {'state': 'PROVISIONED', 'mediaServerBaseUrl': LOCAL}


def network(mode, kind='DISTRIBUTION_NETWORK_MBS'):
    return {'supplementaryDistributionNetworks': [{'distributionNetworkType': kind, 'distributionMode': mode}]}


def document(mode='MODE_HYBRID', delivery=None, kind='DISTRIBUTION_NETWORK_MBS', ingest=None):
    '''The body of the M3 operation: the Content Hosting Configuration, with the extension property of the distribution if a delivery is given'''
    body = chc_dict(1, dist=network(mode, kind), ingest=ingest)
    if delivery is not None:
        body['distributionConfigurations'][0][mbs_delivery.PROPERTY] = delivery
    return body


def request(path, payload=None):
    async def body():
        return b''

    async def read_json():
        return payload
    return types.SimpleNamespace(url=types.SimpleNamespace(path=M3_PATH_PREFIX + path), headers={'content-type': 'application/json'}, body=body, json=read_json)


class Direction(unittest.TestCase):
    def test_355_ed08cfa0af86_the_state_and_the_location_that_the_af_gives_are_read_per_distribution(self):
        body = document(delivery=dict(STATE, ingestUrl='https://mbstf.example/ingest/x/'))
        self.assertEqual(mbs_delivery.parse(body), {'d1': {'state': 'PROVISIONED', 'mediaServerBaseUrl': LOCAL, 'ingestUrl': 'https://mbstf.example/ingest/x/'}})
        self.assertEqual(mbs_delivery.parse(document(delivery={'state': 'REMOVED'})), {'d1': {'state': 'REMOVED'}})
        self.assertEqual(mbs_delivery.parse(document()), {})
        self.assertEqual(mbs_delivery.parse(None), {})

    def test_355_ed08cfa0af86_a_direction_that_cannot_be_acted_on_is_refused(self):
        for delivery in ('PROVISIONED', {}, {'state': 'ON'}, {'state': 'PROVISIONED'}, {'state': 'PROVISIONED', 'mediaServerBaseUrl': 'localhost'},
                         dict(STATE, ingestUrl='ftp://x/'), dict(STATE, other=1), {'state': 'REMOVED', 'mediaServerBaseUrl': LOCAL}):
            with self.subTest(delivery=delivery):
                with self.assertRaises(mbs_delivery.DeliveryProblem):
                    mbs_delivery.parse(document(delivery=delivery))


class Operations(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        config = os.path.join(self.dir.name, 'as.conf')
        with open(config, 'w') as fh:
            fh.write(CONFIG.format(d=self.dir.name, port=18080, extra=''))
        self.ctx = Context(config)
        self.ctx.setAppLog(logging.getLogger('test'))
        self.server = M3Server()
        self.server.setContext(self.ctx)

    def call(self, method, body, *results):
        self.ctx.setWebProxy(FakeProxy(results or (True,)))
        with self.assertRaises((ProblemException, NoProblemException)) as caught:
            asyncio.run(getattr(self.server, method)('c1', CHC.model_validate(body), request=request('/content-hosting-configurations/c1', body)))
        return caught.exception.status_code

    def test_355_ed08cfa0af86_the_direction_is_kept_with_the_configuration_and_goes_with_it(self):
        self.assertEqual(self.call('create_content_hosting_configuration', document(delivery=STATE)), 201)
        self.assertEqual(self.ctx.mbsDelivery('c1'), {'d1': STATE})
        self.assertEqual(self.ctx.mbsDelivery('other'), {})
        self.ctx.deleteContentHostingConfiguration('c1')
        self.assertEqual(self.ctx.mbsDelivery('c1'), {})

    def test_355_ed08cfa0af86_the_direction_arrives_with_the_request_of_the_m3_api(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from rt_5gms_as.openapi_5g.apis.default_api import router
        from rt_5gms_as.server import server
        server.setContext(self.ctx)
        self.addCleanup(server.setContext, None)
        app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
        app.include_router(router, prefix=M3_PATH_PREFIX)

        @app.exception_handler(NoProblemException)
        @app.exception_handler(ProblemException)
        async def answer(request, exc):
            from fastapi.responses import Response
            return Response(status_code=exc.status_code)
        self.ctx.setWebProxy(FakeProxy((True,)))
        answer = TestClient(app).post(M3_PATH_PREFIX + '/content-hosting-configurations/c1', json=document(delivery=STATE))
        self.assertEqual(answer.status_code, 201, answer.text)
        self.assertEqual(self.ctx.mbsDelivery('c1'), {'d1': STATE})

    def test_355_ed08cfa0af86_a_change_of_the_direction_alone_is_applied_and_an_unchanged_one_is_not(self):
        self.call('create_content_hosting_configuration', document(delivery=STATE))
        self.assertEqual(self.call('replace_content_hosting_configuration', document(delivery=STATE)), 204)
        self.assertEqual(self.call('replace_content_hosting_configuration', document(delivery={'state': 'REMOVED'})), 200)
        self.assertEqual(self.ctx.mbsDelivery('c1'), {'d1': {'state': 'REMOVED'}})
        self.assertEqual(self.call('replace_content_hosting_configuration', document()), 200)
        self.assertEqual(self.ctx.mbsDelivery('c1'), {})

    def test_355_ed08cfa0af86_a_change_that_the_web_proxy_does_not_apply_is_not_kept(self):
        self.call('create_content_hosting_configuration', document(delivery={'state': 'REMOVED'}))
        self.assertEqual(self.call('replace_content_hosting_configuration', document(delivery=STATE), False), 500)
        self.assertEqual(self.ctx.mbsDelivery('c1'), {'d1': {'state': 'REMOVED'}})

    def test_355_ed08cfa0af86_a_direction_for_a_distribution_without_an_mbs_network_is_400(self):
        self.assertEqual(self.call('create_content_hosting_configuration', document(delivery=STATE, kind='DISTRIBUTION_NETWORK_EMBMS')), 400)
        plain = chc_dict(1)
        plain['distributionConfigurations'][0][mbs_delivery.PROPERTY] = STATE
        self.assertEqual(self.call('create_content_hosting_configuration', plain), 400)
        self.assertFalse(self.ctx.haveContentHostingConfiguration('c1'))


class WebProxyConfiguration(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.use(None)

    def use(self, addresses):
        """The context of an AS whose option mbstf_addresses is the given text (none if None)"""
        config = os.path.join(self.dir.name, 'as.conf')
        with open(config, 'w') as fh:
            fh.write(CONFIG.format(d=self.dir.name, port=18080, extra='' if addresses is None else 'mbstf_addresses = %s' % addresses))
        self.ctx = Context(config)
        self.ctx.setAppLog(logging.getLogger('test'))

    def written(self, body, addresses=None):
        if addresses is not None:
            self.use(addresses)
        self.ctx.addContentHostingConfiguration('c1', CHC.model_validate(body))
        self.ctx.setMbsDelivery('c1', mbs_delivery.parse(body))
        real = os.path.isfile
        with mock.patch('os.path.isfile', side_effect=lambda name: True if name.endswith('mime.types') else real(name)):
            self.assertTrue(asyncio.run(bare_proxy(OpenRestyWebProxy, self.ctx).writeConfiguration()))
        with open(os.path.join(self.dir.name, 'nginx.conf')) as fh:
            return fh.read()

    def test_b60302a4996c_the_manifest_of_a_distribution_in_mbs_delivery_names_the_media_server_of_the_mbstf_client(self):
        for mode in ('MODE_HYBRID', 'MODE_DYNAMIC'):
            with self.subTest(mode=mode):
                text = self.written(document(mode, STATE))
                self.assertIn('contentprep.header_filter(contentprep.cfg("c1:/m4d/ps1/:processing"', text)
                self.assertIn('"mbs": {"server": "%s", "base": "http://as.example.net/m4d/ps1/", "exclusive": false}' % LOCAL, text)

    def test_b60302a4996c_a_distribution_whose_service_is_removed_or_that_has_no_direction_is_served_as_before(self):
        for delivery in ({'state': 'REMOVED'}, None):
            with self.subTest(delivery=delivery):
                text = self.written(document('MODE_DYNAMIC', delivery))
                self.assertNotIn('contentprep.header_filter', text)
                self.assertIn('location /m4d/ps1/', text)

    def test_b60302a4996c_a_template_of_the_distribution_and_the_direction_both_apply(self):
        body = document(delivery=STATE)
        body['distributionConfigurations'][0]['contentPreparationTemplateId'] = 't1'
        self.ctx.contentPreparationTemplates().put('t1', b'{"replacements": [{"find": "a", "replace": "b"}]}', 'application/vnd.5gmag.content-processing+json')
        text = self.written(body)
        self.assertIn('"replacements": [["a", "b"]]', text)
        self.assertIn('"mbs": {"server"', text)

    def test_88ef1add86dd_the_manifest_of_an_exclusive_distribution_points_only_to_the_media_server_of_the_mbstf_client(self):
        self.assertEqual(mbs_delivery.processing(STATE, 'MODE_EXCLUSIVE', 'http://as.example.net/m4d/ps1/'),
                         {'server': LOCAL, 'base': 'http://as.example.net/m4d/ps1/', 'exclusive': True})
        self.assertEqual(mbs_delivery.processing(STATE, 'MODE_HYBRID', 'http://as.example.net/m4d/ps1/')['exclusive'], False)
        self.assertIsNone(mbs_delivery.processing({'state': 'REMOVED'}, 'MODE_HYBRID', 'http://as.example.net/m4d/ps1/'))
        self.assertIsNone(mbs_delivery.processing(None, 'MODE_HYBRID', 'http://as.example.net/m4d/ps1/'))

    def test_88ef1add86dd_an_exclusive_distribution_in_mbs_delivery_is_served_to_the_mbstf_only(self):
        # TS 26.510 table 8.8.3.3-1 takes the content of MODE_EXCLUSIVE away from M4; the MBSTF still ingests it from the AS, so the location answers the
        # addresses of the MBSTF (the option mbstf_addresses) and nobody else
        text = self.written(document('MODE_EXCLUSIVE', STATE), '192.0.2.0/24, 2001:db8::1')
        location = text[text.index('location /m4d/ps1/'):]
        self.assertIn('allow 192.0.2.0/24;', location)
        self.assertIn('allow 2001:db8::1/128;', location)
        self.assertLess(location.index('allow 192.0.2.0/24;'), location.index('deny all;'))
        self.assertIn('"exclusive": true', location)

    def test_88ef1add86dd_an_exclusive_distribution_stays_unavailable_without_the_addresses_of_the_mbstf_or_the_service(self):
        for delivery, addresses in ((STATE, None), (STATE, ''), ({'state': 'REMOVED'}, '192.0.2.1'), (None, '192.0.2.1')):
            with self.subTest(delivery=delivery, addresses=addresses):
                self.assertNotIn('location /m4d/ps1/', self.written(document('MODE_EXCLUSIVE', delivery), addresses))

    def test_88ef1add86dd_a_hybrid_distribution_is_served_to_everybody(self):
        self.assertNotIn('deny all;', self.written(document('MODE_HYBRID', STATE), '192.0.2.1'))

    def test_88ef1add86dd_the_addresses_of_the_mbstf_are_read_from_the_option(self):
        for value, expected in (('192.0.2.1', ['192.0.2.1/32']), (' 192.0.2.0/24 , 2001:db8::/32', ['192.0.2.0/24', '2001:db8::/32']), ('', []),
                                ('192.0.2.1, nonsense', ['192.0.2.1/32'])):
            with self.subTest(value=value):
                self.use(value)
                self.assertEqual(self.ctx.mbstfAddresses(), expected)

    def test_bdde0e65e210_an_ingest_endpoint_of_the_mbstf_receives_the_objects_that_the_as_has_received_by_push(self):
        body = document(delivery=dict(STATE, ingestUrl='https://mbstf.example/base/tmgi1/'), ingest=PUSH)
        text = self.written(body)
        start = text.index('pushingest.cfg("c1:/live1/", [==[') + len('pushingest.cfg("c1:/live1/", [==[')
        distributions = json.loads(text[start:text.index(']==]', start)])['distributions']
        pushes = [d for d in distributions if 'url' in d]
        self.assertEqual([(d['url'], d['method']) for d in pushes], [('https://mbstf.example/base/tmgi1/', 'PUT')])

    def test_bdde0e65e210_an_ingest_endpoint_is_not_used_while_the_service_is_removed(self):
        body = document(delivery={'state': 'REMOVED'}, ingest=PUSH)
        text = self.written(body)
        start = text.index('pushingest.cfg("c1:/live1/", [==[') + len('pushingest.cfg("c1:/live1/", [==[')
        self.assertEqual([d for d in json.loads(text[start:text.index(']==]', start)])['distributions'] if 'url' in d], [])


LUA = '''
package.path = "%s/?.lua;" .. package.path
local m = require "contentprep"
local cfg = {replacements = {}, mbs = {server = "%s", base = "%s", exclusive = %s}}
print((m.process(cfg, "%s", [==[%s]==])))
'''


@unittest.skipIf(RESTY is None, 'the resty command of OpenResty is not available')
class ManifestRewrite(unittest.TestCase):
    BASE = 'http://as.example.net/m4d/ps1/'

    def process(self, body, exclusive=False, content_type='application/dash+xml', server=LOCAL):
        script = LUA % (PROXIES, server, self.BASE, 'true' if exclusive else 'false', content_type, body)
        out = subprocess.run([RESTY, '-e', script], capture_output=True, text=True, timeout=60)
        self.assertEqual(out.returncode, 0, out.stderr)
        return out.stdout[:-1] if out.stdout.endswith('\n') else out.stdout

    def test_b60302a4996c_a_hybrid_manifest_names_the_media_server_of_the_mbstf_client_and_the_as(self):
        self.assertEqual(self.process('<MPD type="dynamic"><Period id="1"/></MPD>'),
                         '<MPD type="dynamic"><BaseURL>%s</BaseURL><BaseURL>%s</BaseURL><Period id="1"/></MPD>' % (LOCAL, self.BASE))

    def test_88ef1add86dd_an_exclusive_manifest_names_only_the_media_server_of_the_mbstf_client(self):
        self.assertEqual(self.process('<MPD><Period/></MPD>', True), '<MPD><BaseURL>%s</BaseURL><Period/></MPD>' % LOCAL)

    def test_b60302a4996c_a_relative_base_url_of_the_manifest_is_also_given_for_the_media_server(self):
        self.assertEqual(self.process('<MPD><BaseURL>video/</BaseURL><Period/></MPD>'),
                         '<MPD><BaseURL>%svideo/</BaseURL><BaseURL>video/</BaseURL><Period/></MPD>' % LOCAL)
        self.assertEqual(self.process('<MPD><BaseURL>video/</BaseURL><Period/></MPD>', True), '<MPD><BaseURL>%svideo/</BaseURL><Period/></MPD>' % LOCAL)
        # an absolute one names a location that the author chose: it stays, and the Period is not touched
        absolute = '<MPD><BaseURL>http://origin.example/v/</BaseURL><Period><BaseURL>x/</BaseURL></Period></MPD>'
        self.assertEqual(self.process(absolute), absolute)

    def test_b60302a4996c_the_urls_are_written_as_text_of_the_document_and_only_a_dash_manifest_is_rewritten(self):
        self.assertEqual(self.process('<MPD><Period/></MPD>', True, 'application/dash+xml; charset=utf-8', 'http://l.example/a?x=1&y=2'),
                         '<MPD><BaseURL>http://l.example/a?x=1&amp;y=2</BaseURL><Period/></MPD>')
        self.assertEqual(self.process('<MPD><Period/></MPD>', False, 'application/vnd.apple.mpegurl'), '<MPD><Period/></MPD>')
        self.assertEqual(self.process('<MPD><Period/></MPD>', False, 'video/mp4'), '<MPD><Period/></MPD>')
        self.assertEqual(self.process('<MPDX/>'), '<MPDX/>')


if __name__ == '__main__':
    unittest.main()
