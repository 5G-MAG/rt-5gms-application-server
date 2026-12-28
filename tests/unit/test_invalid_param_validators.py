# The param of an entry of invalidParams that the validators of the AS give for a Content Hosting Configuration (the constraints that the generated models do not
# enforce, and the values that the web proxy could not use, and the references to other resources): an attribute in a JSON body is a JSON Pointer (TS 29.571 table
# 5.2.4.6-1) to the attribute of the body that the client sent, with the index of the distribution configuration, of the rule and of the caching configuration.
# License: 5G-MAG Public License (v1.0)
import logging
import os
import tempfile
import unittest

from rt_5gms_as.context import Context
from rt_5gms_as.invalid_params import of_attributes, pointer_of_attribute
from rt_5gms_as.openapi_5g.models.application_server_content_hosting_configuration import ApplicationServerContentHostingConfiguration as CHC
from rt_5gms_as.openapi_5g.models.base_distribution_configuration_url_signature import BaseDistributionConfigurationUrlSignature
from tests.unit.as_rig import RealAS, problem_of
from tests.unit.nginx_rig import chc_dict
from tests.unit.test_invalid_param_pointer import HOSTING, resolve

PUSH_INGEST = {'mode': 'PUSH', 'protocol': 'http://dashif.org/ingest/v1.2/interface-2', 'baseURL': 'http://ingest.example.net/live1/'}


class Validators(RealAS):
    def body(self, ingest=None, **second):
        '''A Content Hosting Configuration with a valid first distribution configuration and a second one that has the attributes of the keyword arguments'''
        body = chc_dict(self.origin.port, ingest=ingest)
        distribution = dict(body['distributionConfigurations'][0], distributionId='d2', canonicalDomainName='b.example.net', baseURL='http://b.example.net/m4d/second/')
        distribution.update(second)
        body['distributionConfigurations'].append(distribution)
        return body

    def param_of(self, body, method='POST', rid='validators'):
        '''The answer to the creation (or the replacement, the configuration of the first is valid) of the body is 400 with one invalid parameter, which is returned and
        which names an attribute that the body has'''
        if method == 'PUT':
            self.assertEqual(self.server.m3.post(HOSTING + rid, json=chc_dict(self.origin.port)).status_code, 201)
            self.addCleanup(lambda: self.server.m3.delete(HOSTING + rid))
        document = problem_of(self, self.server.m3.request(method, HOSTING + rid, json=body), 400)
        self.assertEqual(len(document['invalidParams']), 1, document)
        param = document['invalidParams'][0]['param']
        self.assertTrue(param.startswith('/'), param)
        resolve(body, param)
        return param

    def test_a_value_that_the_validators_of_the_second_distribution_configuration_refuse_is_named_by_a_json_pointer_with_its_index(self):
        cases = (
            ({'certificateId': 'no-such-certificate'}, '/distributionConfigurations/1/certificateId'),
            ({'contentPreparationTemplateId': 'no-such-template'}, '/distributionConfigurations/1/contentPreparationTemplateId'),
            ({'canonicalDomainName': 'a..b'}, '/distributionConfigurations/1/canonicalDomainName'),
            ({'domainNameAlias': 'a..b'}, '/distributionConfigurations/1/domainNameAlias'),
            ({'baseURL': 'http://b.example.net/m4d/a%22b/'}, '/distributionConfigurations/1/baseURL'),
            ({'baseURL': 'http://b.example.net/m4d//second/'}, '/distributionConfigurations/1/baseURL'),
            ({'baseURL': 'http://b.example.net/m4d/a!b/'}, '/distributionConfigurations/1/baseURL'),
            ({'geoFencing': {'locatorType': 'urn:3gpp:media-delivery:locator-type:unknown', 'locators': ['NL']}}, '/distributionConfigurations/1/geoFencing/locatorType'),
            ({'geoFencing': {'locatorType': 'urn:3gpp:media-delivery:locator-type:iso3166', 'locators': ['NL']}}, '/distributionConfigurations/1/geoFencing'),
        )
        for second, expected in cases:
            with self.subTest(second=second):
                self.assertEqual(self.param_of(self.body(**second)), expected)

    def test_a_rule_and_a_caching_configuration_that_are_refused_are_named_with_the_index_of_the_distribution_configuration_and_of_their_own(self):
        rule = {'requestPathPattern': '^/ok/', 'mappedPath': '/x/'}
        caching = {'urlPatternFilter': '.*', 'cachingDirectives': {'maxAge': 5}}
        cases = (
            ({'pathRewriteRules': [rule, {'requestPathPattern': '(', 'mappedPath': '/x/'}]}, '/distributionConfigurations/1/pathRewriteRules/1/requestPathPattern'),
            ({'pathRewriteRules': [rule, {'requestPathPattern': '"', 'mappedPath': '/x/'}]}, '/distributionConfigurations/1/pathRewriteRules/1/requestPathPattern'),
            ({'pathRewriteRules': [rule, {'requestPathPattern': '^/a/', 'mappedPath': '/x$y/'}]}, '/distributionConfigurations/1/pathRewriteRules/1/mappedPath'),
            ({'pathRewriteRules': [rule, {'requestPathPattern': '^/a/', 'mappedPath': '/x/$3'}]}, '/distributionConfigurations/1/pathRewriteRules/1/mappedPath'),
            ({'pathRewriteRules': [rule, {'requestPathPattern': r'\u0041/', 'mappedPath': '/x/'}]}, '/distributionConfigurations/1/pathRewriteRules/1/requestPathPattern'),
            ({'cachingConfigurations': [caching, {'urlPatternFilter': '"', 'cachingDirectives': {'maxAge': 5}}]}, '/distributionConfigurations/1/cachingConfigurations/1/urlPatternFilter'),
        )
        for second, expected in cases:
            with self.subTest(second=second):
                self.assertEqual(self.param_of(self.body(**second)), expected)

    def test_the_url_signature_names_the_attribute_that_is_refused(self):
        signature = {'urlPattern': '.*', 'tokenName': 'token', 'passphrase': 'secret1', 'passphraseName': 'secret', 'tokenExpiryName': 'expires', 'useIPAddress': False}
        cases = (
            (dict(signature, urlPattern='"'), '/distributionConfigurations/1/urlSignature/urlPattern'),
            (dict(signature, passphrase='abc'), '/distributionConfigurations/1/urlSignature/passphrase'),
            (dict(signature, useIPAddress=True, ipAddressName=None), '/distributionConfigurations/1/urlSignature/ipAddressName'),
            (dict(signature, tokenName='a b'), '/distributionConfigurations/1/urlSignature/tokenName'),
            (dict(signature, passphraseName='a b'), '/distributionConfigurations/1/urlSignature/passphraseName'),
            (dict(signature, tokenExpiryName='a b'), '/distributionConfigurations/1/urlSignature/tokenExpiryName'),
            (dict(signature, useIPAddress=True, ipAddressName='a b'), '/distributionConfigurations/1/urlSignature/ipAddressName'),
        )
        for value, expected in cases:
            with self.subTest(urlSignature=value):
                self.assertEqual(self.param_of(self.body(urlSignature=value)), expected)

    def test_a_distribution_configuration_that_pushes_is_named_with_its_index(self):
        cases = (
            (dict(ingest=None, mode='PUSH', baseURL='http://downstream.example.net/ingest/'), '/distributionConfigurations/1/mode'),
            (dict(ingest=PUSH_INGEST, mode='PUSH', baseURL='http://downstream.example.net/ingest/', canonicalDomainName='c.example.net'), '/distributionConfigurations/1/canonicalDomainName'),
            (dict(ingest=PUSH_INGEST, mode='PUSH', baseURL='http://downstream.example.net/ingest/', domainNameAlias='c.example.net'), '/distributionConfigurations/1/domainNameAlias'),
            (dict(ingest=PUSH_INGEST, mode='PUSH', baseURL='http://downstream.example.net/ingest/', entryPoint={'relativePath': 'a.mpd', 'contentType': 'application/dash+xml'}),
             '/distributionConfigurations/1/entryPoint'),
            (dict(ingest=PUSH_INGEST, mode='PUSH', baseURL='http://downstream.example.net/in%22gest/'), '/distributionConfigurations/1/baseURL'),
            (dict(ingest=PUSH_INGEST, mode='PUSH', baseURL='ftp://downstream.example.net/ingest/'), '/distributionConfigurations/1/baseURL'),
            (dict(ingest=PUSH_INGEST, mode='PUSH', baseURL='http://downstream.example.net/ingest/', pathRewriteRules=[{'requestPathPattern': '^/a/', 'mappedPath': '/b"; x'}]),
             '/distributionConfigurations/1/pathRewriteRules/0/mappedPath'),
        )
        for second, expected in cases:
            with self.subTest(second=second):
                body = self.body(**second)
                # a distribution that pushes has no canonical domain name of its own in the first place: the body of the helper copies the first one's, so it is taken away
                if second.get('mode') == 'PUSH':
                    for name in ('canonicalDomainName', 'domainNameAlias', 'entryPoint'):
                        if name not in second:
                            body['distributionConfigurations'][1].pop(name, None)
                self.assertEqual(self.param_of(body), expected)

    def test_an_attribute_of_the_ingest_configuration_is_named_by_a_json_pointer(self):
        self.assertEqual(self.param_of(self.body(ingest={'mode': 'PUSH'})), '/ingestConfiguration/mode')
        self.assertEqual(self.param_of(self.body(ingest={'baseURL': 'http://a..b:80/media/'})), '/ingestConfiguration/baseURL')

    def test_the_replacement_names_the_attribute_in_the_same_way(self):
        body = self.body(canonicalDomainName='a..b')
        self.assertEqual(self.param_of(body, method='PUT', rid='replaced'), '/distributionConfigurations/1/canonicalDomainName')

    def test_a_constraint_that_the_models_do_not_enforce_is_named_by_a_json_pointer_with_every_index(self):
        caching = {'urlPatternFilter': '.*', 'cachingDirectives': {'maxAge': 5}}
        cases = (
            ({'pathRewriteRules': []}, '/distributionConfigurations/1/pathRewriteRules'),
            ({'cachingConfigurations': []}, '/distributionConfigurations/1/cachingConfigurations'),
            ({'cachingConfigurations': [caching, {'urlPatternFilter': '.*', 'cachingDirectives': {'statusCodeFilters': []}}]},
             '/distributionConfigurations/1/cachingConfigurations/1/cachingDirectives/statusCodeFilters'),
            ({'cachingConfigurations': [caching, {'urlPatternFilter': '.*', 'cachingDirectives': {'statusCodeFilters': [200, 99]}}]},
             '/distributionConfigurations/1/cachingConfigurations/1/cachingDirectives/statusCodeFilters'),
            ({'entryPoint': {'relativePath': 'a.mpd', 'contentType': 'application/dash+xml', 'protocol': 'urn:x'}}, '/distributionConfigurations/1/entryPoint'),
            ({'entryPoint': {'relativePath': 'a.mpd', 'contentType': 'application/dash+xml', 'profiles': []}}, '/distributionConfigurations/1/entryPoint/profiles'),
            ({'geoFencing': {'locatorType': 'urn:3gpp:media-delivery:locator-type:iso3166', 'locators': []}}, '/distributionConfigurations/1/geoFencing/locators'),
        )
        for second, expected in cases:
            with self.subTest(second=second):
                self.assertEqual(self.param_of(self.body(**second)), expected)
        # the list of the distribution configurations itself
        body = chc_dict(self.origin.port)
        body['distributionConfigurations'] = []
        self.assertEqual(self.param_of(body), '/distributionConfigurations')


class TextOfTheValidators(unittest.TestCase):
    def test_the_names_joined_by_dots_and_the_indexes_in_brackets_are_the_segments_of_a_json_pointer(self):
        self.assertEqual(pointer_of_attribute('mode'), '/mode')
        self.assertEqual(pointer_of_attribute('ingestConfiguration.mode'), '/ingestConfiguration/mode')
        self.assertEqual(pointer_of_attribute('distributionConfigurations[0].baseURL'), '/distributionConfigurations/0/baseURL')
        self.assertEqual(pointer_of_attribute('a[12].b[3][4].c'), '/a/12/b/3/4/c')
        self.assertEqual(pointer_of_attribute('a~b.c/d'), '/a~0b/c~1d')

    def test_a_problem_of_the_whole_document_gives_no_entry(self):
        self.assertEqual(pointer_of_attribute('.'), '')
        self.assertEqual(of_attributes([{'param': '.', 'reason': 'x'}, {'param': 'a[1].b', 'reason': 'y'}]), [{'param': '/a/1/b', 'reason': 'y'}])


class ContextOnly(unittest.TestCase):
    '''what the models of the requests do not let through the M3 server (a passphrase of the wrong length) and what depends on the options of the AS (geofencing)'''
    CONFIG = '''[DEFAULT]
log_dir = {d}/log
run_dir = {d}/run
[5gms_as]
cache_dir = {d}/as/cache
docroot = {d}/as/docroots
certificates_cache = {d}/as/certificates
m3_listen = 127.0.0.1
m3_port = 7777
{extra}
'''
    TAC = 'urn:3gpp:media-delivery:locator-type:trackingAreaCode'
    TAI = 'tac-lb2a.tac-hb01.tac.epc.mnc001.mcc001.3gppnetwork.org'

    def refusal(self, extra, locators, change=None):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        config = os.path.join(directory.name, 'as.conf')
        with open(config, 'w') as fh:
            fh.write(self.CONFIG.format(d=directory.name, extra=extra))
        ctx = Context(config)
        ctx.setAppLog(logging.getLogger('test'))
        first = {'distributionId': 'd1', 'canonicalDomainName': 'a.example.net', 'baseURL': 'http://a.example.net/m4d/a/'}
        second = {'distributionId': 'd2', 'canonicalDomainName': 'b.example.net', 'baseURL': 'http://b.example.net/m4d/b/', 'geoFencing': {'locatorType': self.TAC, 'locators': locators}}
        chc = CHC.model_validate({'name': 't', 'externalServiceId': 'com.example.t', 'distributionConfigurations': [first, second],
                                  'ingestConfiguration': {'mode': 'PULL', 'protocol': 'urn:3gpp:5gms:content-protocol:http-pull', 'baseURL': 'http://origin.example.net/media/'}})
        if change is not None:
            change(chc.distribution_configurations[1])
        with self.assertRaises(Context.ValueError) as caught:
            ctx.addContentHostingConfiguration('c1', chc)
        return caught.exception.args[1]

    def test_the_geofencing_of_the_second_distribution_configuration_is_named_with_its_index(self):
        self.assertEqual(self.refusal('geo_ranges_file = /etc/rt-5gms/as/geo-ranges.csv', [self.TAI]), 'distributionConfigurations[1].geoFencing')
        self.assertEqual(self.refusal('geo_tracking_areas_file = /etc/rt-5gms/as/tracking-areas.csv', [self.TAI, 'US']), 'distributionConfigurations[1].geoFencing.locators')

    def test_the_passphrase_of_the_url_signature_of_the_second_distribution_configuration_is_named_with_its_index(self):
        signature = {'urlPattern': '.*', 'tokenName': 'token', 'passphrase': 'secret1', 'passphraseName': 'secret', 'tokenExpiryName': 'expires', 'useIPAddress': False}

        def sign(distribution):
            distribution.url_signature = BaseDistributionConfigurationUrlSignature.model_validate(signature)
            distribution.url_signature.passphrase = 'abc'

        self.assertEqual(self.refusal('', [], change=sign), 'distributionConfigurations[1].urlSignature.passphrase')
