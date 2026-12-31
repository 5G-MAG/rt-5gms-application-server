# Tests, through the whole AS (M3 provisioning, the real OpenResty at M4d, HTTP requests of a Media Player, a mock origin), of the support of the in-band Service Description of the
# manifest of the Application Provider for CMCD-based client data reporting: the AS hosts the manifest and the Service Description reaches the Media Player as the Application
# Provider wrote it, the set of CMCD keys that it specifies included (TS 26.512 clause G.5.2.2).
# Each test carries the identifiers of the requirement rows that it proves.
# License: 5G-MAG Public License (v1.0)
import re
import unittest

from tests.unit.as_rig import RealAS

TEMPLATES = '/content-preparation-templates'
PROCESSING = {'Content-Type': 'application/vnd.5gmag.content-processing+json'}
DASH = 'application/dash+xml'
# what the Application Provider writes; the AS may process the manifest of a distribution (a Content Preparation Template of its Content Hosting Configuration) but the
# Service Description is of the player and of the provider: whatever the set of keys is, it is not for the AS to change
KEY_SETS = ('br bl', 'br bl d mtp', 'sid cid', 'v', 'bs su')


def service_description(keys):
    return ('<ServiceDescription id="0"><ClientDataReporting><CMCDParameters schemeIdUri="urn:mpeg:dash:cmcd:2023" contentID="urn:example:asset:7" mode="query" '
            'includeInRequests="segment" keys="%s"/></ClientDataReporting></ServiceDescription>' % keys)


def manifest(keys):
    return ('<?xml version="1.0" encoding="UTF-8"?>\n<MPD xmlns="urn:mpeg:dash:schema:mpd:2011" type="static" mediaPresentationDuration="PT8S" minBufferTime="PT2S">\n  '
            + service_description(keys) + '\n  <Period id="1"><BaseURL>http://origin.example/</BaseURL><AdaptationSet mimeType="video/mp4"><ContentProtection '
            'schemeIdUri="urn:uuid:edef8ba9-79d6-4ace-a3c8-27dcd51d21ed"><Laurl>$LicenseUrl$</Laurl></ContentProtection><Representation id="v1" bandwidth="2500000">'
            '<BaseURL>seg.m4s</BaseURL></Representation></AdaptationSet></Period>\n</MPD>\n').encode()


class ServiceDescriptionKeys(RealAS):
    def test_3188e844e076_the_set_of_cmcd_keys_that_the_manifest_specifies_in_its_in_band_service_description_reaches_the_media_player_as_written(self):
        # TS 26.512 clause G.5.2.2: "A 5GMSd AS offering CMCD-based client reporting shall support:" the configuration of this feature "by means of the client data reporting
        # configuration for CMCD" "using the in-band Service Description", which includes "The ability to explicitly specify a set of CMCD keys to be reported". The AS
        # hosts the manifest of the Application Provider: each manifest is served with the set of keys that it specifies, as it is, whether the distribution gives the
        # content as the origin has it or has the manifest processed by a Content Preparation Template (the replacements and the license acquisition URL are made elsewhere in it)
        template = b'{"replacements": [{"find": "http://origin.example/", "replace": "https://cdn.example/"}], "licenseUrl": "https://license.example/acquire"}'
        response = self.server.m3.post(TEMPLATES + '/with-service-description', content=template, headers=PROCESSING)
        self.assertEqual(response.status_code, 201, response.text)
        self.addCleanup(lambda: self.server.m3.delete(TEMPLATES + '/with-service-description'))
        plain = self.provision()
        processed = self.provision(dist={'contentPreparationTemplateId': 'with-service-description'})
        for number, keys in enumerate(KEY_SETS):
            name = 'keys%d.mpd' % number
            self.origin.routes['/media/' + name] = self.origin.answer(200, {'Content-Type': DASH}, manifest(keys))
            with self.subTest(keys=keys, distribution='as the origin has it'):
                for _ in range(2):
                    status, fields, body = self.m4d(plain, name)
                    self.assertEqual((status, fields['content-type'], body), (200, DASH, manifest(keys)))
            with self.subTest(keys=keys, distribution='manifest processed'):
                for _ in range(2):
                    status, fields, body = self.m4d(processed, name)
                    self.assertEqual((status, fields['content-type']), (200, DASH))
                    # the processing did run on this manifest (the other parts of it are the processed ones) ...
                    self.assertIn(b'<BaseURL>https://cdn.example/</BaseURL>', body)
                    self.assertIn(b'<Laurl>https://license.example/acquire</Laurl>', body)
                    self.assertNotIn(b'origin.example', body)
                    # ... and the Service Description is the one of the Application Provider, with its set of keys
                    self.assertEqual(re.findall(rb'<ServiceDescription.*?</ServiceDescription>', body, re.S), [service_description(keys).encode()])
                    self.assertEqual(re.findall(rb' keys="([^"]*)"', body), [keys.encode()])


if __name__ == '__main__':
    unittest.main()
