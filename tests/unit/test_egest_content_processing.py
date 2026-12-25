# Test of the processing of the content that a 5GMSu AS publishes at its egest (TS 26.512 V19.3.0 clauses 8.5 and 8.6, TS 26.501 V19.4.0 clause 5.2.5.1):
# the manifests that the contributions put in the store are processed as the Content Preparation Template(s) of the contribution configurations say.
# License: 5G-MAG Public License (v1.0)
import json
import os
import shutil
import subprocess
import unittest

import rt_5gms_as
from rt_5gms_as import contentprocessing

from tests.unit.test_content_publishing import RealisationBase, cpc_dict, PULL_EGEST, IF1

RESTY = shutil.which('resty') or ('/usr/local/openresty/bin/resty' if os.path.exists('/usr/local/openresty/bin/resty') else None)
PROXIES = os.path.join(os.path.dirname(os.path.abspath(rt_5gms_as.__file__)), 'proxies')


def template(*pairs, license_url=None):
    body = {'replacements': [{'find': a, 'replace': b} for a, b in pairs]}
    if license_url is not None:
        body['licenseUrl'] = license_url
    return json.dumps(body).encode()


def with_templates(*ids, **egest):
    '''A Content Publishing Configuration whose contribution configurations name the Content Preparation Templates (one contribution for each identifier)'''
    base = cpc_dict()
    contributions = []
    for idx, tid in enumerate(ids):
        entry = dict(base['contributionConfigurations'][0], contributionId='c%d' % (idx + 1), baseURL='http://up.example.net/m4u/ps%d/' % (idx + 1))
        if tid is not None:
            entry['contentPreparationTemplateId'] = tid
        contributions.append(entry)
    return {'contributionConfigurations': contributions, 'egestConfiguration': dict(base['egestConfiguration'], **egest)}


class EgestProcessing(RealisationBase):
    def setUp(self):
        super().setUp()
        self.store = self.ctx.contentPreparationTemplates()
        self.store.put('t1', template(('http://origin.example/', 'https://cdn.example/')), contentprocessing.MEDIA_TYPE)
        self.store.put('t2', template(('a', 'b'), license_url='https://license.example/acquire'), contentprocessing.MEDIA_TYPE)
        self.store.put('plain', b'<anything/>', 'application/xml')

    def processing_of(self, text, location):
        marker = 'contentprep.cfg("cpc:p1:%s:processing", [==[' % location
        start = text.index(marker) + len(marker)
        return json.loads(text[start:text.index(']==]', start)])

    def test_cabf710c7d21_the_manifests_at_the_pull_egest_are_processed_by_the_template_of_the_contribution(self):
        # clause 8.5: "Media segments contributed to the 5GMSu AS by the 5GMSu Client shall be processed according to the Content Preparation Template(s)
        # specified in the corresponding Content Publishing Configuration (if any) prior to making them available at reference point M2u or M10u."
        self.assertEqual(self.create('p1', **with_templates('t1')), 201)
        servers, text = self.realise()
        self.assertIn('contentprep.header_filter(', text)
        self.assertIn('contentprep.body_filter(', text)
        self.assertEqual(self.processing_of(text, '/m2u/ps1/'), {'replacements': [['http://origin.example/', 'https://cdn.example/']]})

    def test_4384cc11d586_the_templates_of_several_contributions_apply_in_the_order_of_the_contributions_once_each(self):
        self.assertEqual(self.create('p1', **with_templates('t1', 't2', 't1')), 201)
        servers, text = self.realise()
        self.assertEqual(self.processing_of(text, '/m2u/ps1/'),
                         {'replacements': [['http://origin.example/', 'https://cdn.example/'], ['a', 'b']], 'licenseUrl': 'https://license.example/acquire'})

    def test_4641751aa9a2_without_a_template_the_egest_is_as_it_was(self):
        self.assertEqual(self.create('p1', **with_templates(None)), 201)
        servers, text = self.realise()
        self.assertNotIn('contentprep', text)

    def test_4641751aa9a2_a_template_of_another_format_is_not_processed(self):
        self.assertEqual(self.create('p1', **with_templates('plain')), 201)
        servers, text = self.realise()
        self.assertNotIn('contentprep', text)

    def test_4641751aa9a2_content_pulled_from_a_downstream_as_at_m10u_is_processed_before_it_is_made_available_at_the_egest(self):
        # the contribution by pull (service chaining, TS 26.510 clause 5.2.9.2) is served at the egest baseURL by the location that pulls it
        configuration = with_templates('t1')
        configuration['contributionConfigurations'][0].update(mode='PULL', baseURL='http://downstream.example/m2u/ps1/')
        del configuration['contributionConfigurations'][0]['canonicalDomainName']
        self.assertEqual(self.create('p1', **configuration), 201)
        servers, text = self.realise()
        self.assertIn('downstream.example', text)
        self.assertEqual(self.processing_of(text, '/m2u/ps1/'), {'replacements': [['http://origin.example/', 'https://cdn.example/']]})

    def test_bdb9cff12631_the_template_manipulates_the_media_contributed_at_m4u_for_egest_at_m2u(self):
        # the downlink half of the sentence is test_5f15cee23eec_* of test_content_processing.py
        self.assertEqual(self.create('p1', **with_templates('t1')), 201)
        servers, text = self.realise()
        self.assertEqual(self.processing_of(text, '/m2u/ps1/')['replacements'], [['http://origin.example/', 'https://cdn.example/']])

    def test_bdd49ff96253_the_egest_by_push_gives_the_processing_to_the_push(self):
        # clause 8.6: "Media segments contributed to the 5GMSu AS by the 5GMSu Client shall be processed according to the Content Preparation Template(s)
        # specified in the corresponding Content Publishing Configuration (if any) prior to publishing them at reference point M2u or M10u."
        self.assertEqual(self.create('p1', **with_templates('t1', mode='PUSH', protocol=IF1, baseURL='http://provider.example/ingest/')), 201)
        servers, text = self.realise()
        ingest = self.ingest_json(text, 'location "/m4u/ps1/"')
        self.assertEqual(ingest['distributions'][0]['processing'], {'replacements': [['http://origin.example/', 'https://cdn.example/']]})
        self.assertEqual(ingest['distributions'][0]['method'], 'PUT')


@unittest.skipIf(RESTY is None, 'the resty command of OpenResty is not available')
class PushedManifest(unittest.TestCase):
    '''The manifest that the AS publishes by push is the processed one'''
    SCRIPT = '''
package.path = "%s/?.lua;" .. package.path
local m = require "pushingest"
print((m.processed_body({replacements = {{"http://origin.example/", "https://cdn.example/"}}}, "%s", [==[%s]==])))
'''

    def run_lua(self, ctype, body):
        out = subprocess.run([RESTY, '-e', self.SCRIPT % (PROXIES, ctype, body)], capture_output=True, text=True, timeout=60)
        self.assertEqual(out.returncode, 0, out.stderr)
        return out.stdout[:-1] if out.stdout.endswith('\n') else out.stdout

    def test_bdd49ff96253_a_manifest_is_processed_before_it_is_pushed(self):
        self.assertEqual(self.run_lua('application/dash+xml', '<BaseURL>http://origin.example/a/</BaseURL>'), '<BaseURL>https://cdn.example/a/</BaseURL>')

    def test_bdd49ff96253_a_segment_is_pushed_as_it_is(self):
        self.assertEqual(self.run_lua('video/mp4', 'http://origin.example/'), 'http://origin.example/')
