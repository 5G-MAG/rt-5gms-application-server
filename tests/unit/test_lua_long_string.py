# Tests of the JSON text that the web proxy configuration hands to its Lua blocks as a Lua long string ([==[ ... ]==]): a value of a Content Hosting
# Configuration or of a Content Preparation Template that holds the closing brackets of the long string must neither stop the configuration from being
# written nor end the long string early.
# License: 5G-MAG Public License (v1.0)
import asyncio
import base64
import hashlib
import json
import logging
import os
import re
import subprocess
import tempfile
import time
import unittest

from rt_5gms_as import contentprocessing
from rt_5gms_as.context import Context
from rt_5gms_as.openapi_5g.models.application_server_content_hosting_configuration import ApplicationServerContentHostingConfiguration as CHC
from rt_5gms_as.proxies.openresty import OpenRestyPushLocationConfig, OpenRestyWebProxy
from tests.unit.nginx_rig import CONFIG, HAVE_NGINX, OPENRESTY, Origin, Proxy, chc_dict

HOST = 'as.example.net'
CLOSING = ']==]'
LONG_STRING = re.compile(r'\[==\[(.*?)\]==\]', re.S)


def long_strings(text):
    '''The JSON documents that the configuration text hands to Lua as long strings: what Lua reads, which ends at the first closing brackets'''
    return [json.loads(match) for match in LONG_STRING.findall(text)]


class Written(object):
    '''The configuration file that the web proxy writes for Content Hosting Configurations (and Content Preparation Templates) and what nginx says to it'''
    def __init__(self, test, chcs, templates=None, extra=''):
        directory = tempfile.TemporaryDirectory()
        test.addCleanup(directory.cleanup)
        self.dir = directory.name
        config = os.path.join(self.dir, 'as.conf')
        with open(config, 'w') as fh:
            fh.write(CONFIG.format(d=self.dir, port=8080, extra=extra))
        for sub in ('log', 'run', 'temp'):
            os.makedirs(os.path.join(self.dir, sub))
        self.context = Context(config)
        self.context.setAppLog(logging.getLogger('test'))
        for name, body in (templates or {}).items():
            self.context.contentPreparationTemplates().put(name, json.dumps(body).encode('utf-8'), contentprocessing.MEDIA_TYPE)
        for name, chc in chcs.items():
            self.context.addContentHostingConfiguration(name, CHC.model_validate(chc))
        self.written = asyncio.run(OpenRestyWebProxy(self.context).writeConfiguration())
        self.path = os.path.join(self.dir, 'nginx.conf')
        self.text = open(self.path).read()

    def nginx(self):
        run = subprocess.run([OPENRESTY, '-t', '-c', self.path, '-p', self.dir + '/'], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        return run.returncode, run.stdout


class WrittenConfiguration(unittest.TestCase):
    def test_a_passphrase_with_the_closing_brackets_of_a_long_string_is_written_as_the_passphrase(self):
        passphrase = 'ab' + CLOSING + 'cd'
        signature = {'urlPattern': '.*\\.m4s', 'tokenName': 'tok', 'passphraseName': 'pp', 'passphrase': passphrase, 'tokenExpiryName': 'exp', 'useIPAddress': False}
        written = Written(self, {'c1': chc_dict(1, dist={'urlSignature': signature})})
        self.assertTrue(written.written)
        self.assertIn(passphrase, [doc['signature']['passphrase'] for doc in long_strings(written.text) if isinstance(doc, dict) and doc.get('signature')])

    def test_a_replacement_of_a_content_preparation_template_with_the_closing_brackets_is_written_as_the_replacement(self):
        replacement = 'x' + CLOSING + 'y'
        template = {'replacements': [{'find': 'http://origin.example/', 'replace': replacement}]}
        written = Written(self, {'c1': chc_dict(1, dist={'contentPreparationTemplateId': 't1'})}, {'t1': template})
        self.assertTrue(written.written)
        self.assertEqual(written.nginx()[0], 0)
        self.assertIn([['http://origin.example/', replacement]], [doc['replacements'] for doc in long_strings(written.text) if isinstance(doc, dict) and 'replacements' in doc])

    def test_a_geofence_locator_with_the_closing_brackets_is_written_as_the_locator(self):
        locator = 'G' + CLOSING + 'B'
        geo = {'locatorType': 'urn:3gpp:media-delivery:locator-type:iso3166', 'locators': [locator]}
        written = Written(self, {'c1': chc_dict(1, dist={'geoFencing': geo})}, extra='geo_ranges_file = /nonexistent/ranges')
        self.assertTrue(written.written)
        self.assertIn([locator], [doc['geo']['locators'] for doc in long_strings(written.text) if isinstance(doc, dict) and doc.get('geo')])

    def test_a_path_rewrite_rule_of_a_push_ingest_with_the_closing_brackets_is_written_as_the_rule(self):
        chc = chc_dict(1, dist={'pathRewriteRules': [{'requestPathPattern': '^/in' + CLOSING + '/', 'mappedPath': '/out' + CLOSING + '/'}]},
                       ingest={'mode': 'PUSH', 'protocol': 'http://dashif.org/ingest/v1.2/interface-2', 'baseURL': 'http://ingest.example.net/live1/'})
        written = Written(self, {'c1': chc})
        self.assertTrue(written.written)
        self.assertEqual(written.nginx()[0], 0)
        rules = [rule for doc in long_strings(written.text) if isinstance(doc, dict) and 'distributions' in doc for dist in doc['distributions'] for rule in dist['rules']]
        # the endpoint is written for the publishing point with and without the closing slash
        self.assertEqual(len({tuple(rule) for rule in rules}), 1)
        self.assertIn('in' + CLOSING, rules[0][0])
        self.assertIn('out' + CLOSING, rules[0][1])

    def test_the_caching_pattern_of_a_push_location_with_the_closing_brackets_is_written_as_the_pattern(self):
        context = Context.__new__(Context)
        context.appLog = lambda: logging.getLogger('test')
        locn = OpenRestyPushLocationConfig(context, '/m4d/ps1/', 'ps1', '/tmp/store')
        self.assertTrue(locn.addCachingRule('a' + CLOSING + 'b', False, 10, None))
        text = asyncio.run(locn.config(0))
        self.assertIn([{'pattern': 'a' + CLOSING + 'b', 'noCache': False, 'maxAge': 10}], long_strings(text))


@unittest.skipUnless(HAVE_NGINX, 'no openresty binary')
class Served(unittest.TestCase):
    def test_a_url_signature_with_a_passphrase_that_has_the_closing_brackets_is_checked_by_the_proxy(self):
        origin = Origin()
        self.addCleanup(origin.stop)
        origin.routes = {'/media/seg.m4s': origin.answer(200, {'Content-Type': 'video/mp4'}, b'segment')}
        passphrase = 'ab' + CLOSING + 'cd'
        signature = {'urlPattern': '.*\\.m4s', 'tokenName': 'tok', 'passphraseName': 'pp', 'passphrase': passphrase, 'tokenExpiryName': 'exp', 'useIPAddress': False}
        proxy = Proxy({'c1': chc_dict(origin.port, dist={'urlSignature': signature})})
        self.addCleanup(proxy.stop)
        expiry = str(int(time.time()) + 100)
        url = 'http://%s/m4d/ps1/seg.m4s' % HOST
        token = base64.urlsafe_b64encode(hashlib.sha512(('%s&exp=%s&pp=%s' % (url, expiry, passphrase)).encode()).digest()).decode().rstrip('=')
        self.assertEqual(proxy.get(HOST, '/m4d/ps1/seg.m4s?exp=%s&tok=%s' % (expiry, token))[0], 200)
        self.assertEqual(proxy.get(HOST, '/m4d/ps1/seg.m4s?exp=%s&tok=%s' % (expiry, 'wrong'))[0], 403)


if __name__ == '__main__':
    unittest.main()
