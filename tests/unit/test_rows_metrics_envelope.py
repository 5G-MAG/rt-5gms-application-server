# Tests of the metrics reports of the AS at reference point M3d, second part: what a report of CMCD information holds (TS 26.510 clauses 5.3.5 and 9.5.3.2; TS 26.512 clauses 7.8.1,
# 10.5.1, 11.4 and G.5.2.2). The reporter of the AS (the class that the AS starts) is driven with the requests of M4d clients and a clock of the test, against a mock AF that records
# the HTTP requests it gets, and the reports are checked against the pinned OpenAPI files. Each test carries the identifiers of the requirement rows that it proves.
# License: 5G-MAG Public License (v1.0)
import json
import unittest
from datetime import datetime, timezone

from tests.unit.test_m3d import CMCD, TERM, config_entry, run, sai
from tests.unit.test_rows_metrics import START, Reporter, seconds
from tests.unit.test_rows_metrics_reports import DATE_TIME, UUID_1, UUID_2, errors_of, report_operation

MEDIA_TYPE = 'application/3gpp-media-delivery-metrics-report+json'
CLASS_PROPERTY = {'session': 'cmcdSessionInfo', 'object': 'cmcdObjectInfo', 'request': 'cmcdRequestInfo', 'status': 'cmcdStatusInfo'}
FULL = {'CMCD-Session': 'sid="s1",cid="c1",v=1,st=v,sf=d,pr=1.5', 'CMCD-Object': 'br=3200,ot=v,d=4004,tb=6400',
        'CMCD-Request': 'su,mtp=100,dl=2000,bl=7,nor="seg2.m4s",nrr="0-499"', 'CMCD-Status': 'rtp=900,bs'}


def report_schema():
    document, _, operation = report_operation()
    return operation['requestBody']['content'][MEDIA_TYPE]['schema'], document


def schema_errors(report):
    '''The way in which the report does not conform to the schema that the OpenAPI file gives the media type of the metrics report envelope'''
    schema, document = report_schema()
    return errors_of(schema, report, document)


class Envelope(Reporter):
    def reporter_of(self, psid, *entries):
        '''The reporter when the Service Access Information of the configuration names the Provisioning Session psid'''
        from rt_5gms_as import m3d
        self.af.sai_body = sai(*entries, psid=psid)
        client = m3d.AfClient('http://af.example:7777', transport=self.af.transport(), clock=self.clock)
        reporter = m3d.MetricsReporter(self.ctx, client, clock=self.clock, rng=lambda: self.random[0])
        run(reporter.refresh_due())
        return reporter

    def reports(self):
        return [report for _, report in self.posted()]

    def test_2b4d5f130bc4_the_sessions_array_has_one_member_for_each_media_delivery_session_with_the_metrics_of_that_session_only(self):
        # TS 26.510 clause 9.5.3.2, table 9.5.3.2-1: sessions, an array whose members convey metrics for one media delivery session each (cardinality 1..1)
        reporter = self.reporter(config_entry('object'))
        self.request(reporter, 0, sid=UUID_1, url='http://as.example/m4d/ps/a1.m4s')
        self.request(reporter, 2, sid=UUID_2, url='http://as.example/m4d/ps/b1.m4s')
        self.request(reporter, 3, sid=UUID_1, url='http://as.example/m4d/ps/a2.m4s')
        self.flush(reporter, 100)
        members = []
        for report in self.reports():
            self.assertEqual(schema_errors(report), [])
            self.assertIsInstance(report['sessions'], list)
            members += report['sessions']
        # one member for each session, with the samples of that session and no other
        got = {m['sessionId']: [s['mediaStreamingClientData']['requestUrl'].rsplit('/', 1)[1] for s in m['samples']] for m in members}
        self.assertEqual(len(members), 2)
        self.assertEqual(got, {UUID_1: ['a1.m4s', 'a2.m4s'], UUID_2: ['b1.m4s']})
        # the OpenAPI file requires the array: a report without it does not conform
        self.assertIn('$: sessions missing', schema_errors({'reportTimestamp': '2023-11-14T22:13:20.000Z'}))

    def test_3eb237821376_each_session_object_has_a_reporting_client_identifier_that_is_stable_and_differs_between_clients(self):
        # TS 26.510 clause 5.3.5.2: the reporting client identifier is a GPSI if it is available to the metrics reporting entity, otherwise a stable and globally unique string.
        # The AS has no GPSI of the UE; the CMCD key sid is what it knows of the client, so it is the identifier (implementation choice, the specification is silent about it)
        reporter = self.reporter(config_entry('object', reportingInterval=10))
        self.request(reporter, 0, sid=UUID_1)
        self.request(reporter, 1, sid=UUID_2)
        self.request(reporter, 5, sid=UUID_1)
        self.flush(reporter, 10)
        self.request(reporter, 12, sid=UUID_1)
        self.flush(reporter, 200)
        found = {}
        for report in self.reports():
            self.assertEqual(schema_errors(report), [])
            for session in report['sessions']:
                self.assertIsInstance(session['clientId'], str)
                self.assertNotEqual(session['clientId'], '')
                found.setdefault(session['sessionId'], []).append(session['clientId'])
        # two reports of the one client (at the interval and at the end of its session) give one value, and the other client has another one
        self.assertEqual(found[UUID_1], [UUID_1, UUID_1])
        self.assertEqual(found[UUID_2], [UUID_2])

    def test_57980e7f54f8_each_session_object_has_the_identifier_of_the_provisioning_session_of_the_service_access_information(self):
        # TS 26.510 clause 9.5.3.2, table 9.5.3.2-2: provisioningSessionId, which uniquely identifies the parent Provisioning Session (the one of the Service Access Information)
        reporter = self.reporter_of('ps-of-this-service', config_entry('object'))
        self.request(reporter, 0)
        self.flush(reporter, 100)
        (config, report), = self.posted()
        session, = report['sessions']
        self.assertEqual(session['provisioningSessionId'], 'ps-of-this-service')
        self.assertEqual(schema_errors(report), [])
        # the report is also posted below that Provisioning Session
        self.assertTrue(str(self.af.reports()[0].url).endswith('/provisioning-sessions/ps-of-this-service/metrics-reporting/mrc-object'))

    def test_a098d47d0549_the_version_parameter_of_the_media_type_of_a_report_is_rel19(self):
        # TS 26.510 clause 9.5.3.2: the version parameter of the MIME media type shall be set to the value "Rel19"
        reporter = self.reporter(config_entry('object'), config_entry('request'))
        self.request(reporter, 0)
        self.flush(reporter, 100)
        requests = self.af.reports()
        self.assertEqual(len(requests), 2)
        for request in requests:
            media_type, *parameters = [part.strip() for part in request.headers['content-type'].split(';')]
            self.assertEqual(media_type, MEDIA_TYPE)
            self.assertEqual(parameters, ['version=Rel19'])

    def test_bf2aef95a827_the_content_identifier_is_reported_when_it_is_known(self):
        # TS 26.510 clause 9.5.3.2: contentId (0..1), the content currently being consumed in the media delivery session, if known; the CMCD key cid is where the AS knows it from
        reporter = self.reporter(config_entry('object'))
        self.request(reporter, 0, sid=UUID_1, **{'CMCD-Session': 'sid="%s",cid="movie-42"' % UUID_1, 'CMCD-Object': 'br=3200'})
        # a later request of the session without cid does not make the content unknown
        self.request(reporter, 3, sid=UUID_1, **{'CMCD-Session': 'sid="%s"' % UUID_1, 'CMCD-Object': 'br=2000'})
        # a session whose requests never carried cid has no contentId at all
        self.request(reporter, 4, sid=UUID_2, **{'CMCD-Session': 'sid="%s"' % UUID_2, 'CMCD-Object': 'br=1000'})
        self.flush(reporter, 100)
        got = {}
        for report in self.reports():
            self.assertEqual(schema_errors(report), [])
            for session in report['sessions']:
                got[session['sessionId']] = session.get('contentId', 'none')
        self.assertEqual(got, {UUID_1: 'movie-42', UUID_2: 'none'})

    def test_df3224c5aa64_every_sample_has_the_media_streaming_client_data_and_nothing_is_sampled_without_it(self):
        # TS 26.510 clause 9.5.3.2: at least one of the following properties shall be present in a MetricsSample object: mediaStreamingClientData
        reporter = self.reporter(config_entry('object'), config_entry('request'))
        self.request(reporter, 0, **FULL)
        # a request that has no key of the class of a configuration gives no sample for it (a sample without the data would not conform)
        self.request(reporter, 1, **{'CMCD-Session': 'sid="s1"', 'CMCD-Request': 'mtp=50'})
        self.request(reporter, 2, **{'CMCD-Session': 'sid="s1"'})
        self.flush(reporter, 100)
        got = {}
        for config, report in self.posted():
            self.assertEqual(schema_errors(report), [])
            samples = report['sessions'][0]['samples']
            for sample in samples:
                self.assertIn('mediaStreamingClientData', sample)
            got[config] = len(samples)
        self.assertEqual(got, {'mrc-object': 1, 'mrc-request': 2})

    def test_fd26878667ea_the_report_has_the_date_and_time_at_which_it_was_compiled(self):
        # TS 26.510 clause 9.5.3.2: reportTimestamp, the date and time at which this metrics report was compiled by the metrics reporting entity (DateTime of TS 29.571)
        reporter = self.reporter(config_entry('object', reportingInterval=10))
        self.request(reporter, 0)
        self.request(reporter, 4)
        self.flush(reporter, 10.25)
        self.request(reporter, 14)
        self.flush(reporter, 300.5)
        first, last = self.reports()
        for report, compiled, taken in ((first, 10.25, [0, 4]), (last, 300.5, [14])):
            self.assertRegex(report['reportTimestamp'], DATE_TIME)
            self.assertEqual(schema_errors(report), [])
            # the time of the compilation (the report is not stamped with the time of one of its samples)
            self.assertEqual(round(seconds(report['reportTimestamp']) - START, 3), compiled)
            self.assertEqual(self.times(report), taken)
        self.assertIn('$: reportTimestamp missing', schema_errors({'sessions': []}))

    def test_4c8ed66a3b0f_the_client_data_of_a_sample_names_the_request_and_has_the_cmcd_information_of_the_configuration(self):
        # TS 26.510 clause 9.5.3.2 and TS 26.512 clause 11.4.3.3.1: mediaStreamingClientData of type MediaStreamingClientData, with the client request URL to which the sample
        # pertains and the CMCD information
        reporter = self.reporter(config_entry('session', metrics=[TERM + 'session'], metricsReportingConfigurationId='by-session'),
                                 config_entry('request', metricsReportingConfigurationId='by-request'))
        url = 'http://as.example.net/m4d/ps/video/seg-7.m4s?token=abc'
        self.request(reporter, 0, url=url, **FULL)
        self.flush(reporter, 100)
        got = {}
        for config, report in self.posted():
            self.assertEqual(schema_errors(report), [])
            sample, = report['sessions'][0]['samples']
            data = sample['mediaStreamingClientData']
            self.assertEqual(data['requestUrl'], url)
            got[config] = sorted(k for k in data if k != 'requestUrl')
        self.assertEqual(got, {'by-session': ['cmcdSessionInfo'], 'by-request': ['cmcdRequestInfo']})


class FinalReport(Reporter):
    def reports(self):
        return [report for _, report in self.posted()]

    def test_fc67f3f92841_the_final_report_needs_no_signal_it_is_submitted_when_the_reporting_interval_timer_expires(self):
        # TS 26.501 clause 5.5.5: there is no explicit signal to instruct the AS to submit a final metrics report; instead, the final metrics report is submitted as a result of the
        # reporting interval timer expiring. The AS gets no signal that a media delivery session ends, so it reports with the timer and, when a session has been idle, at its end
        reporter = self.reporter(config_entry('object', reportingInterval=10))
        for step in (0, 3, 8):
            self.request(reporter, step)
        self.flush(reporter, 9)
        self.assertEqual(self.af.reports(), [])
        self.flush(reporter, 10)
        for step in (12, 17):
            self.request(reporter, step)
        self.flush(reporter, 19)
        self.assertEqual([self.times(report) for report in self.reports()], [[0, 3, 8]])
        self.flush(reporter, 20)
        self.assertEqual([self.times(report) for report in self.reports()], [[0, 3, 8], [12, 17]])
        # the timer starts again at each report and a report is not repeated; nothing is left for the end of the session
        self.flush(reporter, 200)
        self.assertEqual(len(self.af.reports()), 2)


class Schemes(Reporter):
    def classes_reported(self, *entries, **headers):
        self.af.requests.clear()
        reporter = self.reporter(*entries)
        self.request(reporter, 0, **(headers or FULL))
        self.flush(reporter, 100)
        got = {}
        for config, report in self.posted():
            self.assertEqual(schema_errors(report), [])
            sample, = report['sessions'][0]['samples']
            got[config] = sorted(k for k in sample['mediaStreamingClientData'] if k != 'requestUrl')
        return got

    def test_5ba41dffc915_the_report_of_a_metrics_scheme_has_the_class_of_cmcd_information_that_the_scheme_names(self):
        # TS 26.512 clause 7.8.1, table 7.8.1-1: the four schemes (session, object, request and status information) and TS 26.512 clause 11.4.1: reports containing the
        # corresponding class(es) of CMCD information
        got = self.classes_reported(*[config_entry(name) for name in CLASS_PROPERTY])
        self.assertEqual(got, {'mrc-' + name: [prop] for name, prop in CLASS_PROPERTY.items()})
        # a metrics scheme that is not one of the table is not reported by the AS
        self.assertEqual(self.classes_reported(config_entry('object', scheme='urn:3gpp:5gms:metrics:common-media-client-data:other', metricsReportingConfigurationId='other')), {})

    def test_2f56b58d1d6c_a_report_of_cmcd_information_is_of_the_envelope_with_at_least_one_of_the_four_cmcd_objects_in_each_client_data(self):
        # TS 26.512 clause 11.4.3.3.2: the syntax and MIME media type of metrics reports conveying CMCD information shall comply with clause 11.4.3.3.1, and at least one of
        # cmcdSessionInfo, cmcdObjectInfo, cmcdRequestInfo, cmcdStatusInfo shall be populated in the ClientData object
        reporter = self.reporter(*[config_entry(name) for name in CLASS_PROPERTY])
        self.request(reporter, 0, **FULL)
        # keys that no configuration is interested in, and a request with nothing of CMCD that the AS takes, give no sample
        self.request(reporter, 1, **{'CMCD-Session': 'sid="s1"', 'CMCD-Object': 'zz=3'})
        self.request(reporter, 2, **{'CMCD-Request': 'mtp=100'})
        self.flush(reporter, 100)
        requests = self.af.reports()
        self.assertEqual(len(requests), 4)
        for request in requests:
            self.assertEqual(request.headers['content-type'].split(';')[0], MEDIA_TYPE)
            report = json.loads(request.content)
            self.assertEqual(schema_errors(report), [])
            for sample in report['sessions'][0]['samples']:
                data = sample['mediaStreamingClientData']
                self.assertTrue(set(CLASS_PROPERTY.values()) & set(data), data)
        # the samples that were taken: all four at the first request, and the class of the session at the second one (sid is the key that the session class always has)
        self.assertEqual({c: len(r['sessions'][0]['samples']) for c, r in self.posted()}, {'mrc-session': 2, 'mrc-object': 1, 'mrc-request': 1, 'mrc-status': 1})

    def test_ebe6a0e51051_cmcd_information_is_reported_when_a_cmcd_scheme_is_in_the_service_access_information_with_the_api_and_the_format_of_the_clauses(self):
        # TS 26.512 clause 7.8.1: any of the CMCD metrics schemes may be provisioned; clause 11.4.1: the API of clause 9.5 of TS 26.510 (a POST of the report to the
        # metrics-reporting resource) and the report format of clause 11.4.3.3 are used when a client metrics reporting configuration indicates one of them
        other = config_entry('object', scheme='urn:3GPP:ns:PSS:DASH:QM10', metricsReportingConfigurationId='qoe')
        reporter = self.reporter(other)
        self.request(reporter, 0)
        self.flush(reporter, 100)
        self.assertEqual(self.af.reports(), [])
        reporter = self.reporter(other, config_entry('request'))
        self.request(reporter, 200, sid='s2')
        self.flush(reporter, 400)
        (request,) = self.af.reports()
        self.assertEqual((request.method, request.url.path), ('POST', '/3gpp-maf-session-handling/v1/provisioning-sessions/ps-1/metrics-reporting/mrc-request'))
        self.assertEqual(request.headers['content-type'].split(';')[0], MEDIA_TYPE)
        report = json.loads(request.content)
        self.assertEqual(schema_errors(report), [])
        self.assertEqual(report['sessions'][0]['samples'][0]['mediaStreamingClientData']['cmcdRequestInfo'], {'mtp': 100})

    def test_e76225f3ade5_a_report_is_submitted_only_if_metrics_reporting_is_applied_for_the_media_streaming_session(self):
        # TS 26.512 clause 11.4.1 and TS 26.510 clause 5.3.5.1: the metrics reporting function submits reports (including CMCD reporting) to the AF if metrics reporting is
        # applied for the session: the configuration is in the Service Access Information, the percentage of sessions has chosen the session, and the window is open
        reporter = self.reporter()
        self.request(reporter, 0)
        self.flush(reporter, 100)
        self.assertEqual(self.af.reports(), [])
        self.random[0] = 0.9
        reporter = self.reporter(config_entry('object', samplePercentage=50.0))
        self.request(reporter, 200, sid='not-chosen')
        self.flush(reporter, 400)
        self.assertEqual(self.af.reports(), [])
        self.random[0] = 0.1
        self.request(reporter, 500, sid='chosen')
        self.flush(reporter, 700)
        (request,) = self.af.reports()
        self.assertEqual(request.method, 'POST')
        self.assertEqual(json.loads(request.content)['sessions'][0]['sessionId'], 'chosen')

    def test_540c0603bb8a_whether_and_how_to_send_reports_follows_the_procedures_of_the_metrics_reporting_clause(self):
        # TS 26.510 clause 5.3.5.1 (the procedures that TS 26.512 clause 11.4 names for the AS): whether (the percentage of sessions), when (the offset, the duration and
        # the interval, the interval timer starting again at each report and a report at the end of the session) and where (one of the Media AF addresses)
        entry = config_entry('object', reportingInterval=20, reportingStartOffset=10, reportingDuration=40, samplePercentage=50.0,
                             serverAddresses=['http://af2.example:7002/3gpp-maf-session-handling/v1'])
        self.random[0] = 0.4
        reporter = self.reporter(entry)
        for step in (0, 5, 12, 25, 35, 45, 48, 52, 70):
            self.request(reporter, step)
            self.flush(reporter, step)
        self.flush(reporter, 500)
        posted = self.af.reports()
        self.assertEqual([str(r.url).split('/provisioning-sessions/')[0] for r in posted], ['http://af2.example:7002/3gpp-maf-session-handling/v1'] * 3)
        self.assertEqual([self.times(json.loads(r.content)) for r in posted], [[12, 25], [35, 45], [48]])


class ContentIdentifier(Reporter):
    def test_e972a4923a53_the_content_identifier_that_the_player_declares_in_the_cmcd_key_cid_is_the_one_that_is_reported(self):
        # TS 26.512 clause G.5.2.2: the ability to declare a content identifier for client data reporting by populating the CMCD cid key; the AS reports it as contentId
        reporter = self.reporter(config_entry('session'))
        self.request(reporter, 0, **{'CMCD-Session': 'sid="s1",cid="urn:example:asset:7"'})
        self.request(reporter, 2, **{'CMCD-Session': 'sid="s1",cid="urn:example:asset:7"'})
        self.flush(reporter, 100)
        (_, report), = self.posted()
        session, = report['sessions']
        self.assertEqual(session['contentId'], 'urn:example:asset:7')
        for sample in session['samples']:
            self.assertEqual(sample['mediaStreamingClientData']['cmcdSessionInfo'], {'cid': 'urn:example:asset:7', 'sid': 's1'})
        self.assertEqual(schema_errors(report), [])

    def test_f7bfe1438601_the_as_takes_cmcd_information_from_the_request_headers_or_the_query_argument_and_needs_the_key_sid(self):
        # TS 26.512 clause G.5.2.2 and clause 10.5.1: the AS supports CMCD client data reporting; the Media Player supports at least the sid key and reports it in the sessionId
        # of the session. A request that carries no sid cannot be told apart from the media delivery session of a client, so it is not reported
        reporter = self.reporter(config_entry('object'))
        url = 'http://as.example/m4d/ps/seg.m4s'
        self.at(0)
        reporter.add_sample('chc-1', url, None, {'CMCD-Session': 'sid="from-header"', 'CMCD-Object': 'br=100'})
        self.at(1)
        reporter.add_sample('chc-1', url, 'x=1&CMCD=br%3D200%2Csid%3D%22from-query%22', {})
        self.at(2)
        reporter.add_sample('chc-1', url, None, {'CMCD-Object': 'br=300'})
        self.flush(reporter, 100)
        got = {}
        for _, report in self.posted():
            session, = report['sessions']
            got[session['sessionId']] = [s['mediaStreamingClientData']['cmcdObjectInfo'] for s in session['samples']]
        self.assertEqual(got, {'from-header': [{'br': 100}], 'from-query': [{'br': 200}]})

    def test_c4010581f81c_the_requests_that_are_reported_are_restricted_to_the_service_locations_and_object_types_that_the_configuration_names(self):
        # TS 26.512 clause G.5.2.2: the ability to restrict the requests that include CMCD information to specific Service Locations, Adaptation Sets and/or media object types.
        # The AS restricts what it reports with the urlFilters of the configuration (implementation choice: the specification does not say how the AS is told, see TS 26.510 clause 8.11.3.1)
        reporter = self.reporter(config_entry('object', urlFilters=[r'^http://as\.example/m4d/live/.*\.m4s$']))
        for number, url in enumerate(('http://as.example/m4d/live/video/seg1.m4s', 'http://as.example/m4d/live/manifest.mpd', 'http://as.example/m4d/vod/video/seg1.m4s',
                                      'http://as.example/m4d/live/audio/seg2.m4s')):
            self.request(reporter, number, url=url)
        self.flush(reporter, 100)
        (_, report), = self.posted()
        got = [s['mediaStreamingClientData']['requestUrl'] for s in report['sessions'][0]['samples']]
        self.assertEqual(got, ['http://as.example/m4d/live/video/seg1.m4s', 'http://as.example/m4d/live/audio/seg2.m4s'])
        # without urlFilters every request is reported, and a request without CMCD information is never reported
        reporter = self.reporter(config_entry('object'))
        self.request(reporter, 200, sid='s2', url='http://as.example/m4d/live/manifest.mpd')
        self.at(201)
        reporter.add_sample('chc-1', 'http://as.example/m4d/live/nocmcd.m4s', None, {'Accept': '*/*'})
        self.flush(reporter, 400)
        self.assertEqual([len(r['sessions'][0]['samples']) for _, r in self.posted()[1:]], [1])


if __name__ == '__main__':
    unittest.main()
