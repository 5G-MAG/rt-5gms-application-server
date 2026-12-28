# Tests, through the whole AS (HTTP requests of an M3 client to the M3 server of the AS, HTTP requests of a Media Player at M4d to its OpenResty, a mock origin), of the
# Content Preparation Templates API of the AS: TS 26.512 V19.3.0 clauses 4.5.3 and 9.3 and the OpenAPI file TS26512_Mas_Configuration_ContentPreparationTemplates.yaml.
# Each test carries the identifiers of the requirement rows that it proves.
# License: 5G-MAG Public License (v1.0)
import os
import unittest

import yaml

from rt_5gms_as.utils import encode_resource_id
from tests.unit.as_rig import RealAS, problem_of

SPECS = os.path.expanduser('~/.local/share/standards/3gpp/Rel-19/TS_26.512/19.3.0')
TEMPLATES = '/content-preparation-templates'
HOSTING = '/content-hosting-configurations'
PROCESSING = {'Content-Type': 'application/vnd.5gmag.content-processing+json'}
MANIFEST = b'<BaseURL>http://origin.example/</BaseURL>'


def template(find, replace):
    return ('{"replacements": [{"find": "%s", "replace": "%s"}]}' % (find, replace)).encode()


def operations():
    with open(os.path.join(SPECS, 'TS26512_Mas_Configuration_ContentPreparationTemplates.yaml')) as fh:
        document = yaml.safe_load(fh)
    return {(path, method): operation for path, item in document['paths'].items() for method, operation in item.items() if isinstance(operation, dict)}


class TemplatesApi(RealAS):
    def stored(self, template_id):
        '''(body, media type) as the AS keeps them: the folder of the templates is documented in templates.py'''
        root = os.path.join(self.server.dir, 'as', 'templates')
        name = encode_resource_id(template_id)
        with open(os.path.join(root, 'body', name), 'rb') as body, open(os.path.join(root, 'type', name)) as media_type:
            return body.read(), media_type.read()

    def create(self, template_id, body, headers=PROCESSING, expect=201):
        response = self.server.m3.post(TEMPLATES + '/' + template_id, content=body, headers=headers)
        self.assertEqual(response.status_code, expect, response.text)
        if expect == 201:
            self.addCleanup(lambda: self.server.m3.delete(TEMPLATES + '/' + template_id))
        return response

    def served(self, svc):
        self.origin.routes['/media/tpl.mpd'] = self.origin.answer(200, {'Content-Type': 'application/dash+xml'}, MANIFEST)
        return self.m4d(svc, 'tpl.mpd')[2]

    def test_7f0f03deb47a_the_templates_are_held_in_one_flat_collection_of_resource_identifiers(self):
        # clause 9.3.1: "All Content Preparation Template resources are held by the 5GMS AS instance in a flat collection."
        self.create('flat-one', template('a', 'b'))
        self.create('flat two ü', template('a', 'c'))
        response = self.server.m3.get(TEMPLATES)
        self.assertEqual(response.status_code, 200)
        listed = response.json()
        self.assertTrue({'flat-one', 'flat two ü'} <= set(listed), listed)
        # one level: every member is an identifier and none holds another collection
        self.assertTrue(all(isinstance(item, str) for item in listed))
        paths = [path for path, method in operations()]
        self.assertEqual(sorted(set(paths)), sorted(TEMPLATES + suffix for suffix in ('', '/{afResourceId}')))
        # a template is a resource of the collection and nothing is below it
        self.assertEqual(self.server.m3.post(TEMPLATES + '/flat-one/below', content=template('a', 'b'), headers=PROCESSING).status_code, 404)

    def test_7f13c466197d_a_destroyed_template_cannot_be_created_again_with_the_same_identifier(self):
        # clause 4.5.3.6: "If the operation is successful, the 5GMS AS shall return an HTTP 204 (No Content) response with an empty response body. Any subsequent attempt to
        # recreate a Content Preparation Template resource with the same resource identifier shall fail as specified in clause 4.5.3.3." There the creation fails with 410
        # when a resource previously existed at the request URL and was destroyed, with a ProblemDetails document
        self.create('recreated', template('a', 'b'))
        response = self.server.m3.delete(TEMPLATES + '/recreated')
        self.assertEqual((response.status_code, response.content), (204, b''))
        for attempt in range(2):
            with self.subTest(attempt=attempt):
                problem_of(self, self.server.m3.post(TEMPLATES + '/recreated', content=template('a', 'b'), headers=PROCESSING), 410)
                self.assertNotIn('recreated', self.server.m3.get(TEMPLATES).json())
        # the failure is the one of the identifier: another identifier takes the same body
        self.create('recreated-as-another', template('a', 'b'))

    def test_bce5b60421b1_the_collection_of_the_as_is_read_with_get_at_the_templates_collection_url(self):
        # clause 4.5.3.2: "The HTTP GET method shall be used for this purpose. The request URL shall be that of the Content Preparation Templates collection on the 5GMS
        # AS instance."
        self.create('collection-one', template('a', 'b'))
        response = self.server.m3.get(TEMPLATES)
        self.assertEqual((response.status_code, response.headers['content-type'].split(';')[0]), (200, 'application/json'))
        self.assertIn('collection-one', response.json())
        schema = operations()[(TEMPLATES, 'get')]['responses']['200']['content']['application/json']['schema']
        self.assertEqual(schema['type'], 'array')
        # the collection is not read with the other methods, and a resource of it is not read with GET
        self.assertEqual(self.server.m3.delete(TEMPLATES).status_code, 405)
        self.assertEqual(self.server.m3.get(TEMPLATES + '/collection-one').status_code, 405)

    def test_ee83d802999d_a_template_is_created_with_post_and_the_representation_of_the_request_body(self):
        # clause 4.5.3.3: "A representation of the resource shall be provided as the request body."
        body = template('http://origin.example/', 'https://cdn.example/')
        response = self.create('created', body)
        self.assertEqual(response.content, b'')
        self.assertEqual(response.headers['location'], str(self.server.m3.base_url).rstrip('/') + TEMPLATES + '/created')
        self.assertEqual(self.stored('created'), (body, 'application/vnd.5gmag.content-processing+json'))
        # a request without a representation creates nothing
        problem_of(self, self.server.m3.post(TEMPLATES + '/empty', content=b'', headers=PROCESSING), 400)
        self.assertNotIn('empty', self.server.m3.get(TEMPLATES).json())
        # a template at the URL exists: 409 and ProblemDetails, and the first representation stays
        problem_of(self, self.server.m3.post(TEMPLATES + '/created', content=template('x', 'y'), headers=PROCESSING), 409)
        self.assertEqual(self.stored('created')[0], body)

    def test_07536cede598_a_template_is_replaced_with_put_and_the_representation_of_the_request_body(self):
        # clause 4.5.3.5: "The replacement resource representation shall be provided as the request body."
        self.create('replaced', template('http://origin.example/', 'https://one.example/'))
        svc = self.provision(dist={'contentPreparationTemplateId': 'replaced'})
        self.assertEqual(self.served(svc), b'<BaseURL>https://one.example/</BaseURL>')
        replacement = template('http://origin.example/', 'https://two.example/')
        response = self.server.m3.put(TEMPLATES + '/replaced', content=replacement, headers=PROCESSING)
        self.assertEqual((response.status_code, response.content), (200, b''))
        self.assertEqual(self.stored('replaced')[0], replacement)
        # what the AS does with the content that the template prepares follows the replacement (the same distribution configuration, a resource that was not cached)
        self.origin.routes['/media/second.mpd'] = self.origin.answer(200, {'Content-Type': 'application/dash+xml'}, MANIFEST)
        self.assertEqual(self.m4d(svc, 'second.mpd')[2], b'<BaseURL>https://two.example/</BaseURL>')
        # the same representation again is a no-op, and a template that is not there is 404
        again = self.server.m3.put(TEMPLATES + '/replaced', content=replacement, headers=PROCESSING)
        self.assertEqual((again.status_code, again.content), (204, b''))
        problem_of(self, self.server.m3.put(TEMPLATES + '/never-created', content=replacement, headers=PROCESSING), 404)

    def test_43985ce9c397_a_template_that_a_content_hosting_configuration_refers_to_is_not_destroyed_and_the_answer_is_409(self):
        # clause 5.2.5.5 of TS 26.510: "If the Content Preparation Template is still referenced by a Content Hosting Configuration or Content Publishing Configuration,
        # the operation shall fail with HTTP error response status code 409 (Conflict) that includes an error message body per clause 7.1.7."
        self.create('referenced', template('http://origin.example/', 'https://cdn.example/'))
        svc = self.provision(dist={'contentPreparationTemplateId': 'referenced'})
        problem = problem_of(self, self.server.m3.delete(TEMPLATES + '/referenced'), 409)
        self.assertTrue(problem.get('detail'))
        # the template is still there and is still applied
        self.assertIn('referenced', self.server.m3.get(TEMPLATES).json())
        self.assertEqual(self.served(svc), b'<BaseURL>https://cdn.example/</BaseURL>')
        # when nothing refers to it any more it is destroyed, and then it is gone
        self.assertEqual(self.server.m3.delete(HOSTING + '/' + svc.id).status_code, 204)
        self.assertEqual(self.server.m3.delete(TEMPLATES + '/referenced').status_code, 204)
        self.assertNotIn('referenced', self.server.m3.get(TEMPLATES).json())
        problem_of(self, self.server.m3.put(TEMPLATES + '/referenced', content=template('a', 'b'), headers=PROCESSING), 410)

    def test_eab5dd1ce23b_dcf5fa17f25a_a_template_of_the_as_is_referenced_by_a_content_hosting_configuration_of_the_same_as(self):
        # clause 9.3.1: "The Content Preparation Templates Configuration API is used to configure Content Preparation Template resources in a 5GMS AS instance that may
        # then be referenced by a Content Hosting Configuration or Content Publishing Configuration in that 5GMS AS instance."
        # a reference to a template that is not (yet) in the AS instance is invalid
        problem_of(self, self.provision(expect=400, dist={'contentPreparationTemplateId': 'later'}).response, 400)
        self.create('later', template('http://origin.example/', 'https://cdn.example/'))
        svc = self.provision(dist={'contentPreparationTemplateId': 'later'})
        self.assertEqual(self.served(svc), b'<BaseURL>https://cdn.example/</BaseURL>')
        # a configuration without the reference serves the content as the origin has it
        self.assertEqual(self.served(self.provision()), MANIFEST)

    def test_fcf96de90045_the_representation_of_a_template_is_kept_as_it_was_given_with_its_media_type(self):
        # clause 9.3.3: "The representation of Content Preparation Template resources shall be the same as that specified in clause 8.5.3 of TS 26.510 [56]." (there
        # the data model is determined by the MIME content type, and the bytes of the body are what the AF was given)
        for name, body, media_type in (('rep-json', b'{"replacements": [ {"find": "a",\n "replace": "\xc3\xa9"} ]}', 'application/vnd.5gmag.content-processing+json'),
                                       ('rep-binary', bytes(range(256)), 'application/x-vendor-template'),
                                       ('rep-text', 'text with \u00fc and a  double space'.encode(), 'text/plain; charset=utf-8')):
            with self.subTest(name):
                self.create(name, body, {'Content-Type': media_type})
                self.assertEqual(self.stored(name), (body, media_type))
        # a body without a media type is of the type of RFC 9110 clause 8.3, and the replacement is kept the same way
        self.create('rep-none', b'\x00\x01\x02', headers={})
        self.assertEqual(self.stored('rep-none'), (b'\x00\x01\x02', 'application/octet-stream'))
        self.assertEqual(self.server.m3.put(TEMPLATES + '/rep-none', content=b'\xff\xfe', headers={'Content-Type': 'application/x-other'}).status_code, 200)
        self.assertEqual(self.stored('rep-none'), (b'\xff\xfe', 'application/x-other'))


if __name__ == '__main__':
    unittest.main()
