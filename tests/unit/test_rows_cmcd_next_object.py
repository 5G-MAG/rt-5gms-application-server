# Test of the key nor (next object request) of the CMCD request information that the AS reports at reference point M3d: its type is RelativeUri of TS 26.510, a relative
# reference as the production relative-ref of RFC 3986 clause 4.2 defines it. The report is made by the reporter of the AS from the request of a client and checked against
# the pinned OpenAPI files. The test carries the identifier of the requirement row that it proves.
# License: 5G-MAG Public License (v1.0)
import re
import unittest

from tests.unit.test_m3d import config_entry
from tests.unit.test_rows_metrics import Reporter

# RFC 3986 clause 3.3 and 4.2, written from the grammar and not from the code of the AS
_PCT = r'%[0-9A-Fa-f]{2}'
_UNRESERVED = r"A-Za-z0-9\-._~"
_SUB_DELIMS = r"!$&'()*+,;="
_SEGMENT = r'(?:[%s%s:@]|%s)*' % (_UNRESERVED, _SUB_DELIMS, _PCT)
_SEGMENT_NZ = r'(?:[%s%s:@]|%s)+' % (_UNRESERVED, _SUB_DELIMS, _PCT)
_SEGMENT_NZ_NC = r'(?:[%s%s@]|%s)+' % (_UNRESERVED, _SUB_DELIMS, _PCT)
_QUERY_OR_FRAGMENT = r'(?:[%s%s:@/?]|%s)*' % (_UNRESERVED, _SUB_DELIMS, _PCT)
RELATIVE_REF = re.compile(r'^(?://[^/?#]*(?:/%(seg)s)*|/(?:%(nz)s(?:/%(seg)s)*)?|%(nznc)s(?:/%(seg)s)*|)(?:\?%(qf)s)?(?:#%(qf)s)?$'
                          % {'seg': _SEGMENT, 'nz': _SEGMENT_NZ, 'nznc': _SEGMENT_NZ_NC, 'qf': _QUERY_OR_FRAGMENT})


class NextObjectRequest(Reporter):
    def reported(self, text):
        '''The CMCD request information in the report of the request whose CMCD request header field is text, None when nothing is reported'''
        self.af.requests.clear()
        reporter = self.reporter(config_entry('request'))
        self.request(reporter, 0, **{'CMCD-Session': 'sid="s1"', 'CMCD-Request': text})
        self.flush(reporter, 100)
        posted = self.posted()
        if not posted:
            return None
        (_, report), = posted
        sample, = report['sessions'][0]['samples']
        return sample['mediaStreamingClientData']['cmcdRequestInfo']

    def test_930e33acbee3_nor_is_reported_when_it_is_a_relative_reference_and_left_out_when_it_is_not(self):
        # TS 26.512 table 11.4.3.3.2-3: nor, the next object request, of type RelativeUri; TS 26.510 gives RelativeUri the "relative-ref" production of RFC 3986 clause 4.2 (a
        # reference that has no scheme, with a query and a fragment permitted). A value that is not one is no value of the type, so it is not put into the report
        for value in ('seg2.m4s', 'video/seg-4.m4s', '../audio/seg%203.m4s', '/m4d/ps/seg5.m4s', '//other.example/seg6.m4s', 'seg7.m4s?x=1&y=2', '?x=1', './a:b/seg8.m4s'):
            with self.subTest(good=value):
                self.assertRegex(value, RELATIVE_REF)
                self.assertEqual(self.reported('mtp=100,nor="%s"' % value), {'mtp': 100, 'nor': value})
        for value in ('http://other.example/seg9.m4s', 'https://other.example/', 'a:b/seg10.m4s', 'mailto:x@example.org', 'seg 11.m4s', 'seg%zz.m4s', 'seg"x', 'seg<12>.m4s'):
            with self.subTest(bad=value):
                self.assertNotRegex(value, RELATIVE_REF)
                # the rest of the request information is still reported
                self.assertEqual(self.reported('mtp=100,nor="%s"' % value.replace('"', '\\"')), {'mtp': 100})
        # a value that is not a string in the sense of the CMCD payload (a Token) is no value of the type either
        self.assertEqual(self.reported('mtp=100,nor=seg2.m4s'), {'mtp': 100})


if __name__ == '__main__':
    unittest.main()
