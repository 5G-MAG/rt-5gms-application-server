# Tests, through the whole AS (M3 provisioning, the real OpenResty at M4d, HTTP requests of a Media Player and of a pulling client, a mock origin at M2d), of the hosting of the
# Media Entry Points (a presentation manifest or a 3GP/MP4 file), of the distribution of one media file in several formats, of the transport resources that are addressed by their
# own URLs, and of the retention of content (TS 26.501 clauses 4.8, 4.9.3.2 and 5.12.4.4, TS 26.512 clauses 4.6.1, 4.6.2, 4.7.2.1, 4.14 and 10.1).
# Each test carries the identifiers of the requirement rows that it proves.
# License: 5G-MAG Public License (v1.0)
import asyncio
import logging
import os
import re
import tempfile
import time
import unittest
from unittest import mock

from rt_5gms_as.context import Context
from rt_5gms_as.openapi_5g.models.application_server_content_hosting_configuration import ApplicationServerContentHostingConfiguration as CHC
from rt_5gms_as.proxies.openresty import OpenRestyWebProxy
from tests.unit.as_rig import RealAS
from tests.unit.nginx_rig import chc_dict
from tests.unit.test_reload_failure import bare_proxy

HOSTING = '/content-hosting-configurations'
DASH = 'application/dash+xml'
HLS = 'application/vnd.apple.mpegurl'
MPD_V1 = b'<MPD type="dynamic" availabilityStartTime="2026-01-01T00:00:00Z" minimumUpdatePeriod="PT1S"><Period id="1" start="PT0S"><BaseURL>seg.m4s</BaseURL></Period></MPD>'
MPD_V2 = MPD_V1.replace(b'id="1"', b'id="2"')
PLAYLIST = b'#EXTM3U\n#EXT-X-VERSION:7\n#EXT-X-MAP:URI="init.mp4"\n#EXTINF:4.0,\nseg.m4s\n'
MBS_DYNAMIC = {'supplementaryDistributionNetworks': [{'distributionNetworkType': 'DISTRIBUTION_NETWORK_MBS', 'distributionMode': 'MODE_DYNAMIC'}]}


class MediaEntryPoints(RealAS):
    def route(self, path, body, media_type, **headers):
        self.origin.routes['/media/' + path] = self.origin.answer(200, dict({'Content-Type': media_type}, **headers), body)

    def requests_of(self, path):
        return [entry for entry in self.origin.log if entry[1].split('?')[0] == '/media/' + path]

    def test_0e74c75e7f48_551c317292bc_a_3gp_or_mp4_file_is_hosted_and_a_request_for_it_is_answered_with_200_and_the_file(self):
        # TS 26.512 clause 4.6.2 (progressive download at reference point M4d): in order to establish such a session, the 5GMSd AS shall host an 3GP/MP4 file; on success, the 5GMSd
        # AS shall respond with a 200 (OK) message that includes the requested Media Player Entry (3GP/MP4) resource. The file is fetched from the origin and then held by the AS
        movie = bytes(range(256)) * 40
        for name, media_type in (('movie.mp4', 'video/mp4'), ('clip.3gp', 'video/3gpp')):
            with self.subTest(name):
                self.route(name, movie, media_type)
                svc = self.provision(dist={'entryPoint': {'relativePath': name, 'contentType': media_type, 'profiles': ['urn:3gpp:5gms:content-format:progressive-download']}})
                for _ in range(2):
                    status, fields, body = self.m4d(svc, name)
                    self.assertEqual((status, body, fields['content-type']), (200, movie, media_type))
                self.assertEqual(len(self.requests_of(name)), 1)

    def test_735d23c5cf7f_bb70d2f86ec1_an_mpd_is_hosted_and_a_request_for_it_is_answered_with_200_and_the_mpd(self):
        # TS 26.512 clause 4.6.1 (DASH session at reference point M4d): the 5GMSd AS shall host an MPD; on success, the 5GMSd AS shall respond with a 200 (OK) message that includes
        # the requested Media Player Entry (MPD) resource, in the media type of its manifest
        self.route('hosted.mpd', MPD_V1, DASH)
        svc = self.provision(dist={'entryPoint': {'relativePath': 'hosted.mpd', 'contentType': DASH, 'profiles': ['urn:mpeg:dash:profile:isoff-live:2011']}})
        status, fields, body = self.m4d(svc, 'hosted.mpd')
        self.assertEqual((status, body, fields['content-type']), (200, MPD_V1, DASH))
        # the manifest of a distribution without a declared entry point is hosted in the same way
        other = self.provision()
        self.assertEqual(self.m4d(other, 'hosted.mpd')[0::2], (200, MPD_V1))

    def test_237e068c47c3_6c7e66254be5_53fde72dd3ce_one_configuration_serves_a_dash_and_an_hls_manifest_over_the_media_files_that_the_two_share(self):
        # TS 26.501 clause 4.8: provisioning and content ingest shall support the possibility that different formats may share common media files (for example CMAF to be used
        # for DASH and HLS) and the ability to serve different formats; TS 26.512 clause 4.14: the 5GMSd AS shall host an MPD or any other presentation manifest such as an HLS
        # Variant Playlist as the 5GMSd Media Entry Point (for dynamically provisioned downlink streaming via MBS: a distribution network of the mode MODE_DYNAMIC). One Content Hosting Configuration with the ingest of the media files
        # and two distribution configurations, each with its own entry point and URL
        self.route('manifest.mpd', MPD_V1, DASH)
        self.route('master.m3u8', PLAYLIST, HLS)
        self.route('shared.m4s', b'one cmaf segment', 'video/mp4')
        body = chc_dict(self.origin.port, prefix='/m4d/formats/dash/', dist=dict(MBS_DYNAMIC, **{'entryPoint': {'relativePath': 'manifest.mpd', 'contentType': DASH,
                                                                                                                  'profiles': ['urn:mpeg:dash:profile:isoff-live:2011']}}))
        body['distributionConfigurations'].append({'distributionId': 'hls', 'canonicalDomainName': 'as.example.net', 'baseURL': 'http://as.example.net/m4d/formats/hls/',
                                                   'entryPoint': {'relativePath': 'master.m3u8', 'contentType': HLS, 'profiles': ['urn:3gpp:5gms:content-format:hls']},
                                                   **MBS_DYNAMIC})
        response = self.server.m3.post(HOSTING + '/formats', json=body)
        self.assertEqual(response.status_code, 201, response.text)
        self.addCleanup(lambda: self.server.m3.delete(HOSTING + '/formats'))
        got = {name: self.server.m4d('as.example.net', '/m4d/formats/' + name) for name in ('dash/manifest.mpd', 'hls/master.m3u8', 'dash/shared.m4s', 'hls/shared.m4s')}
        self.assertEqual((got['dash/manifest.mpd'][0], got['dash/manifest.mpd'][1]['content-type'], got['dash/manifest.mpd'][2]), (200, DASH, MPD_V1))
        self.assertEqual((got['hls/master.m3u8'][0], got['hls/master.m3u8'][1]['content-type'], got['hls/master.m3u8'][2]), (200, HLS, PLAYLIST))
        # the media file is the same one in both formats, from the one ingest of the configuration
        self.assertEqual((got['dash/shared.m4s'][0], got['dash/shared.m4s'][2]), (200, b'one cmaf segment'))
        self.assertEqual((got['hls/shared.m4s'][0], got['hls/shared.m4s'][2]), (200, b'one cmaf segment'))
        self.assertEqual({entry[1] for entry in self.origin.log}, {'/media/manifest.mpd', '/media/master.m3u8', '/media/shared.m4s'})
        # a manifest is in the format of the distribution that it belongs to only
        self.assertEqual(self.server.m4d('as.example.net', '/m4d/formats/hls/manifest.mpd')[2], MPD_V1)

    def test_7ea5574983a0_a_manifest_that_the_player_polls_is_served_with_the_update_of_the_origin_after_its_caching_time(self):
        # TS 26.512 clause 4.7.2.1 (dynamically provisioned downlink media streaming via MBS): the 5GMSd AS creates or hosts a presentation manifest that is regularly polled by the
        # Media Player for a potential update. The AS hosts it: a poll gets the copy that the AS holds, and the update of the origin once the caching time of the rule has gone
        self.route('live.mpd', MPD_V1, DASH)
        svc = self.provision(dist=dict(MBS_DYNAMIC, cachingConfigurations=[{'urlPatternFilter': r'\.mpd$', 'cachingDirectives': {'maxAge': 1}}]))
        self.assertEqual(self.m4d(svc, 'live.mpd')[2], MPD_V1)
        self.route('live.mpd', MPD_V2, DASH)
        self.assertEqual(self.m4d(svc, 'live.mpd')[2], MPD_V1)
        self.assertEqual(len(self.requests_of('live.mpd')), 1)
        # the player polls: the copy that the AS holds is kept for the caching time of the rule at least, and then the poll gets the update (the time is counted in whole
        # seconds by the web proxy, so the update comes a little after the maxAge of 1 second)
        deadline = time.time() + 10
        polled = self.m4d(svc, 'live.mpd')[2]
        while polled != MPD_V2 and time.time() < deadline:
            time.sleep(0.3)
            polled = self.m4d(svc, 'live.mpd')[2]
        self.assertEqual(polled, MPD_V2)
        self.assertEqual(len(self.requests_of('live.mpd')), 2)

    def test_ecf63e9586eb_a_client_that_pulls_the_content_of_the_as_with_http_get_gets_the_manifest_and_each_object_it_names(self):
        # TS 26.501 clause 4.9.3.2: the MBSTF ingests content from the 5GMSd AS using the pull-based ingest method at reference point Nmb8. The AS answers the HTTP GET requests of
        # a pulling client (no Media Player: no client data, an agent of its own) for the manifest of a distribution with an MBS network and then for the object that it names
        self.route('pull.mpd', MPD_V1, DASH)
        svc = self.provision(dist=MBS_DYNAMIC)
        headers = {'User-Agent': 'mbstf-pull/1.0', 'Accept': '*/*'}
        status, fields, manifest = self.m4d(svc, 'pull.mpd', headers=headers)
        self.assertEqual((status, manifest), (200, MPD_V1))
        for name in re.findall(rb'<BaseURL>([^<]+)</BaseURL>', manifest):
            status, fields, body = self.m4d(svc, name.decode(), headers=headers)
            self.assertEqual((status, body), (200, b'segment'))
        # an object that is not at the origin is not made up by the AS
        self.assertEqual(self.m4d(svc, 'not-there.m4s', headers=headers)[0], 404)

    def test_90ea8f80d578_each_transport_resource_of_a_media_resource_has_its_own_address_at_m4(self):
        # TS 26.512 clause 10.1: a media resource shall be made available at reference point M4 as one or more transport resources where each transport resource shall be uniquely
        # addressable. Two configurations have the same relative path under their own URLs and get their own content; one media file that two distributions make available is two
        # transport resources, each at its own URL; an address that no distribution has is no transport resource; and an address is not given to two
        self.route('a/x.m4s', b'content of a', 'video/mp4')
        self.route('b/x.m4s', b'content of b', 'video/mp4')
        first = self.provision(origin_path='/media/a/')
        second = self.provision(origin_path='/media/b/')
        self.assertNotEqual(first.url('x.m4s'), second.url('x.m4s'))
        self.assertEqual((self.m4d(first, 'x.m4s')[2], self.m4d(second, 'x.m4s')[2]), (b'content of a', b'content of b'))
        body = chc_dict(self.origin.port, prefix='/m4d/two-ways/one/', origin_path='/media/a/')
        body['distributionConfigurations'].append({'distributionId': 'second', 'canonicalDomainName': 'as.example.net', 'baseURL': 'http://as.example.net/m4d/two-ways/two/'})
        self.assertEqual(self.server.m3.post(HOSTING + '/two-ways', json=body).status_code, 201)
        self.addCleanup(lambda: self.server.m3.delete(HOSTING + '/two-ways'))
        for way in ('one', 'two'):
            self.assertEqual(self.server.m4d('as.example.net', '/m4d/two-ways/%s/x.m4s' % way)[0::2], (200, b'content of a'))
        self.assertEqual(self.server.m4d('as.example.net', '/m4d/two-ways/three/x.m4s')[0], 404)
        # the address of a transport resource is not given to another one: the same host name and path in another configuration is a conflict
        clash = chc_dict(self.origin.port, prefix='/m4d/two-ways/one/', origin_path='/media/b/')
        self.assertEqual(self.server.m3.post(HOSTING + '/clash', json=clash).status_code, 409)
        self.assertEqual(self.server.m4d('as.example.net', '/m4d/two-ways/one/x.m4s')[2], b'content of a')


class Retention(unittest.TestCase):
    def test_4bb173e0b1c5_the_content_is_retained_by_the_as_for_a_period_of_time_that_is_an_option_with_a_default_of_30_days(self):
        # TS 26.501 clause 5.12.4.4 (time-shifted viewing): the content is retained by the 5GMSd AS for a period of time to support time shifted access. The cache of the web proxy
        # keeps an object until it has not been used for the period of the option cache_inactive (30 days by default), and an object that the caching rule keeps forever is not
        # dropped before (the test of that is test_f0477fed4e99 of test_rows_caching.py)
        for option, expected in ((None, '30d'), ('cache_inactive = 5d\n', '5d')):
            with self.subTest(option=option):
                directory = tempfile.TemporaryDirectory()
                self.addCleanup(directory.cleanup)
                config = os.path.join(directory.name, 'as.conf')
                with open(config, 'w') as fh:
                    fh.write('[DEFAULT]\nlog_dir = {d}/log\nrun_dir = {d}/run\n[5gms_as]\ncache_dir = {d}/as/cache\ndocroot = {d}/as/docroots\ncertificates_cache = {d}/as/certificates\n'
                             'http_port = 18080\n{o}[5gms_as.nginx]\nconfig_file = {d}/nginx.conf\nroot_temp = {d}/temp\nresolvers = 127.0.0.1\n'.format(d=directory.name, o=option or ''))
                ctx = Context(config)
                ctx.setAppLog(logging.getLogger('test'))
                ctx.addContentHostingConfiguration('c1', CHC.model_validate(chc_dict(1)))
                real = os.path.isfile
                with mock.patch('os.path.isfile', side_effect=lambda name: True if name.endswith('mime.types') else real(name)):
                    self.assertTrue(asyncio.run(bare_proxy(OpenRestyWebProxy, ctx).writeConfiguration()))
                with open(os.path.join(directory.name, 'nginx.conf')) as fh:
                    self.assertRegex(fh.read(), r'proxy_cache_path [^;]*inactive=%s;' % expected)
