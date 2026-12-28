# The param of an entry of invalidParams (TS 29.571 table 5.2.4.6-1, InvalidParam): an attribute in a JSON body is encoded as a JSON Pointer (RFC 6901), a header field
# is "header: " and its name, a query parameter is "query: " and its name, a variable of the path of the resource URI is its name with the symbols "{" and "}", and
# a claim that the access token lacks is "access-token-claim: " and its name. The requests go to the M3 server of the whole AS, the answers are what the client reads.
# License: 5G-MAG Public License (v1.0)
import copy
import unittest
from typing import Dict

from fastapi import Body, Cookie, FastAPI, Header, Path, Query
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from pydantic import BaseModel, Field

from rt_5gms_as.invalid_params import of_validation_errors
from tests.unit.as_rig import RealAS, problem_of
from tests.unit.nginx_rig import chc_dict

HOSTING = '/content-hosting-configurations/'


def resolve(document, pointer):
    '''The value that the JSON Pointer (RFC 6901) names in the document, KeyError if it names nothing'''
    value = document
    for token in pointer.split('/')[1:] if pointer else []:
        token = token.replace('~1', '/').replace('~0', '~')
        if isinstance(value, list):
            if not token.isdigit() or int(token) >= len(value):
                raise KeyError(pointer)
            value = value[int(token)]
        elif isinstance(value, dict) and token in value:
            value = value[token]
        else:
            raise KeyError(pointer)
    return value


class AttributeOfTheBody(RealAS):
    def refused(self, body, rid):
        '''The answer of a POST of the body: 400, a ProblemDetails with one entry of invalidParams, whose param is returned'''
        document = problem_of(self, self.server.m3.post(HOSTING + rid, json=body), 400)
        self.assertEqual(len(document['invalidParams']), 1, document)
        return document['invalidParams'][0]['param']

    def body(self, **kwargs):
        return chc_dict(self.origin.port, **kwargs)

    def test_an_attribute_that_has_a_wrong_type_at_a_nested_level_is_named_by_a_json_pointer_with_the_index_of_the_array_item(self):
        body = self.body(dist={'cachingConfigurations': [{'urlPatternFilter': '.*', 'cachingDirectives': {'maxAge': 'x'}}]})
        self.assertEqual(self.refused(body, 'nested-type'), '/distributionConfigurations/0/cachingConfigurations/0/cachingDirectives/maxAge')
        body = self.body()
        body['distributionConfigurations'].append(dict(body['distributionConfigurations'][0], distributionId='d2', baseURL=12))
        self.assertEqual(self.refused(body, 'second-item'), '/distributionConfigurations/1/baseURL')
        body = self.body(dist={'pathRewriteRules': [{'requestPathPattern': '^a/', 'mappedPath': '/b/'}, {'requestPathPattern': '^c/', 'mappedPath': 5}]})
        self.assertEqual(self.refused(body, 'rule-item'), '/distributionConfigurations/0/pathRewriteRules/1/mappedPath')

    def test_a_missing_mandatory_attribute_is_named_by_a_json_pointer_to_where_it_is_missing(self):
        body = self.body()
        del body['ingestConfiguration']['protocol']
        self.assertEqual(self.refused(body, 'no-protocol'), '/ingestConfiguration/protocol')
        body = self.body()
        body['distributionConfigurations'].append({'distributionId': 'd2', 'canonicalDomainName': 'b.example.net'})
        self.assertEqual(self.refused(body, 'no-base-url'), '/distributionConfigurations/1/baseURL')

    def test_the_param_of_every_error_of_the_framework_names_a_place_of_the_body_that_the_client_sent(self):
        valid = self.body()
        changes = (
            ('ingestConfiguration', 'protocol'), ('ingestConfiguration', 'mode'), ('distributionConfigurations', 0, 'baseURL'), ('distributionConfigurations', 0, 'distributionId'),
            ('distributionConfigurations', 0, 'canonicalDomainName'), ('name',), ('externalServiceId',))
        for path in changes:
            for bad in (12, [], {'a': 1}):
                with self.subTest(path=path, bad=bad):
                    body = copy.deepcopy(valid)
                    holder = resolve(body, ''.join('/' + str(token) for token in path[:-1]))
                    holder[path[-1]] = bad
                    document = problem_of(self, self.server.m3.post(HOSTING + 'sweep', json=body), 400)
                    for entry in document['invalidParams']:
                        self.assertTrue(entry['param'].startswith('/'), entry)
                        resolve(body, entry['param'])

    def test_an_error_about_the_whole_body_has_no_invalid_parameter(self):
        # the table has no form for the whole body: the JSON Pointer of the whole document is the empty string, which names no attribute
        for content in (b'{"name":', b'[1, 2]', b'"text"', b'5'):
            with self.subTest(content=content):
                response = self.server.m3.post(HOSTING + 'whole-body', content=content, headers={'content-type': 'application/json'})
                document = problem_of(self, response, 400)
                self.assertNotIn('invalidParams', document)


class Inner(BaseModel):
    number: int = Field(alias='innerNumber')


class Outer(BaseModel):
    items: list[Inner]
    free: Dict[str, int] = {}


def framework_errors(**request):
    '''What the framework found wrong in the request: the entries of invalidParams that of_validation_errors makes of the errors of a real FastAPI application'''
    app = FastAPI()
    found = []

    @app.exception_handler(RequestValidationError)
    async def refuse(_request, exc):
        found.extend(of_validation_errors(exc.errors()))
        return JSONResponse(status_code=400, content={})

    @app.post('/resources/{resourceId}')
    async def operation(resource_id: int = Path(alias='resourceId'), x_token: int = Header(), size: int = Query(), session: int = Cookie(None), body: Outer = Body(None)):
        return {}

    TestClient(app).post(**request)
    return {entry['param']: entry['reason'] for entry in found}


class FormsOfTheParam(unittest.TestCase):
    GOOD = {'headers': {'x-token': '1'}, 'params': {'size': '1'}}

    def test_a_variable_of_the_path_is_named_with_its_braces(self):
        self.assertEqual(sorted(framework_errors(url='/resources/zz', **self.GOOD)), ['{resourceId}'])

    def test_a_header_field_and_a_query_parameter_have_their_prefix_and_the_name(self):
        self.assertEqual(sorted(framework_errors(url='/resources/1', headers={'x-token': 'q'}, params={'size': '1'})), ['header: x-token'])
        self.assertEqual(sorted(framework_errors(url='/resources/1', headers={'x-token': '1'}, params={'size': 'p'})), ['query: size'])
        self.assertEqual(sorted(framework_errors(url='/resources/1')), ['header: x-token', 'query: size'])

    def test_an_attribute_of_the_body_is_a_json_pointer_with_the_names_of_the_data_type(self):
        body = {'items': [{'innerNumber': 1}, {'innerNumber': 'x'}]}
        self.assertEqual(sorted(framework_errors(url='/resources/1', json=body, **self.GOOD)), ['/items/1/innerNumber'])

    def test_a_member_that_the_client_chose_is_named_by_its_own_characters_with_the_slash_and_the_tilde_escaped(self):
        body = {'items': [], 'free': {'a/b~c.d[0]': 'z'}}
        self.assertEqual(sorted(framework_errors(url='/resources/1', json=body, **self.GOOD)), ['/free/a~1b~0c.d[0]'])

    def test_a_cookie_gives_no_entry_because_the_table_has_no_form_for_it(self):
        self.assertEqual(framework_errors(url='/resources/1', cookies={'session': 'q'}, **self.GOOD), {})

    def test_the_whole_body_gives_no_entry(self):
        self.assertEqual(framework_errors(url='/resources/1', json=[1], **self.GOOD), {})
        self.assertEqual(framework_errors(url='/resources/1', content=b'{"items":', headers={'x-token': '1', 'content-type': 'application/json'}, params={'size': '1'}), {})


class PathVariable(RealAS):
    LONG = 'x' * 300

    def refused_at(self, method, path, **kwargs):
        document = problem_of(self, self.server.m3.request(method, path, **kwargs), 400)
        self.assertEqual([entry['param'] for entry in document['invalidParams']], ['{afResourceId}'], document)

    def test_an_identifier_in_the_path_that_cannot_be_kept_is_named_by_the_variable_of_the_path_with_its_braces(self):
        body = chc_dict(self.origin.port)
        self.refused_at('POST', HOSTING + self.LONG, json=body)
        self.refused_at('PUT', HOSTING + self.LONG, json=body)
        self.refused_at('DELETE', HOSTING + self.LONG)
        self.refused_at('GET', HOSTING + self.LONG + '/active')
        self.refused_at('POST', HOSTING + self.LONG + '/active', json=True)
        self.refused_at('POST', HOSTING + self.LONG + '/purge', data={'pattern': 'a'})
        self.refused_at('POST', '/certificates/' + self.LONG, content=b'x', headers={'content-type': 'application/x-pem-file'})
        self.refused_at('POST', '/content-preparation-templates/' + self.LONG, content=b'x', headers={'content-type': 'text/plain'})
        self.refused_at('DELETE', '/content-preparation-templates/' + self.LONG)


class WholeBody(RealAS):
    PROCESSING = 'application/vnd.5gmag.content-processing+json'

    def refused_without_entry(self, method, path, **kwargs):
        document = problem_of(self, self.server.m3.request(method, path, **kwargs), 400)
        self.assertNotIn('invalidParams', document)
        self.assertTrue(document['detail'])

    def test_an_error_about_the_whole_body_that_a_handler_finds_has_no_invalid_parameter(self):
        # a bundle that is no PEM, a form that is no single key-value pair, a template that is empty or that this AS cannot read
        self.refused_without_entry('POST', '/certificates/whole', content=b'not a pem bundle', headers={'content-type': 'application/x-pem-file'})
        self.refused_without_entry('POST', '/content-preparation-templates/whole', content=b'', headers={'content-type': 'text/plain'})
        self.refused_without_entry('POST', '/content-preparation-templates/whole', content=b'{"x": 1}', headers={'content-type': self.PROCESSING})
        self.assertEqual(self.server.m3.post('/content-preparation-templates/kept', content=b'ok', headers={'content-type': 'text/plain'}).status_code, 201)
        self.addCleanup(lambda: self.server.m3.delete('/content-preparation-templates/kept'))
        self.refused_without_entry('PUT', '/content-preparation-templates/kept', content=b'not json', headers={'content-type': self.PROCESSING})
        self.refused_without_entry('PUT', '/content-preparation-templates/kept', content=b'', headers={'content-type': 'text/plain'})
        self.assertEqual(self.server.m3.post(HOSTING + 'whole', json=chc_dict(self.origin.port, host='whole.example.net', prefix='/m4d/whole/')).status_code, 201)
        self.addCleanup(lambda: self.server.m3.delete(HOSTING + 'whole'))
        for content in (b'a=b&c=d', b'pattern', b'pattern=%zz', b'other=x'):
            with self.subTest(content=content):
                self.refused_without_entry('POST', HOSTING + 'whole/purge', content=content, headers={'content-type': 'application/x-www-form-urlencoded'})

    def test_the_key_of_the_form_of_the_purge_request_is_named_by_the_key_because_the_table_has_no_form_for_it(self):
        self.assertEqual(self.server.m3.post(HOSTING + 'purged', json=chc_dict(self.origin.port, host='purged.example.net', prefix='/m4d/purged/')).status_code, 201)
        self.addCleanup(lambda: self.server.m3.delete(HOSTING + 'purged'))
        for content in ('pattern=', 'pattern=%28'):
            with self.subTest(content=content):
                document = problem_of(self, self.server.m3.post(HOSTING + 'purged/purge', content=content, headers={'content-type': 'application/x-www-form-urlencoded'}), 400)
                self.assertEqual([entry['param'] for entry in document['invalidParams']], ['pattern'])


if __name__ == '__main__':
    unittest.main()
