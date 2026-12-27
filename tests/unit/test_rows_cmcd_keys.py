# Tests of the keys of the CMCD information that the AS reports at reference point M3d (the tables 11.4.3.3.1-1 and 11.4.3.3.2-1 to 11.4.3.3.2-7 of TS 26.512 and the data types
# of TS26512_ClientData.yaml): for each key, the value that has the type of its table is reported in the object of its class with that type, and a value that has not is left out.
# The reporter of the AS (the class that the AS starts) is driven with the CMCD request headers of a client, a clock of the test and a mock AF, and every report is validated
# against the pinned OpenAPI file. Each test carries the identifier of the requirement row that it proves.
# License: 5G-MAG Public License (v1.0)
import unittest

from tests.unit.test_m3d import TERM, config_entry
from tests.unit.test_rows_metrics import Reporter
from tests.unit.test_rows_metrics_envelope import CLASS_PROPERTY, FULL, schema_errors
from tests.unit.test_rows_metrics_reports import load_yaml

HEADER = {'session': 'CMCD-Session', 'object': 'CMCD-Object', 'request': 'CMCD-Request', 'status': 'CMCD-Status'}
# a key of the class that has a value in each request, so that there is an object to look at when the key under test has none; and one more for the key that is this one
COMPANION = {'session': (), 'object': ('br=1', 'd=1'), 'request': ('mtp=1', 'bl=1'), 'status': ('rtp=1', 'bs')}


def enumeration(name):
    '''The values of an enumeration of the pinned OpenAPI file of the client data'''
    return load_yaml('TS26512_ClientData.yaml')['components']['schemas'][name]['enum']


class KeyChecks(Reporter):
    def infos(self, cls, key, texts):
        '''For each text (the key with a value; None: the key is not sent) one request of its own media delivery session: the keys of the object of class cls in the report of that session
        without the companion key, None where nothing was reported. Every report is checked against the OpenAPI file.'''
        self.af.requests.clear()
        reporter = self.reporter(config_entry(cls))
        companion = [c for c in COMPANION[cls] if c.split('=')[0] != key][:1]
        for number, text in enumerate(texts):
            pairs = ([text] if text is not None else []) + companion
            if cls == 'session':
                headers = {'CMCD-Session': ','.join(['sid="k%d"' % number] + pairs)}
            else:
                headers = {'CMCD-Session': 'sid="k%d"' % number, HEADER[cls]: ','.join(pairs)}
            self.request(reporter, number, **headers)
        self.flush(reporter, 1000)
        found = {}
        for _, report in self.posted():
            self.assertEqual(schema_errors(report), [])
            session, = report['sessions']
            sample, = session['samples']
            data = sample['mediaStreamingClientData']
            self.assertEqual(sorted(k for k in data if k != 'requestUrl'), [CLASS_PROPERTY[cls]])
            info = dict(data[CLASS_PROPERTY[cls]])
            for pair in companion:
                self.assertIn(pair.split('=')[0], info)
                del info[pair.split('=')[0]]
            found[session['sessionId']] = info
        return [found.get('k%d' % number) for number in range(len(texts))]

    def check(self, cls, key, good, bad):
        '''good: (the text of the key and value, the value in the report) pairs; bad: texts that are not a value of the type of the key'''
        found = self.infos(cls, key, [text for text, _ in good] + list(bad) + [None])
        for (text, expected), info in zip(good, found):
            with self.subTest(good=text):
                self.assertEqual(info.get(key), expected)
                self.assertIs(type(info[key]), type(expected))
        for text, info in zip(bad, found[len(good):]):
            with self.subTest(bad=text):
                self.assertNotIn(key, info or {})
        with self.subTest('not sent'):
            self.assertNotIn(key, found[-1] or {})

    def check_integer(self, cls, key):
        self.check(cls, key, [('%s=4004' % key, 4004), ('%s=0' % key, 0)], ['%s="4004"' % key, '%s=4.5' % key, '%s=abc' % key, '%s=?1' % key, '%s=' % key])

    def check_boolean(self, cls, key):
        # a Boolean of RFC 8941 is true as a bare key or as ?1 and false as ?0; a String that says so is no Boolean
        self.check(cls, key, [(key, True), ('%s=?1' % key, True), ('%s=?0' % key, False)], ['%s=1' % key, '%s=true' % key, '%s="?1"' % key, '%s="?0"' % key])

    def check_enumeration(self, cls, key, name, wrong):
        values = enumeration(name)
        self.check(cls, key, [('%s=%s' % (key, value), value) for value in values], ['%s=%s' % (key, value) for value in wrong] + ['%s="%s"' % (key, values[0]), '%s=%s' % (key, values[0].upper())])


class Keys(KeyChecks):
    # CMCD session information (table 11.4.3.3.2-1)
    def test_f4a4dcd6b8a3_v_the_cmcd_version_is_reported_as_an_integer_of_one_or_more(self):
        self.check('session', 'v', [('v=1', 1), ('v=2', 2)], ['v=0', 'v=-1', 'v="1"', 'v=1.5', 'v=one'])

    def test_216fa7950f78_sid_is_the_media_delivery_session_identifier_and_a_request_without_it_is_not_reported(self):
        for sid in ('6e2fb550-c457-11e9-bb97-0800200c9a66', 'session 1', 'a,b'):
            with self.subTest(sid=sid):
                self.af.requests.clear()
                reporter = self.reporter(config_entry('session'))
                self.request(reporter, 0, **{'CMCD-Session': 'sid="%s"' % sid})
                self.flush(reporter, 100)
                (_, report), = self.posted()
                self.assertEqual(schema_errors(report), [])
                session, = report['sessions']
                self.assertEqual((session['sessionId'], session['samples'][0]['mediaStreamingClientData']['cmcdSessionInfo']), (sid, {'sid': sid}))
        # sid has cardinality 1..1 in the table: no report is made for a request that does not give it as a string
        for text in (None, 'sid=abc', 'sid=""', 'sid=5', 'sid=?1', 'cid="c1"'):
            with self.subTest(no_sid=text):
                self.af.requests.clear()
                reporter = self.reporter(config_entry('session'))
                self.request(reporter, 0, **{'CMCD-Session': text or 'v=1'})
                self.flush(reporter, 100)
                self.assertEqual(self.af.reports(), [])

    def test_eec6fe2e1fb0_cid_is_the_content_identifier_as_a_string(self):
        self.check('session', 'cid', [('cid="movie-42"', 'movie-42'), ('cid="urn:example:asset:7"', 'urn:example:asset:7')], ['cid=movie', 'cid=42', 'cid=?1', 'cid=""'])

    def test_71bfc30fc293_st_is_the_stream_type_with_the_values_of_the_enumeration(self):
        self.check_enumeration('session', 'st', 'CmcdStreamType', ['x', 'vod', 'live'])

    def test_dfa7f8188839_sf_is_the_streaming_format_with_the_values_of_the_enumeration(self):
        self.check_enumeration('session', 'sf', 'CmcdStreamingFormat', ['x', 'dash', 'hls'])

    def test_c44792a69333_pr_is_the_playback_rate_as_a_number(self):
        self.check('session', 'pr', [('pr=1.5', 1.5), ('pr=0.5', 0.5), ('pr=2', 2), ('pr=0', 0)], ['pr="1.5"', 'pr=fast', 'pr=?1', 'pr=1.5.5'])

    # CMCD object information (table 11.4.3.3.2-2)
    def test_174e0d4ac8a2_ot_is_the_object_type_with_the_values_of_the_enumeration(self):
        self.check_enumeration('object', 'ot', 'CmcdObjectType', ['x', 'video', 'vv', 'avv'])

    def test_a94d0aed517a_d_is_the_object_duration_in_milliseconds_as_an_integer(self):
        self.check_integer('object', 'd')

    def test_da0f16456fbe_br_is_the_encoded_bit_rate_in_kilobits_per_second_as_an_integer(self):
        self.check_integer('object', 'br')

    def test_9326d2fd8912_tb_is_the_top_bit_rate_in_kilobits_per_second_as_an_integer(self):
        self.check_integer('object', 'tb')

    # CMCD request information (table 11.4.3.3.2-3)
    def test_31fe8b54a7f9_mtp_is_the_measured_throughput_in_kilobits_per_second_as_an_integer(self):
        self.check_integer('request', 'mtp')

    def test_5bcb0d3f8fb6_dl_is_the_deadline_in_milliseconds_as_an_integer(self):
        self.check_integer('request', 'dl')

    def test_8cdfe5539c69_bl_is_the_buffer_length_in_milliseconds_as_an_integer(self):
        self.check_integer('request', 'bl')

    def test_0fe8b81a8b0e_nrr_is_the_next_range_request_as_a_string(self):
        self.check('request', 'nrr', [('nrr="0-499"', '0-499'), ('nrr="500-"', '500-'), ('nrr="-300"', '-300')], ['nrr=0-499', 'nrr=?1', 'nrr=""'])

    # CMCD status information (table 11.4.3.3.2-4)
    def test_09038f468274_rtp_is_the_requested_maximum_throughput_in_kilobits_per_second_as_an_integer(self):
        self.check_integer('status', 'rtp')


class Classes(Reporter):
    def sample_data(self, *entries):
        reporter = self.reporter(*entries)
        self.request(reporter, 0, **FULL)
        self.flush(reporter, 100)
        got = {}
        for config, report in self.posted():
            self.assertEqual(schema_errors(report), [])
            sample, = report['sessions'][0]['samples']
            got[config] = sample['mediaStreamingClientData']
        return got

    def one_class(self, cls, expected):
        data = self.sample_data(config_entry(cls))['mrc-' + cls]
        # the object of the class is the only one in the client data of this configuration, and its keys are in alphabetical order of key name
        self.assertEqual(sorted(k for k in data if k != 'requestUrl'), [CLASS_PROPERTY[cls]])
        info = data[CLASS_PROPERTY[cls]]
        self.assertEqual(info, expected)
        self.assertEqual(list(info), sorted(info))
        # a metrics configuration that lists some of the keys gives an object with these only
        listed = sorted(expected)[:2]
        got = self.sample_data(config_entry(cls, metrics=[TERM + '%s/%s' % (cls, key) for key in listed]))['mrc-' + cls]
        self.assertEqual(got[CLASS_PROPERTY[cls]], {key: expected[key] for key in sorted(set(listed) | ({'sid'} if cls == 'session' else set()))})

    def test_631b306746a5_the_cmcd_session_information_is_the_object_cmcdSessionInfo_of_the_client_data(self):
        # TS 26.512 table 11.4.3.3.1-1: cmcdSessionInfo of type CmcdSessionInfo, the keys of table 11.4.3.3.2-1
        self.one_class('session', {'cid': 'c1', 'pr': 1.5, 'sf': 'd', 'sid': 's1', 'st': 'v', 'v': 1})

    def test_ecb56c939a14_the_cmcd_object_information_is_the_object_cmcdObjectInfo_of_the_client_data(self):
        # TS 26.512 table 11.4.3.3.1-1: cmcdObjectInfo of type CmcdObjectInfo, the keys of table 11.4.3.3.2-2 (ot, d, br, tb)
        self.one_class('object', {'br': 3200, 'd': 4004, 'ot': 'v', 'tb': 6400})

    def test_1c433cc86ef1_the_cmcd_request_information_is_the_object_cmcdRequestInfo_of_the_client_data(self):
        # TS 26.512 table 11.4.3.3.1-1: cmcdRequestInfo of type CmcdRequestInfo, the keys of table 11.4.3.3.2-3 (su, mtp, dl, bl, nor, nrr)
        self.one_class('request', {'bl': 7, 'dl': 2000, 'mtp': 100, 'nor': 'seg2.m4s', 'nrr': '0-499', 'su': True})

    def test_de81a43cfd63_the_cmcd_status_information_is_the_object_cmcdStatusInfo_of_the_client_data(self):
        # TS 26.512 table 11.4.3.3.1-1: cmcdStatusInfo of type CmcdStatusInfo, the keys of table 11.4.3.3.2-4 (rtp, bs)
        self.one_class('status', {'bs': True, 'rtp': 900})


if __name__ == '__main__':
    unittest.main()
