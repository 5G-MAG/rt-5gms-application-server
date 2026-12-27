# Tests of the metrics reports of the AS at reference point M3d: where they go, with what media type, and the JSON envelope (TS 26.512 V19.3.0 clauses 4.5.9 and 11.4; TS 26.510
# V19.2.0 clauses 5.3.5.2 and 9.5 and the OpenAPI file TS26510_Maf_SessionHandling_MetricsReporting.yaml). Two kinds of test: the reporter of the AS driven with the requests of M4d
# clients and a clock of the test, against a mock AF that records the HTTP requests it gets; and the whole AS (OpenResty, the samples socket, the reporter) with a mock AF that
# listens on a port. The reports are checked against the pinned OpenAPI files. Each test carries the identifiers of the requirement rows that it proves.
# License: 5G-MAG Public License (v1.0)
import functools
import http.server
import json
import os
import re
import shutil
import tempfile
import threading
import time
import unittest

import yaml

from tests.unit.as_rig import RealAS
from tests.unit.test_m3d import TERM, config_entry, sai
from tests.unit.test_rows_metrics import Reporter, seconds

SPECS = os.path.expanduser('~/.local/share/standards/3gpp/Rel-19')
SCHEMA_DIRS = [SPECS + '/TS_26.510/19.2.0', SPECS + '/TS_26.512/19.3.0', SPECS + '/TS_29.571/19.8.0']
REPORT_YAML = 'TS26510_Maf_SessionHandling_MetricsReporting.yaml'
DATE_TIME = re.compile(r'^[0-9]{4}-[0-9]{2}-[0-9]{2}[Tt][0-9]{2}:[0-9]{2}:[0-9]{2}(\.[0-9]+)?([Zz]|[+-][0-9]{2}:[0-9]{2})$')
UUID_1 = '6e2fb550-c457-11e9-bb97-0800200c9a66'
UUID_2 = '8d3a1f20-c457-11e9-bb97-0800200c9a67'
# the OpenAPI file names provisioingSessionId in the required list of MetricsSession, the table 9.5.3.2-2 and the properties name provisioningSessionId
YAML_TYPOS = {'provisioingSessionId': 'provisioningSessionId'}


@functools.lru_cache(maxsize=None)
def load_yaml(name):
    for directory in SCHEMA_DIRS:
        path = os.path.join(directory, name)
        if os.path.exists(path):
            with open(path) as fh:
                return yaml.safe_load(fh)
    raise FileNotFoundError(name)


def resolve(ref, document):
    '''(the schema that the reference names, the document that it is in)'''
    name, _, pointer = ref.partition('#')
    if name:
        document = load_yaml(name)
    target = document
    for part in pointer.strip('/').split('/'):
        target = target[part]
    return target, document


def errors_of(schema, value, document, where='$'):
    '''The way in which the value does not conform to the OpenAPI schema (the part of JSON Schema that the pinned files use); an empty list when it does'''
    if '$ref' in schema:
        target, document = resolve(schema['$ref'], document)
        return errors_of(target, value, document, where)
    found = []
    for sub in schema.get('allOf', []):
        found += errors_of(sub, value, document, where)
    if 'anyOf' in schema and not any(not errors_of(sub, value, document, where) for sub in schema['anyOf']):
        found.append('%s: none of the alternatives of anyOf' % where)
    kind = schema.get('type')
    if kind == 'object' or 'required' in schema:
        if not isinstance(value, dict):
            return found + ['%s: not an object' % where]
        for name in schema.get('required', []):
            if YAML_TYPOS.get(name, name) not in value:
                found.append('%s: %s missing' % (where, name))
        for name, sub in schema.get('properties', {}).items():
            if name in value:
                found += errors_of(sub, value[name], document, '%s.%s' % (where, name))
    if kind == 'array':
        if not isinstance(value, list):
            return found + ['%s: not an array' % where]
        if len(value) < schema.get('minItems', 0):
            found.append('%s: fewer than %d items' % (where, schema['minItems']))
        for index, item in enumerate(value):
            found += errors_of(schema.get('items', {}), item, document, '%s[%d]' % (where, index))
    elif kind == 'string':
        if not isinstance(value, str):
            return found + ['%s: not a string' % where]
        if schema.get('format') == 'date-time' and not DATE_TIME.match(value):
            found.append('%s: %r is no date-time of RFC 3339' % (where, value))
        if schema.get('format') == 'uri' and not re.match(r'^https?://[^\s#]+$', value):
            found.append('%s: %r is no absolute URL with scheme http or https' % (where, value))
    elif kind == 'integer':
        if not isinstance(value, int) or isinstance(value, bool):
            found.append('%s: not an integer' % where)
        elif value < schema.get('minimum', value):
            found.append('%s: below the minimum' % where)
    elif kind == 'number':
        if not isinstance(value, (int, float)) or isinstance(value, bool):
            found.append('%s: not a number' % where)
    elif kind == 'boolean':
        if not isinstance(value, bool):
            found.append('%s: not a boolean' % where)
    if 'enum' in schema and value not in schema['enum']:
        found.append('%s: %r not in the enumeration' % (where, value))
    return found


def report_operation():
    document = load_yaml(REPORT_YAML)
    (path, item), = document['paths'].items()
    return document, path, item['post']


class Reports(Reporter):
    def test_280c20330665_080560fa0cee_a_report_is_posted_below_the_address_of_one_of_the_media_af_instances_of_the_configuration(self):
        # TS 26.510 clause 5.3.5.2: the report goes to one of the Media AF instances listed in the configuration of the Service Access Information that was retrieved
        # before, with the POST method and the address of the chosen Media AF in the request URL
        addresses = ['http://af1.example:7001/3gpp-maf-session-handling/v1/', 'http://af2.example:7002/3gpp-maf-session-handling/v1']
        reporter = self.reporter(config_entry('object', serverAddresses=addresses))
        self.request(reporter, 0, sid='a')
        self.random[0] = 0.0
        self.flush(reporter, 100)
        self.random[0] = 0.7
        self.request(reporter, 200, sid='c')
        self.flush(reporter, 300)
        get, = [r for r in self.af.requests if r.method == 'GET']
        self.assertEqual(str(get.url), 'http://af.example:7777/3gpp-maf-session-handling/v1/service-access-information/ext-1')
        self.assertEqual([(r.method, str(r.url)) for r in self.af.reports()],
                         [('POST', 'http://af1.example:7001/3gpp-maf-session-handling/v1/provisioning-sessions/ps-1/metrics-reporting/mrc-object'),
                          ('POST', 'http://af2.example:7002/3gpp-maf-session-handling/v1/provisioning-sessions/ps-1/metrics-reporting/mrc-object')])

    def test_48525913b52a_each_configuration_is_reported_according_to_its_own_scheme(self):
        # TS 26.512 clause 11.2: reports follow the scheme of each client metrics reporting configuration of the Service Access Information
        reporter = self.reporter(config_entry('object'), config_entry('request'), config_entry('status'))
        self.request(reporter, 0, **{'CMCD-Session': 'sid="s1"', 'CMCD-Object': 'br=3200,ot=v', 'CMCD-Request': 'mtp=100,bl=7', 'CMCD-Status': 'rtp=900,bs'})
        self.flush(reporter, 100)
        got = {}
        for config, report in self.posted():
            data = report['sessions'][0]['samples'][0]['mediaStreamingClientData']
            got[config] = {k: v for k, v in data.items() if k != 'requestUrl'}
        self.assertEqual(got, {'mrc-object': {'cmcdObjectInfo': {'br': 3200, 'ot': 'v'}},
                               'mrc-request': {'cmcdRequestInfo': {'bl': 7, 'mtp': 100}},
                               'mrc-status': {'cmcdStatusInfo': {'bs': True, 'rtp': 900}}})

    def test_49a6d841761b_641dba06b978_the_report_is_the_json_envelope_of_the_openapi_definition(self):
        # TS 26.510 clause 9.5.3.2: the JSON-based reporting envelope; the schema of the request body of the operation in the OpenAPI file
        reporter = self.reporter(config_entry('session', metrics=[TERM + 'session']),
                                 config_entry('object'), config_entry('request'), config_entry('status'))
        self.request(reporter, 0, sid=UUID_1, **{'CMCD-Session': 'sid="%s",cid="content-1",v=1,st=v,sf=d,pr=1.5' % UUID_1, 'CMCD-Object': 'br=3200,ot=v,d=4004,tb=6400',
                                                  'CMCD-Request': 'su,mtp=100,dl=2000,bl=7,nor="seg2.m4s",nrr="0-499"', 'CMCD-Status': 'rtp=900,bs'})
        self.flush(reporter, 100)
        document, _, operation = report_operation()
        schema = operation['requestBody']['content']['application/3gpp-media-delivery-metrics-report+json']['schema']
        posted = self.posted()
        self.assertEqual(len(posted), 4)
        for config, report in posted:
            with self.subTest(config=config):
                self.assertEqual(errors_of(schema, report, document), [])

    def test_6d6027766ecc_e59eaa71dfa8_7f7fee61d1cf_the_content_type_is_the_media_type_of_the_metrics_report_envelope(self):
        # TS 26.510 clause 9.5.3.2: reports of the envelope are identified with the MIME media type application/3gpp-media-delivery-metrics-report+json
        reporter = self.reporter(config_entry('object'))
        self.request(reporter, 0)
        self.flush(reporter, 100)
        request, = self.af.reports()
        media_type = request.headers['content-type'].split(';')[0].strip()
        self.assertEqual(media_type, 'application/3gpp-media-delivery-metrics-report+json')
        self.assertIn(media_type, report_operation()[2]['requestBody']['content'])

    def test_c688987c5b97_0b7e433337db_the_session_object_carries_the_media_delivery_session_identifier(self):
        # TS 26.510 clause 9.5.3.2: sessionId, the unique identifier of the media delivery session; the CMCD key sid names it (TS 26.512 clause 10.5.1)
        reporter = self.reporter(config_entry('object'))
        self.request(reporter, 0, sid=UUID_1)
        self.request(reporter, 1, sid=UUID_2)
        self.request(reporter, 2, sid=UUID_1)
        self.flush(reporter, 100)
        got = {}
        for _, report in self.posted():
            session, = report['sessions']
            got[session['sessionId']] = (session['clientId'], session['provisioningSessionId'], len(session['samples']))
        self.assertEqual(got, {UUID_1: (UUID_1, 'ps-1', 2), UUID_2: (UUID_2, 'ps-1', 1)})

    def test_0a48a0fba06b_the_session_object_has_the_array_of_samples_and_a_session_without_samples_is_not_reported(self):
        # TS 26.510 clause 9.5.3.2: samples, an array whose members convey the metrics of the session; an empty array means that there is nothing to report. The AS
        # sends no report for what it did not sample (implementation choice, the specification allows both).
        reporter = self.reporter(config_entry('object', reportingInterval=10), config_entry('request', reportingStartOffset=100000))
        self.request(reporter, 0)
        self.request(reporter, 4)
        self.flush(reporter, 10)
        (config, report), = self.posted()
        self.assertEqual(config, 'mrc-object')
        samples = report['sessions'][0]['samples']
        self.assertIsInstance(samples, list)
        self.assertEqual([sorted(s) for s in samples], [['mediaStreamingClientData', 'sampleTimestamp']] * 2)
        # the session ends with nothing sampled since the last report, and the configuration whose offset never came has nothing at all
        self.flush(reporter, 500)
        self.assertEqual(len(self.af.reports()), 1)

    def test_12f0565ae1d5_each_sample_has_the_date_time_at_which_it_was_taken(self):
        # TS 26.510 clause 9.5.3.2: sampleTimestamp, the date and time at which the set of metrics was sampled (DateTime of TS 29.571, RFC 3339)
        reporter = self.reporter(config_entry('object'))
        self.request(reporter, 0.25)
        self.request(reporter, 7.5)
        self.flush(reporter, 100)
        (_, report), = self.posted()
        stamps = [s['sampleTimestamp'] for s in report['sessions'][0]['samples']]
        self.assertEqual(stamps, ['2023-11-14T22:13:20.250Z', '2023-11-14T22:13:27.500Z'])
        for stamp in stamps:
            self.assertRegex(stamp, DATE_TIME)


class MockAf(http.server.ThreadingHTTPServer):
    '''The AF at M3d on a port of its own: Service Access Information by external service identifier, and a record of what it gets'''
    daemon_threads = True

    def __init__(self):
        super().__init__(('127.0.0.1', 0), self.Handler)
        self.log = []
        self.sai = {}
        self.thread = threading.Thread(target=self.serve_forever, daemon=True)
        self.thread.start()

    @property
    def url(self):
        return 'http://127.0.0.1:%d' % self.server_address[1]

    class Handler(http.server.BaseHTTPRequestHandler):
        protocol_version = 'HTTP/1.1'
        API = '/3gpp-maf-session-handling/v1'

        def log_message(self, *args):
            pass

        def do_GET(self):
            self.server.log.append((time.time(), 'GET', self.path, dict(self.headers), b''))
            prefix = self.API + '/service-access-information/'
            body = self.server.sai.get(self.path[len(prefix):]) if self.path.startswith(prefix) else None
            if body is None:
                self.send_response(404)
                self.send_header('Content-Length', '0')
                self.end_headers()
                return
            content = json.dumps(body).encode()
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Cache-Control', 'max-age=5')
            self.send_header('ETag', '"v1"')
            self.send_header('Content-Length', str(len(content)))
            self.end_headers()
            self.wfile.write(content)

        def do_POST(self):
            body = self.rfile.read(int(self.headers.get('Content-Length', 0)))
            self.server.log.append((time.time(), 'POST', self.path, dict(self.headers), body))
            self.send_response(204)
            self.send_header('Content-Length', '0')
            self.end_headers()

    def waiting_for(self, method, path_start, count=1, timeout=30):
        deadline = time.time() + timeout
        while time.time() < deadline:
            found = [e for e in self.log if e[1] == method and e[2].startswith(path_start)]
            if len(found) >= count:
                return found
            time.sleep(0.1)
        return []


class WholeAS(RealAS):
    '''The AS (OpenResty, the samples socket, the reporter) with the mock AF as its M3d peer; a session is taken as ended after 2 seconds without a request'''
    @classmethod
    def setUpClass(cls):
        cls.af = MockAf()
        cls.socket_dir = tempfile.mkdtemp(prefix='m3d-')
        cls.extra_sections = '\n[5gms_as.m3d]\naf_url = %s\nsession_idle_timeout = 2\nsamples_socket = %s/cmcd.sock\n' % (cls.af.url, cls.socket_dir)
        try:
            super().setUpClass()
        except Exception:
            cls.af.shutdown()
            shutil.rmtree(cls.socket_dir, ignore_errors=True)
            raise

    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        cls.af.shutdown()
        cls.af.server_close()
        shutil.rmtree(cls.socket_dir, ignore_errors=True)

    def test_886ac48292d4_280c20330665_080560fa0cee_18f22eb2332a_49a6d841761b_641dba06b978_6d6027766ecc_e59eaa71dfa8_c688987c5b97_0b7e433337db_0a48a0fba06b_12f0565ae1d5_a_cmcd_report_reaches_the_af_from_the_whole_as(self):
        # rows 886ac48292d4 (the Service Access Information is got before the session), 280c20330665 and 080560fa0cee (POST below the address of the Media AF in the
        # configuration), 18f22eb2332a (the report at the end of the session), 49a6d841761b and 641dba06b978 (the envelope), 6d6027766ecc and e59eaa71dfa8 (its media
        # type), c688987c5b97 and 0b7e433337db (sessionId), 0a48a0fba06b (samples), 12f0565ae1d5 (sampleTimestamp)
        psid = 'ps-whole'
        self.af.sai['ext.whole'] = sai(config_entry('object', metricsReportingConfigurationId='mrc-whole',
                                                    serverAddresses=[self.af.url + '/3gpp-maf-session-handling/v1/']), psid=psid)
        svc = self.provision(external_service_id='ext.whole')
        self.assertTrue(self.af.waiting_for('GET', '/3gpp-maf-session-handling/v1/service-access-information/ext.whole'), self.server.output())
        before = time.time()
        headers = {'CMCD-Session': 'sid="%s",cid="content-1"' % UUID_1, 'CMCD-Object': 'br=2500,ot=v,d=4004'}
        self.assertEqual(self.m4d(svc, 'seg.m4s', headers=headers)[0], 200)
        last_request = time.time()
        posts = self.af.waiting_for('POST', '/3gpp-maf-session-handling/v1/provisioning-sessions/')
        self.assertTrue(posts, 'no report arrived\n' + self.server.output())
        arrived, method, path, received, body = posts[0]
        # the report comes when the session has ended (2 seconds without a request), not at once
        self.assertGreaterEqual(arrived - last_request, 1.0)
        self.assertEqual((method, path), ('POST', '/3gpp-maf-session-handling/v1/provisioning-sessions/%s/metrics-reporting/mrc-whole' % psid))
        self.assertEqual(received['Content-Type'].split(';')[0], 'application/3gpp-media-delivery-metrics-report+json')
        report = json.loads(body)
        document, _, operation = report_operation()
        schema = operation['requestBody']['content']['application/3gpp-media-delivery-metrics-report+json']['schema']
        self.assertEqual(errors_of(schema, report, document), [])
        session, = report['sessions']
        self.assertEqual((session['sessionId'], session['provisioningSessionId'], session['contentId']), (UUID_1, psid, 'content-1'))
        sample, = session['samples']
        self.assertEqual(sample['mediaStreamingClientData'], {'requestUrl': 'http://as.example.net%sseg.m4s' % svc.prefix, 'cmcdObjectInfo': {'br': 2500, 'd': 4004, 'ot': 'v'}})
        self.assertTrue(before - 1 <= seconds(sample['sampleTimestamp']) <= last_request + 1)


if __name__ == '__main__':
    unittest.main()
