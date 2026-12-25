'''Test of the processing of content by the Media AS before it is distributed at M4d (TS 26.512 V19.3.0 clause 4.2 and TS 26.501 V19.4.0 clause 5.2.5.1)'''

import asyncio
import logging
import os
import shutil
import subprocess
import unittest

import rt_5gms_as
from rt_5gms_as import contentprocessing
from rt_5gms_as.proxies.openresty import OpenRestyLocationConfig

RESTY = shutil.which('resty') or ('/usr/local/openresty/bin/resty' if os.path.exists('/usr/local/openresty/bin/resty') else None)
PROXIES = os.path.join(os.path.dirname(os.path.abspath(rt_5gms_as.__file__)), 'proxies')

LUA = '''
package.path = "%s/?.lua;" .. package.path
local m = require "contentprep"
local cfg = {replacements = {%s}%s}
print((m.process(cfg, "%s", [==[%s]==])))
'''


class FakeContext:
    def appLog(self):
        return logging.getLogger('test')

    def getConfigVar(self, section, name, default=None):
        return default


class Template(unittest.TestCase):
    def test_dd23d9163cc2_a_template_lists_the_replacements_that_are_applied_to_the_manifests(self):
        body = b'{"replacements": [{"find": "http://origin.example/", "replace": "https://cdn.example/"}, {"find": "a", "replace": ""}]}'
        self.assertEqual(contentprocessing.parse(body), {'replacements': [['http://origin.example/', 'https://cdn.example/'], ['a', '']]})
        self.assertEqual(contentprocessing.parse(b'{}'), {'replacements': []})

    def test_dd23d9163cc2_a_template_that_does_not_have_the_format_is_refused(self):
        for body in (b'not json', b'[]', b'{"other": 1}', b'{"replacements": {}}', b'{"replacements": [{"find": "", "replace": "x"}]}',
                     b'{"replacements": [{"find": "a"}]}', b'{"replacements": [{"find": "a", "replace": 1}]}',
                     b'{"replacements": [{"find": "a", "replace": "b", "x": "c"}]}', b'\xff'):
            with self.subTest(body=body):
                with self.assertRaises(contentprocessing.TemplateError):
                    contentprocessing.parse(body)

    def test_6de01c3fa108_a_template_has_the_url_of_the_license_server(self):
        self.assertEqual(contentprocessing.parse(b'{"licenseUrl": "https://license.example/acquire?a=1&b=2"}'),
                         {'replacements': [], 'licenseUrl': 'https://license.example/acquire?a=1&b=2'})
        self.assertEqual(contentprocessing.parse(b'{"licenseUrl": "http://license.example/"}')['licenseUrl'], 'http://license.example/')
        for body in (b'{"licenseUrl": 5}', b'{"licenseUrl": ""}', b'{"licenseUrl": "ftp://license.example/"}', b'{"licenseUrl": "license.example"}',
                     b'{"licenseUrl": "https://"}', b'{"licenseUrl": "https://a b.example/"}'):
            with self.subTest(body=body):
                with self.assertRaises(contentprocessing.TemplateError):
                    contentprocessing.parse(body)

    def test_dd23d9163cc2_the_media_type_of_the_format_is_found_with_parameters_and_in_any_case(self):
        self.assertTrue(contentprocessing.is_processing_type(contentprocessing.MEDIA_TYPE))
        self.assertTrue(contentprocessing.is_processing_type(contentprocessing.MEDIA_TYPE.upper() + '; charset=utf-8'))
        self.assertFalse(contentprocessing.is_processing_type('application/json'))
        self.assertFalse(contentprocessing.is_processing_type(None))


class WebProxyConfiguration(unittest.TestCase):
    def text(self, processing):
        locn = OpenRestyLocationConfig(FakeContext(), '/m4d/ps-1/', 'http://origin.example/media/', 'ps-1')
        if processing is not None:
            locn.setProcessing(processing)
        return asyncio.run(locn.config(0))

    def test_5f15cee23eec_a_location_with_a_template_processes_the_responses_that_it_serves(self):
        text = self.text({'replacements': [['a', 'b']]})
        self.assertIn('contentprep.header_filter(contentprep.cfg("ps-1:/m4d/ps-1/:processing"', text)
        self.assertIn('body_filter_by_lua_block', text)
        self.assertIn('contentprep.body_filter(', text)
        # a response of the origin is not compressed, so that the text can be read
        self.assertIn('proxy_set_header Accept-Encoding ""', text)
        self.assertIn('"replacements": [["a", "b"]]', text)

    def test_f088993381c3_the_media_is_served_after_the_processing_of_the_manifest(self):
        # the body filter gives the processed text as the response, a segment is not touched (see Replacement below): what the client gets is the processed media
        text = self.text({'replacements': [['a', 'b']]})
        self.assertLess(text.index('contentprep.header_filter('), text.index('contentprep.body_filter('))

    def test_6de01c3fa108_the_license_url_reaches_the_web_proxy(self):
        text = self.text({'replacements': [], 'licenseUrl': 'https://license.example/acquire'})
        self.assertIn('contentprep.body_filter(', text)
        self.assertIn('"licenseUrl": "https://license.example/acquire"', text)

    def test_5f15cee23eec_a_location_without_a_template_is_as_before(self):
        text = self.text(None)
        self.assertNotIn('contentprep', text)
        self.assertNotIn('body_filter_by_lua_block', text)
        self.assertNotIn('Accept-Encoding', text)


@unittest.skipIf(RESTY is None, 'the resty command of OpenResty is not available')
class Replacement(unittest.TestCase):
    def process(self, replacements, content_type, body, extra=''):
        lua = ', '.join('{"%s", "%s"}' % r for r in replacements)
        out = subprocess.run([RESTY, '-e', LUA % (PROXIES, lua, extra, content_type, body)], capture_output=True, text=True, timeout=60)
        self.assertEqual(out.returncode, 0, out.stderr)
        return out.stdout[:-1] if out.stdout.endswith('\n') else out.stdout

    def test_dd23d9163cc2_every_occurrence_is_replaced_in_the_order_of_the_template(self):
        self.assertEqual(self.process([('http://o/', 'https://c/'), ('c/a', 'c/b')], 'application/dash+xml', '<B>http://o/a</B><B>http://o/a</B>'),
                         '<B>https://c/b</B><B>https://c/b</B>')

    def test_dd23d9163cc2_the_text_is_taken_literally(self):
        self.assertEqual(self.process([('a.b%c', 'x%1')], 'application/vnd.apple.mpegurl', 'a.b%c aXb%c'), 'x%1 aXb%c')

    def test_dd23d9163cc2_only_a_manifest_is_processed(self):
        for kind in ('application/dash+xml', 'application/dash+xml; charset=utf-8', 'application/x-mpegURL', 'application/vnd.apple.mpegurl'):
            with self.subTest(kind=kind):
                self.assertEqual(self.process([('a', 'b')], kind, 'aaa'), 'bbb')
        for kind in ('video/mp4', 'video/iso.segment', 'application/octet-stream', 'text/html'):
            with self.subTest(kind=kind):
                self.assertEqual(self.process([('a', 'b')], kind, 'aaa'), 'aaa')

    def test_a06ad0e1dd13_the_ingested_manifest_is_processed_by_the_workflow_of_the_template(self):
        # the workflow of a template of media type contentprocessing.MEDIA_TYPE is its list of replacements, applied in order
        self.assertEqual(self.process([('a', 'b'), ('b', 'c')], 'application/dash+xml', '<M>a</M>'), '<M>c</M>')

    def test_6de01c3fa108_the_license_url_is_embedded_where_the_manifest_has_the_placeholder(self):
        # the URL is text of an XML document: a & of its query is written as &amp;
        license_url = ', licenseUrl = "https://license.example/acquire?a=1&b=2"'
        self.assertEqual(self.process([], 'application/dash+xml', '<Laurl>$LicenseUrl$</Laurl><Laurl>$LicenseUrl$</Laurl>', license_url),
                         '<Laurl>https://license.example/acquire?a=1&amp;b=2</Laurl><Laurl>https://license.example/acquire?a=1&amp;b=2</Laurl>')
        # a placeholder that a replacement writes is embedded too
        self.assertEqual(self.process([('KEY', '$LicenseUrl$')], 'application/dash+xml', '<L>KEY</L>', ', licenseUrl = "https://l.example/"'),
                         '<L>https://l.example/</L>')
        # no URL in the template: the placeholder stays; another manifest or another type is not an MPD
        self.assertEqual(self.process([], 'application/dash+xml', '$LicenseUrl$'), '$LicenseUrl$')
        self.assertEqual(self.process([], 'application/vnd.apple.mpegurl', '$LicenseUrl$', license_url), '$LicenseUrl$')
        self.assertEqual(self.process([], 'video/mp4', '$LicenseUrl$', license_url), '$LicenseUrl$')


if __name__ == '__main__':
    unittest.main()
