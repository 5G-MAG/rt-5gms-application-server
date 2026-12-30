# The Content Preparation Template of a distribution configuration describes the processing of the manifests that this distribution configuration distributes. A
# location with a template asks the origin for the manifest without a content coding (it has to read the text), a sibling distribution configuration at the same
# path prefix without a template passes on the content coding that the client accepts. The siblings are served from the same cache of the web proxy: what a sibling
# without a template cached (a compressed manifest, when the origin compresses it) is not served to the sibling with a template as if it were the manifest that
# the template processes. The whole AS runs (M3 provisioning, a real OpenResty, a mock origin that compresses what the client accepts).
# License: 5G-MAG Public License (v1.0)
import asyncio
import gzip
import hashlib
import itertools
import logging
import re
import unittest

from rt_5gms_as.proxies.openresty import OpenRestyLocationConfig
from tests.unit.as_rig import RealAS

HOST_A = 'siga.example.net'
HOST_B = 'sigb.example.net'
TEMPLATES = '/content-preparation-templates'
HOSTING = '/content-hosting-configurations'
PROCESSING = {'Content-Type': 'application/vnd.5gmag.content-processing+json'}
MANIFEST = b'<BaseURL>http://origin.example/</BaseURL>'
PROCESSED = b'<BaseURL>https://b.example/</BaseURL>'
_NUMBER = itertools.count(1)


def template(find, replace):
    return ('{"replacements": [{"find": "%s", "replace": "%s"}]}' % (find, replace)).encode()


def decoded(answer):
    '''The manifest of an answer (status, header fields, body) with the content coding that the answer says it has taken off'''
    status, headers, body = answer
    assert status == 200, answer
    return gzip.decompress(body) if headers.get('content-encoding') == 'gzip' else body


class SiblingTemplateCache(RealAS):
    def provision_siblings(self, dist_a, dist_b):
        '''A Content Hosting Configuration with two distribution configurations at the same path of two host names, each with the rules that are given'''
        number = next(_NUMBER)
        prefix = '/m4d/c%d/' % number

        def distribution(name, host, rules):
            return dict({'distributionId': name, 'canonicalDomainName': host, 'baseURL': 'http://%s%s' % (host, prefix)}, **rules)
        body = {'name': 't', 'externalServiceId': 'com.example.t',
                'ingestConfiguration': {'mode': 'PULL', 'protocol': 'urn:3gpp:5gms:content-protocol:http-pull', 'baseURL': 'http://127.0.0.1:%d/media/' % self.origin.port},
                'distributionConfigurations': [distribution('siga', HOST_A, dist_a), distribution('sigb', HOST_B, dist_b)]}
        response = self.server.m3.post(HOSTING + '/siblings%d' % number, json=body)
        self.assertEqual(response.status_code, 201, response.text)
        self.addCleanup(lambda: self.server.m3.delete(HOSTING + '/siblings%d' % number))
        return prefix

    def create_template(self, body):
        '''The identifier of a template of its own (a template that was destroyed stays Gone under its identifier)'''
        name = 'tpl%d' % next(_NUMBER)
        response = self.server.m3.post(TEMPLATES + '/' + name, content=body, headers=PROCESSING)
        self.assertEqual(response.status_code, 201, response.text)
        self.addCleanup(lambda: self.server.m3.delete(TEMPLATES + '/' + name))
        return name

    def compressing_origin(self, vary=False):
        '''The manifest at /media/tpl.mpd, compressed by the origin for a client that accepts gzip, as an origin of a content delivery network does'''
        def route(handler):
            data = MANIFEST
            handler.send_response(200)
            handler.send_header('Content-Type', 'application/dash+xml')
            if vary:
                handler.send_header('Vary', 'Accept-Encoding')
            if 'gzip' in handler.headers.get('Accept-Encoding', ''):
                data = gzip.compress(MANIFEST)
                handler.send_header('Content-Encoding', 'gzip')
            handler.send_header('Content-Length', str(len(data)))
            handler.end_headers()
            handler.wfile.write(data)
        self.origin.routes['/media/tpl.mpd'] = route

    def manifest_hits(self):
        return len([entry for entry in self.origin.log if entry[1].endswith('tpl.mpd')])

    def ask(self, host, prefix, encoding):
        return self.server.m4d(host, prefix + 'tpl.mpd', headers={'Accept-Encoding': encoding} if encoding else None)

    def test_a_sibling_with_a_template_serves_its_processed_manifest_whichever_sibling_cached_it_first(self):
        tpl = self.create_template(template('http://origin.example/', 'https://b.example/'))
        for first in ('A', 'B'):
            for vary in (False, True):
                for encoding_of_b in (None, 'gzip'):
                    with self.subTest(first=first, origin_says_vary=vary, accept_encoding_of_b=encoding_of_b):
                        self.compressing_origin(vary)
                        prefix = self.provision_siblings({}, {'contentPreparationTemplateId': tpl})
                        answers = {}
                        for sibling in (first, 'B' if first == 'A' else 'A'):
                            answers[sibling] = self.ask(HOST_A, prefix, 'gzip') if sibling == 'A' else self.ask(HOST_B, prefix, encoding_of_b)
                        # the sibling without a template distributes the manifest of the origin, the sibling with one the manifest after its template
                        self.assertEqual(decoded(answers['A']), MANIFEST)
                        self.assertEqual(answers['B'][0], 200, answers['B'])
                        self.assertEqual(answers['B'][1].get('content-encoding'), None, answers['B'])
                        self.assertEqual(answers['B'][2], PROCESSED)

    def test_siblings_that_have_the_same_rules_share_what_they_cache(self):
        # the digest at the start of the cache key tells the siblings with other processing apart, not the ones that have the same: one request to the origin
        tpl = self.create_template(template('http://origin.example/', 'https://b.example/'))
        self.compressing_origin()
        prefix = self.provision_siblings({'contentPreparationTemplateId': tpl}, {'contentPreparationTemplateId': tpl})
        self.assertEqual(self.ask(HOST_A, prefix, 'gzip')[2], PROCESSED)
        self.assertEqual(self.ask(HOST_B, prefix, 'gzip')[2], PROCESSED)
        self.assertEqual(self.manifest_hits(), 1)
        prefix = self.provision_siblings({}, {})
        self.origin.log.clear()
        self.assertEqual(decoded(self.ask(HOST_A, prefix, 'gzip')), MANIFEST)
        self.assertEqual(decoded(self.ask(HOST_B, prefix, 'gzip')), MANIFEST)
        self.assertEqual(self.manifest_hits(), 1)


    def test_siblings_with_other_templates_serve_their_own_processed_manifest_from_one_cached_origin_manifest(self):
        # the key tells a location with a processing from one without, not one template from another: the cache keeps the manifest as the origin sent it (every location with
        # a processing asks for it without a content coding), and the filters of the location that serves it apply its own template, whichever sibling cached it first
        tpl_a = self.create_template(template('http://origin.example/', 'https://a.example/'))
        tpl_b = self.create_template(template('http://origin.example/', 'https://b.example/'))
        for first in ('A', 'B'):
            with self.subTest(first=first):
                self.compressing_origin()
                self.origin.log.clear()
                prefix = self.provision_siblings({'contentPreparationTemplateId': tpl_a}, {'contentPreparationTemplateId': tpl_b})
                asked = [(HOST_A, b'<BaseURL>https://a.example/</BaseURL>'), (HOST_B, b'<BaseURL>https://b.example/</BaseURL>')]
                for host, processed in (asked if first == 'A' else list(reversed(asked))):
                    answer = self.ask(host, prefix, 'gzip')
                    self.assertEqual((answer[0], answer[1].get('content-encoding'), answer[2]), (200, None, processed))
                self.assertEqual(self.manifest_hits(), 1)


class FakeContext(object):
    def getConfigVar(self, section, name, default=None):
        return default

    def appLog(self):
        return logging.getLogger('test')


class KeyPrefixOfALocation(unittest.TestCase):
    def prefix(self, processing=None, rewrite=(), max_age=None):
        locn = OpenRestyLocationConfig(FakeContext(), '/m4d/ps/', 'http://origin.example.com/media/', 'ps')
        for (pattern, mapped) in rewrite:
            self.assertTrue(locn.addRewriteRule(pattern, mapped))
        if max_age is not None:
            self.assertTrue(locn.addCachingRule('.*', False, max_age, None))
        locn.setProcessing(processing)
        return re.search(r'set \$m4d_key_prefix "([^"]+)";', asyncio.run(locn.config(0))).group(1)

    def test_a_location_with_a_processing_has_a_key_of_its_own_and_one_without_keeps_the_key_that_it_always_had(self):
        # the digest of a location with no rewrite rule, no caching rule and no processing is the one of the empty text, as before, so the entries that exist stay valid
        self.assertEqual(self.prefix(), hashlib.sha1(b'').hexdigest()[:8] + '|ps')
        with_processing = self.prefix({'replacements': []})
        self.assertNotEqual(with_processing, self.prefix())
        # the text of the processing is not part of it: the cache keeps what the origin sent, and every location with a processing asks for it without a content coding
        self.assertEqual(self.prefix({'replacements': [['a', 'b']]}), self.prefix({'replacements': [['c', 'd']], 'licenseUrl': 'https://license.example/'}))
        # next to the other rules of the location
        self.assertNotEqual(self.prefix({'replacements': []}, max_age=300), self.prefix(max_age=300))
        self.assertNotEqual(self.prefix({'replacements': []}, rewrite=[('^/a/$', '/b/')]), self.prefix(rewrite=[('^/a/$', '/b/')]))
        # a purge takes the session after the first bar, and the digest has none
        for processing in (None, {'replacements': []}):
            self.assertEqual(self.prefix(processing).split('|', 1)[1], 'ps')
