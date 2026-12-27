# Tests of the metrics reporting of the AS at reference point M3d, the activation, the Service Access Information, the session end and the reporting window (TS 26.510 V19.2.0
# clauses 5.2.11.1, 5.3.5.1 and 8.11.3.1). The reporter of the AS (the class that the AS starts) is driven with the requests of M4d clients and a clock of the test, against a
# mock AF that records the HTTP requests it gets. Each test carries the identifiers of the requirement rows that it proves.
# License: 5G-MAG Public License (v1.0)
import json
import unittest
from datetime import datetime, timezone

from rt_5gms_as import m3d
from tests.unit.test_m3d import Clock, FakeAf, FakeContext, config_entry, run, sai

START = 1700000000.0


def seconds(stamp):
    return datetime.fromisoformat(stamp.replace('Z', '+00:00')).astimezone(timezone.utc).timestamp()


class Reporter(unittest.TestCase):
    '''The reporter of the AS with a mock AF; the time is the clock of the test, START plus the seconds that at() gives'''
    def setUp(self):
        self.ctx = FakeContext()
        self.clock = Clock(START)
        self.af = FakeAf()
        self.random = [0.0]

    def reporter(self, *entries, **kwargs):
        self.af.sai_body = sai(*entries)
        client = m3d.AfClient('http://af.example:7777', transport=self.af.transport(), clock=self.clock)
        reporter = m3d.MetricsReporter(self.ctx, client, clock=self.clock, rng=lambda: self.random[0], **kwargs)
        run(reporter.refresh_due())
        return reporter

    def at(self, seconds_after_start):
        self.clock.now = START + seconds_after_start

    def request(self, reporter, seconds_after_start, sid='s1', url='http://as.example/m4d/ps/seg1.m4s', **headers):
        self.at(seconds_after_start)
        reporter.add_sample('chc-1', url, None, headers or {'CMCD-Session': 'sid="%s",cid="c1"' % sid, 'CMCD-Object': 'br=3200,ot=v', 'CMCD-Request': 'mtp=100'})

    def flush(self, reporter, seconds_after_start):
        self.at(seconds_after_start)
        run(reporter.flush())

    def posted(self):
        '''(the identifier of the configuration in the URL, the report) of each report that the AF got, in order'''
        return [(r.url.path.rsplit('/', 1)[1], json.loads(r.content)) for r in self.af.reports()]

    @staticmethod
    def times(report):
        '''The seconds after the start, of each sample of the report (the first session)'''
        return [round(seconds(s['sampleTimestamp']) - START, 3) for s in report['sessions'][0]['samples']]


class SessionEnd(Reporter):
    def test_18f22eb2332a_the_samples_still_held_are_reported_when_the_media_delivery_session_ends(self):
        # TS 26.510 clause 5.3.5.1: a report is produced at the end of the media delivery session. The AS takes a session as ended when no request of it came for
        # session_idle_timeout, 60 seconds by default (implementation choice, the specification is silent about how the AS learns that a session ended).
        reporter = self.reporter(config_entry('object', reportingInterval=1000))
        self.request(reporter, 0)
        self.request(reporter, 20)
        self.flush(reporter, 79)
        self.assertEqual(self.af.reports(), [])
        self.flush(reporter, 80)
        (config, report), = self.posted()
        self.assertEqual(config, 'mrc-object')
        self.assertEqual(self.times(report), [0, 20])
        self.flush(reporter, 400)
        self.assertEqual(len(self.af.reports()), 1)

    def test_e89485f51dbe_the_interval_timers_are_disabled_at_the_end_of_the_media_delivery_session(self):
        # TS 26.510 clause 5.3.5.1: when the media delivery session ends the metrics reporting entity disables its reporting interval timer for all configurations
        reporter = self.reporter(config_entry('object', reportingInterval=10), config_entry('request', reportingInterval=30))
        self.request(reporter, 0)
        self.flush(reporter, 10)
        self.assertEqual([c for c, _ in self.posted()], ['mrc-object'])
        self.request(reporter, 11)
        self.flush(reporter, 71)
        before = len(self.af.reports())
        self.assertEqual(before, 3)
        # nothing is sent for the session after its end, on any timer
        for step in range(80, 400, 10):
            self.flush(reporter, step)
        self.assertEqual(len(self.af.reports()), before)
        # the same identifier later is a new session, whose timers start with its first request: nothing is due at once
        self.request(reporter, 1000)
        self.flush(reporter, 1005)
        self.assertEqual(len(self.af.reports()), before)
        self.flush(reporter, 1010)
        self.assertEqual(len(self.af.reports()), before + 1)


class Activation(Reporter):
    def sessions_reported(self, *draws):
        '''The identifiers of the sessions that were reported when each session had its first request with the random number of draws in 0 to 1'''
        reporter = self.reporter(config_entry('object', samplePercentage=50.0))
        for number, draw in enumerate(draws):
            self.random[0] = draw
            self.request(reporter, number, sid='s%d' % number)
        self.flush(reporter, 200)
        return sorted(s['sessionId'] for _, body in self.posted() for s in body['sessions'])

    def test_46e4ea3be39c_a_configuration_below_100_percent_is_activated_when_the_random_number_is_lower_than_the_percentage(self):
        # TS 26.510 clause 5.3.5.1: a random number uniformly distributed in 0 to 100; activated when it is of a lower value than samplePercentage
        self.assertEqual(self.sessions_reported(0.0, 0.4999, 0.5, 0.5001, 0.9999), ['s0', 's1'])

    def test_ca741d3718a1_a_configuration_of_100_percent_is_always_activated(self):
        # TS 26.510 clause 5.3.5.1: at 100 percent the procedure is activated, whatever the random number (also the end of its range)
        reporter = self.reporter(config_entry('object', samplePercentage=100.0))
        for number, draw in enumerate((0.0, 0.5, 0.99999, 1.0)):
            self.random[0] = draw
            self.request(reporter, number, sid='s%d' % number)
        self.flush(reporter, 200)
        self.assertEqual(sorted(s['sessionId'] for _, body in self.posted() for s in body['sessions']), ['s0', 's1', 's2', 's3'])


class ServiceAccessInformation(Reporter):
    def test_886ac48292d4_the_service_access_information_is_checked_before_the_first_request_of_a_session(self):
        # TS 26.510 clause 5.3.5.1: before a media delivery session is started the entity checks for configurations in the Service Access Information and, if there
        # are any, initiates the reporting for the session based on them
        reporter = self.reporter(config_entry('object'))
        request, = self.af.requests
        self.assertEqual((request.method, str(request.url)), ('GET', 'http://af.example:7777/3gpp-maf-session-handling/v1/service-access-information/ext-1'))
        self.request(reporter, 1)
        self.request(reporter, 2)
        self.assertEqual(len(self.af.requests), 1)
        self.flush(reporter, 100)
        (config, report), = self.posted()
        self.assertEqual((config, report['sessions'][0]['sessionId']), ('mrc-object', 's1'))

    def test_fbbb35cc944f_configurations_added_or_removed_during_a_session_deactivate_or_activate_the_reporting(self):
        # TS 26.510 clause 5.3.5.1: during the media delivery session the entity periodically checks whether configurations were added or removed, and
        # activates or deactivates the procedure as appropriate for the session
        reporter = self.reporter(config_entry('object', metricsReportingConfigurationId='old'))
        self.request(reporter, 0)
        self.request(reporter, 10)
        self.af.sai_body = sai(config_entry('request', metricsReportingConfigurationId='new'))
        self.af.sai_headers = {'ETag': '"v2"', 'Cache-Control': 'max-age=30'}
        # the Service Access Information is got again when its max-age has passed (30 seconds), and then it is the new one
        self.at(29)
        run(reporter.refresh_due())
        self.assertEqual(len([r for r in self.af.requests if r.method == 'GET']), 1)
        self.at(31)
        run(reporter.refresh_due())
        self.assertEqual(len([r for r in self.af.requests if r.method == 'GET']), 2)
        self.request(reporter, 35)
        self.request(reporter, 40)
        self.flush(reporter, 200)
        (config, report), = self.posted()
        self.assertEqual(config, 'new')
        self.assertEqual(self.times(report), [35, 40])

    def test_99dbca7ae586_the_decision_to_activate_is_taken_at_the_start_of_the_session_and_again_when_a_configuration_changes(self):
        # TS 26.510 clause 5.3.5.1: at the start of the session and whenever any Client Metrics Reporting Configuration changes in the related Service Access Information
        reporter = self.reporter(config_entry('object', samplePercentage=30.0, reportingInterval=10))
        self.random[0] = 0.1
        self.request(reporter, 0)
        # a new random number does not change the decision of a session that has started, nothing changed in the configuration
        self.random[0] = 0.9
        self.request(reporter, 1)
        self.flush(reporter, 10)
        (_, report), = self.posted()
        self.assertEqual(self.times(report), [0, 1])
        self.af.sai_body = sai(config_entry('object', samplePercentage=20.0, reportingInterval=10))
        self.af.sai_headers = {'ETag': '"v2"', 'Cache-Control': 'max-age=30'}
        self.at(31)
        run(reporter.refresh_due())
        # the configuration changed: decided again for the session that is open, and 0.9 is not lower than 0.2
        self.request(reporter, 32)
        self.request(reporter, 33)
        self.flush(reporter, 300)
        self.assertEqual(len(self.af.reports()), 1)


class Windows(Reporter):
    def test_14784eab4e7c_without_a_reporting_start_offset_the_reporting_starts_with_the_session(self):
        # TS 26.510 clause 8.11.3.1: if omitted, the value is assumed to be zero, i.e. reporting from the start of the media delivery session. The AF refuses a negative
        # value; the AS takes one that it should get anyway as zero (implementation choice, the specification is silent)
        for entry in ({}, {'reportingStartOffset': 0}, {'reportingStartOffset': -5}):
            with self.subTest(entry=entry):
                self.af.requests.clear()
                reporter = self.reporter(config_entry('object', **entry))
                sid = 's%d' % len(entry)
                self.request(reporter, 0, sid=sid)
                self.request(reporter, 3, sid=sid)
                self.flush(reporter, 200)
                self.assertEqual(self.times(self.posted()[-1][1]), [0, 3])

    def test_26f0950f7dc0_without_a_reporting_duration_the_reporting_goes_on_to_the_end_of_the_session(self):
        # TS 26.510 clause 8.11.3.1: if omitted, reporting continues until the end of the media delivery session
        reporter = self.reporter(config_entry('object', reportingStartOffset=5))
        for number in range(0, 20):
            self.request(reporter, number * 600)
        self.flush(reporter, 20 * 600 + 100)
        (_, report), = self.posted()
        self.assertEqual(self.times(report), [number * 600 for number in range(1, 20)])

    def test_9cffa38b6cb6_no_sample_is_taken_after_the_reporting_duration_has_passed_since_the_reporting_start_offset(self):
        # TS 26.510 clause 5.3.5.1: the periodic reports continue while the time of reportingDuration has not yet passed since reportingStartOffset
        reporter = self.reporter(config_entry('object', reportingInterval=10, reportingStartOffset=10, reportingDuration=20))
        for step in range(0, 71, 5):
            self.request(reporter, step)
            self.flush(reporter, step)
        self.flush(reporter, 400)
        posted = self.posted()
        times = [t for _, report in posted for t in self.times(report)]
        # the window of 20 seconds that starts 10 seconds after the first request; nothing later is taken or reported
        self.assertEqual(times, [10, 15, 20, 25, 30])
        self.assertEqual([self.times(report) for _, report in posted], [[10], [15, 20], [25, 30]])

    def test_cb2b2b3bd9b5_samples_start_after_the_offset_and_the_reports_follow_the_interval_that_starts_again_at_each_report(self):
        # TS 26.510 clause 5.3.5.1: periodic reports once reportingStartOffset has passed since the start of the media delivery session; the reporting interval timer
        # is reset at each report
        reporter = self.reporter(config_entry('object', reportingInterval=20, reportingStartOffset=10))
        for step in (0, 5, 12, 15, 18, 25, 31, 33, 40, 45):
            self.request(reporter, step)
            self.flush(reporter, step)
        self.assertEqual([self.times(report) for _, report in self.posted()], [[12, 15, 18, 25], [31, 33, 40, 45]])

    def test_e44af2ac14f8_the_start_offset_and_the_duration_give_the_portion_of_each_session_that_is_reported(self):
        # TS 26.510 clause 5.2.11.1: reportingStartOffset and/or reportingDuration indicate the portion of each media delivery session for which reports are submitted
        reporter = self.reporter(config_entry('object', metricsReportingConfigurationId='offset', reportingStartOffset=20),
                                 config_entry('object', metricsReportingConfigurationId='duration', reportingDuration=10),
                                 config_entry('object', metricsReportingConfigurationId='both', reportingStartOffset=20, reportingDuration=10))
        # the session starts with the first request, at 0; the later ones are away from the ends of the windows
        for step in [0] + list(range(3, 51, 5)):
            self.request(reporter, step)
        self.flush(reporter, 300)
        got = {config: self.times(report) for config, report in self.posted()}
        self.assertEqual(got, {'offset': [23, 28, 33, 38, 43, 48], 'duration': [0, 3, 8], 'both': [23, 28]})


if __name__ == '__main__':
    unittest.main()
