# Tests, through the whole AS (a child process with OpenResty and the reporter, HTTP requests of a Media Player at reference point M4d, a mock origin at M2d and a mock AF at
# M3d that serves the Service Access Information and records what it gets), of the in-band client data reporting: the CMCD information that a request at M4d carries is taken by
# the web proxy, handed to the reporter, reported to the AF at M3d, and is not passed on to the origin (TS 26.501 clause 5.13 and TS 26.512 clauses 8.1, 10.5.1, 11.4 and G.5.2.2).
# Each test carries the identifiers of the requirement rows that it proves.
# License: 5G-MAG Public License (v1.0)
import json
import shutil
import tempfile
import time
import unittest
import urllib.parse

from tests.unit.as_rig import RealAS
from tests.unit.test_m3d import TERM, config_entry, sai
from tests.unit.test_rows_metrics_envelope import schema_errors
from tests.unit.test_rows_metrics_reports import UUID_1, UUID_2, MockAf

API = '/3gpp-maf-session-handling/v1'
# a manifest of the Application Provider with an in-band Service Description for the client data reporting (the elements are those of the DASH Service Description;
# what the AS has to do with it is to serve it as it is)
MPD = b'''<?xml version="1.0" encoding="UTF-8"?>
<MPD xmlns="urn:mpeg:dash:schema:mpd:2011" type="static" mediaPresentationDuration="PT8S" minBufferTime="PT2S" profiles="urn:mpeg:dash:profile:isoff-on-demand:2011">
  <ServiceDescription id="0">
    <ClientDataReporting>
      <CMCDParameters schemeIdUri="urn:mpeg:dash:cmcd:2023" contentID="urn:example:asset:7" mode="query" includeInRequests="segment" keys="br bl"/>
    </ClientDataReporting>
  </ServiceDescription>
  <Period id="1"><AdaptationSet mimeType="video/mp4"><Representation id="v1" bandwidth="2500000"><BaseURL>seg.m4s</BaseURL></Representation></AdaptationSet></Period>
</MPD>
'''


def encoded(payload):
    '''The value of the CMCD query argument: the payload as the URL-encoded text'''
    return 'CMCD=' + urllib.parse.quote(payload, safe='')


class CmcdRig(RealAS):
    '''The AS with the section [5gms_as.m3d] whose AF is a mock on a port of its own; a session is taken as ended after 2 seconds without a request'''
    af_class = MockAf
    m3d_options = ''

    @classmethod
    def setUpClass(cls):
        cls.af = cls.af_class()
        cls.socket_dir = tempfile.mkdtemp(prefix='m3d-')
        cls.extra_sections = '\n[5gms_as.m3d]\naf_url = %s\nsession_idle_timeout = 2\nsamples_socket = %s/cmcd.sock\n%s' % (cls.af.url, cls.socket_dir, cls.m3d_options)
        try:
            super().setUpClass()
        except Exception:
            cls.af.shutdown()
            shutil.rmtree(cls.socket_dir, ignore_errors=True)
            raise
        cls.origin.routes['/media/manifest.mpd'] = cls.origin.answer(200, {'Content-Type': 'application/dash+xml'}, MPD)

    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        cls.af.shutdown()
        cls.af.server_close()
        shutil.rmtree(cls.socket_dir, ignore_errors=True)

    def service(self, name, *entries):
        '''A Content Hosting Configuration of the external service identifier ext.<name>, whose Service Access Information has the client metrics reporting configurations entries
        and the Provisioning Session ps-<name>; the AS has asked the AF for it when this returns'''
        psid, external = 'ps-' + name, 'ext.' + name
        for entry in entries:
            entry['serverAddresses'] = [self.af.url + API + '/']
        self.af.sai[external] = sai(*entries, psid=psid)
        svc = self.provision(external_service_id=external)
        self.assertTrue(self.af.waiting_for('GET', API + '/service-access-information/' + external), self.server.output())
        self.applied(external)
        return svc, psid

    def applied(self, external, timeout=30):
        '''Wait until the AS has taken up the Service Access Information of the external service identifier (its log says so), and not only asked for it'''
        deadline = time.time() + timeout
        while 'Service Access Information of %s:' % external not in self.server.output():
            self.assertLess(time.time(), deadline, self.server.output())
            time.sleep(0.05)

    def reports(self, psid, count=1, timeout=30):
        '''The (path, body of the report) of the reports that the AF got below the Provisioning Session, when there are at least count of them'''
        posts = self.af.waiting_for('POST', API + '/provisioning-sessions/%s/' % psid, count=count, timeout=timeout)
        self.assertGreaterEqual(len(posts), count, 'the reports did not arrive\n' + self.server.output())
        return [(path, json.loads(body)) for _, _, path, _, body in posts]

    @staticmethod
    def data_of(reports):
        '''{(configuration, session): the objects of the client data of the first sample} of the reports'''
        got = {}
        for path, report in reports:
            session, = report['sessions']
            data = session['samples'][0]['mediaStreamingClientData']
            got[(path.rsplit('/', 1)[1], session['sessionId'])] = {k: v for k, v in data.items() if k != 'requestUrl'}
        return got


class ClientDataAtM4d(CmcdRig):
    def test_304ea9b7c7f4_the_requested_media_data_is_delivered_to_the_media_player_also_when_the_request_carries_client_data(self):
        # TS 26.501 clause 5.13.2 step 5d: the 5GMSd AS delivers the requested media data to the Media Player at reference point M4d (the request of step 5a carries client data)
        svc, _ = self.service('delivery', config_entry('object'))
        requests = [({}, ''),
                    ({'CMCD-Session': 'sid="d1"', 'CMCD-Object': 'br=900,ot=v', 'CMCD-Request': 'mtp=5000', 'CMCD-Status': 'bs'}, ''),
                    ({}, '?' + encoded('sid="d2",br=900,ot=v')),
                    ({'CMCD-Session': 'sid="d3"'}, '?other=1&' + encoded('br=100'))]
        for headers, query in requests:
            with self.subTest(headers=headers, query=query):
                status, fields, body = self.m4d(svc, 'seg.m4s' + query, headers=headers)
                self.assertEqual((status, body, fields['content-type']), (200, b'segment', 'video/mp4'))
        self.assertEqual(self.m4d(svc, 'other.bin', headers={'CMCD-Session': 'sid="d4"'})[0::2], (200, b'other'))

    def test_438ed1be1f2a_da2d3afd0b63_client_data_in_the_request_headers_or_the_query_argument_is_reported_to_the_af_at_m3d(self):
        # TS 26.501 clause 5.13.1: client data is initially sent to the 5GMSd AS via reference point M4d, and from there provided to the 5GMSd AF using the QoE metrics reporting
        # mechanism at reference point M3d; step 5b: the 5GMSd AS extracts and processes client data from this request. Two clients: one sends it in the request headers
        # (CMCD-Session and the others) and one in the CMCD query argument; each one is a media delivery session of its own
        svc, psid = self.service('inband', config_entry('object'), config_entry('request'))
        self.assertEqual(self.m4d(svc, 'seg.m4s', headers={'CMCD-Session': 'sid="%s"' % UUID_1, 'CMCD-Object': 'br=2500,ot=v,d=4004', 'CMCD-Request': 'mtp=15000,su'})[0], 200)
        self.assertEqual(self.m4d(svc, 'seg.m4s?' + encoded('bl=12000,br=1800,ot=a,sid="%s"' % UUID_2))[0], 200)
        reports = self.reports(psid, count=4)
        self.assertEqual(len(reports), 4)
        self.assertEqual(self.data_of(reports), {
            ('mrc-object', UUID_1): {'cmcdObjectInfo': {'br': 2500, 'd': 4004, 'ot': 'v'}},
            ('mrc-request', UUID_1): {'cmcdRequestInfo': {'mtp': 15000, 'su': True}},
            ('mrc-object', UUID_2): {'cmcdObjectInfo': {'br': 1800, 'ot': 'a'}},
            ('mrc-request', UUID_2): {'cmcdRequestInfo': {'bl': 12000}}})
        for path, report in reports:
            self.assertEqual(schema_errors(report), [], path)
            self.assertEqual(report['sessions'][0]['provisioningSessionId'], psid)
            # the URL of the request is the one that the player used, without the query
            self.assertEqual(report['sessions'][0]['samples'][0]['mediaStreamingClientData']['requestUrl'], 'http://as.example.net%sseg.m4s' % svc.prefix)

    def test_23392a79d2c9_the_client_data_that_the_configuration_requests_is_reported_and_nothing_else(self):
        # TS 26.501 clause 5.13.2 step 5f: the 5GMSd AS reports the requested client data to the 5GMSd AF via reference point M3d. What is requested is the subset of metrics
        # that the client metrics reporting configuration lists
        svc, psid = self.service('requested', config_entry('object', metrics=[TERM + 'object/br', TERM + 'object/ot']))
        headers = {'CMCD-Session': 'sid="%s",cid="c9"' % UUID_1, 'CMCD-Object': 'br=3000,ot=v,d=4004,tb=6000', 'CMCD-Request': 'mtp=9000,bl=5000', 'CMCD-Status': 'rtp=800'}
        self.assertEqual(self.m4d(svc, 'seg.m4s', headers=headers)[0], 200)
        (path, report), = self.reports(psid)
        self.assertEqual(path, API + '/provisioning-sessions/%s/metrics-reporting/mrc-object' % psid)
        self.assertEqual(self.data_of([(path, report)]), {('mrc-object', UUID_1): {'cmcdObjectInfo': {'br': 3000, 'ot': 'v'}}})
        self.assertEqual(report['sessions'][0]['contentId'], 'c9')
        time.sleep(1.5)
        self.assertEqual(len(self.reports(psid)), 1)

    def test_f05be60186d3_the_af_configures_the_as_to_extract_client_data_by_the_service_access_information_it_offers(self):
        # TS 26.501 clause 5.13.2 step 1c: the 5GMSd AF also configures the 5GMSd AS to extract client data from media requests at reference point M4d and report it to the
        # 5GMSd AF via reference point M3d. The AS is configured by the Service Access Information that it gets from the AF: without a configuration in it the client data of
        # the requests is not reported, and when the AF offers one the AS takes it up and reports the requests that come after
        svc, psid = self.service('configured')
        external = 'ext.configured'
        self.assertEqual(self.m4d(svc, 'seg.m4s', headers={'CMCD-Session': 'sid="before"', 'CMCD-Object': 'br=1'})[0], 200)
        gets = len(self.af.waiting_for('GET', API + '/service-access-information/' + external))
        self.af.sai[external] = sai(config_entry('object', serverAddresses=[self.af.url + API + '/']), psid=psid)
        # the AS gets the Service Access Information again when its time to live has passed
        self.assertTrue(self.af.waiting_for('GET', API + '/service-access-information/' + external, count=gets + 1, timeout=30), self.server.output())
        self.assertEqual(self.m4d(svc, 'seg.m4s', headers={'CMCD-Session': 'sid="after"', 'CMCD-Object': 'br=2'})[0], 200)
        reports = self.reports(psid)
        self.assertEqual(self.data_of(reports), {('mrc-object', 'after'): {'cmcdObjectInfo': {'br': 2}}})
        time.sleep(1.5)
        self.assertEqual(len(self.reports(psid)), 1)

    def test_67e99efbe569_client_data_of_a_request_at_m4d_is_not_included_in_the_request_to_the_origin(self):
        # TS 26.512 clause 8.1: CMCD information conveyed to the 5GMSd AS at reference point M4d shall not be included in requests to the 5GMSd Application Provider at M2d
        svc, _ = self.service('origin', config_entry('object'))
        sent = {'CMCD-Session': 'sid="o1"', 'CMCD-Object': 'br=1', 'CMCD-Request': 'mtp=2', 'CMCD-Status': 'bs', 'CMCD': 'br=3'}
        for number, query in enumerate(('', '?' + encoded('sid="o1",br=4'), '?x=1&' + encoded('br=5') + '&y=2', '?' + encoded('br=6') + '&y=3')):
            with self.subTest(query=query):
                self.origin.log.clear()
                # a path of its own for each request: the origin is asked every time
                self.origin.routes['/media/o%d.m4s' % number] = self.origin.answer(200, {'Content-Type': 'video/mp4'}, b'o')
                self.assertEqual(self.m4d(svc, 'o%d.m4s%s' % (number, query), headers=sent)[0], 200)
                (command, path, headers), = self.origin.log
                self.assertEqual(command, 'GET')
                self.assertNotIn('CMCD', path.upper())
                self.assertEqual([name for name in headers if name.upper().startswith('CMCD')], [])
                # what else the client sent in the query goes on
                query_of_origin = urllib.parse.parse_qs(path.partition('?')[2])
                self.assertEqual({key: value for key, value in query_of_origin.items()}, {key: value for key, value in urllib.parse.parse_qs(query.lstrip('?')).items() if key != 'CMCD'})

    def test_af43401e6909_e28be5542377_a_request_is_answered_from_the_cache_and_goes_to_the_origin_only_when_the_data_is_not_cached(self):
        # TS 26.501 clause 5.13.2 step 5c: the 5GMSd AS checks if the requested data is already cached and if not, requests the data from the upstream 5GMSd Application Provider.
        # The client data of a request (here a different one each time) does not make a resource a different one
        svc, _ = self.service('cache', config_entry('object'))
        self.origin.log.clear()
        answers = []
        for headers, query in (({'CMCD-Session': 'sid="c1"', 'CMCD-Object': 'br=1'}, ''), ({'CMCD-Session': 'sid="c2"', 'CMCD-Object': 'br=2'}, ''),
                               ({}, '?' + encoded('sid="c3",br=3')), ({}, '?' + encoded('sid="c4",br=4'))):
            answers.append(self.m4d(svc, 'seg.m4s' + query, headers=headers)[0::2])
        self.assertEqual(answers, [(200, b'segment')] * 4)
        self.assertEqual([entry[:2] for entry in self.origin.log], [('GET', '/media/seg.m4s')])
        self.assertEqual(self.m4d(svc, 'other.bin', headers={'CMCD-Session': 'sid="c5"'})[0::2], (200, b'other'))
        self.assertEqual([entry[1] for entry in self.origin.log], ['/media/seg.m4s', '/media/other.bin'])

    def test_c4010581f81c_the_in_band_service_description_of_the_manifest_of_the_application_provider_reaches_the_media_player_as_it_is(self):
        # TS 26.512 clause G.5.2.2: a 5GMSd AS offering CMCD-based client reporting shall support the configuration of this feature by means of the client data reporting
        # configuration for CMCD in the in-band Service Description of the manifest (the restriction of the requests that include CMCD information, the content identifier and the
        # CMCD keys are declared there). The manifest comes from the Application Provider and the AS hosts it: the Service Description is served unchanged, twice (cache)
        svc, _ = self.service('manifest', config_entry('object'))
        for _ in range(2):
            status, fields, body = self.m4d(svc, 'manifest.mpd')
            self.assertEqual((status, fields['content-type'], body), (200, 'application/dash+xml', MPD))


if __name__ == '__main__':
    unittest.main()
