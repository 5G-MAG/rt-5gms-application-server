# Tests of the Content Publishing Configuration at the 5GMSu AS: the M3 operations (TS 26.512 V19.3.0 clause 4.5.5), what the AS holds and what it
# gives the web proxy to realise (clauses 8.5, 8.6, 10.4.2). The web proxy itself is not started here: the tests that need a private nginx are in
# test_content_publishing_rig.py.
# License: 5G-MAG Public License (v1.0)
import asyncio
import copy
import json
import logging
import os
import tempfile
import types
import unittest
from urllib.parse import urlparse

from rt_5gms_as.app import M3_PATH_PREFIX, allowed_methods
from rt_5gms_as.context import Context
from rt_5gms_as.exceptions import NoProblemException, ProblemException
from rt_5gms_as.openapi_5g.models.application_server_content_publishing_configuration import ApplicationServerContentPublishingConfiguration as CPC
from rt_5gms_as.openapi_5g.apis.default_api import router
from rt_5gms_as.server import M3Server

from tests.unit.test_context import CONFIG
from rt_5gms_as.proxies.openresty import OpenRestyWebProxy
from tests.unit.test_reload_failure import FakeProxy, PEM, bare_proxy

IF1 = 'http://dashif.org/ingest/v1.2/interface-1'
IF2 = 'http://dashif.org/ingest/v1.2/interface-2'
PULL_EGEST = 'urn:3gpp:5gms:content-protocol:http-pull'


def cpc_dict(**changes):
    '''A Content Publishing Configuration of the M3 API (TS 26.512 clause 9.5.3): one contribution by push at M4u, egest by pull at M2u'''
    cpc = {'name': 'uplink', 'externalServiceId': 'com.example.up',
           'contributionConfigurations': [{'contributionId': 'c1', 'mode': 'PUSH', 'canonicalDomainName': 'up.example.net',
                                           'baseURL': 'http://up.example.net/m4u/ps1/'}],
           'egestConfiguration': {'mode': 'PULL', 'protocol': PULL_EGEST, 'baseURL': 'http://as.example.net/m2u/ps1/'}}
    cpc.update(changes)
    return cpc


def cpc(**changes):
    return CPC.model_validate(cpc_dict(**changes))


class PublishingProxy(FakeProxy):
    '''A web proxy that does not apply the Content Publishing Configurations itself: the purge gives what was set in _purged_'''
    purged = 0

    async def purgeContentPublishing(self, resource_id, pattern):
        return self.purged

    async def purgeContentPublishingAll(self, resource_id):
        return 0


def request(path, content_type='application/json', payload=None, raw_body=None):
    async def body():
        return b''

    async def json():
        return payload
    return types.SimpleNamespace(url=types.SimpleNamespace(path=M3_PATH_PREFIX + path), headers={'content-type': content_type} if content_type else {}, body=body, json=json,
                                 state=types.SimpleNamespace(raw_body=raw_body))


class Fixture(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.config = os.path.join(self.dir.name, 'as.conf')
        with open(self.config, 'w') as fh:
            fh.write(CONFIG.format(d=self.dir.name))
        self.ctx = Context(self.config)
        self.ctx.setAppLog(logging.getLogger('test'))
        self.server = M3Server()
        self.server.setContext(self.ctx)
        self.proxy = PublishingProxy((True,))
        self.ctx.setWebProxy(self.proxy)

    def outcome(self, call, *args, **kwargs):
        '''The status code of the answer (the handlers answer by exception, a plain return is 200) and what was answered'''
        try:
            result = asyncio.run(call(*args, **kwargs))
        except (ProblemException, NoProblemException) as caught:
            return caught.status_code, caught
        return 200, result

    def create(self, name='p1', body=None, **changes):
        return self.outcome(self.server.create_content_publishing_configuration, name, body if body is not None else cpc(**changes),
                            request=request('/content-publishing-configurations/' + name))[0]


class CreateAndEnumerate(Fixture):
    def test_a_configuration_is_created_once_1725cfdbadf8_and_listed_c9e2839d91d1(self):
        # clause 4.5.5.2: a JSON array of the identifiers, empty if there are none (the collection is flat, 7bb90716c1ec, and the resources in it are
        # configured by these operations, d10d90c3bc10); clause 4.5.5.3: 201, and 409 if the resource exists
        self.assertEqual(self.outcome(self.server.enumerate_content_publishing_configurations, request=request('/content-publishing-configurations', None))[1], [])
        self.assertEqual(self.create('p1'), 201)
        self.assertEqual(self.create('p2'), 201)
        self.assertEqual(sorted(asyncio.run(self.server.enumerate_content_publishing_configurations(request=request('/content-publishing-configurations', None)))), ['p1', 'p2'])
        self.assertEqual(self.create('p1'), 409)

    def test_the_answer_of_a_create_has_no_body_and_the_location_f6df4c88a96a(self):
        status, answer = self.outcome(self.server.create_content_publishing_configuration, 'p1', cpc(), request=request('/content-publishing-configurations/p1'))
        self.assertEqual(status, 201)
        self.assertEqual(answer.body, '')
        self.assertIn('Location', answer.headers)

    def test_a_destroyed_identifier_is_gone_and_cannot_be_created_again_a6d86e150cbf(self):
        self.assertEqual(self.create('p1'), 201)
        self.assertEqual(self.outcome(self.server.destroy_content_publishing_configuration, 'p1', request=request('/content-publishing-configurations/p1', None))[0], 204)
        self.assertEqual(self.create('p1'), 410)
        self.assertTrue(Context(self.config).wasContentPublishingConfigurationDestroyed('p1'))

    def test_a_reference_that_is_not_there_is_400_and_leaves_nothing(self):
        for changes in ({'contributionConfigurations': [dict(cpc_dict()['contributionConfigurations'][0], certificateId='nothing')]},
                        {'contributionConfigurations': [dict(cpc_dict()['contributionConfigurations'][0], contentPreparationTemplateId='nothing')]}):
            with self.subTest(changes=changes):
                self.assertEqual(self.create('p1', **changes), 400)
                self.assertFalse(self.ctx.haveContentPublishingConfiguration('p1'))
                self.assertFalse(self.ctx.wasContentPublishingConfigurationDestroyed('p1'))

    def test_what_the_proxy_cannot_apply_is_500_and_leaves_nothing(self):
        self.ctx.setWebProxy(PublishingProxy((False,)))
        self.assertEqual(self.create('p1'), 500)
        self.assertFalse(self.ctx.haveContentPublishingConfiguration('p1'))
        self.assertFalse(self.ctx.wasContentPublishingConfigurationDestroyed('p1'))


class ReplaceDestroyState(Fixture):
    def setUp(self):
        super().setUp()
        self.assertEqual(self.create('p1'), 201)

    def replace(self, resource='p1', **changes):
        return self.outcome(self.server.replace_content_publishing_configuration, resource, cpc(**changes), request=request('/content-publishing-configurations/' + resource))[0]

    def test_a_replacement_is_200_468d67fbfacc_and_an_identical_one_is_204_b583fd8b5a10(self):
        # clause 4.5.5.5: 200 with an empty body, 204 for a "no-op"
        self.assertEqual(self.replace(), 204)
        self.assertEqual(self.replace(name='changed'), 200)
        self.assertEqual(self.ctx.findContentPublishingConfiguration('p1').name, 'changed')
        self.assertEqual(self.replace(name='changed'), 204)

    def test_a_reference_that_is_not_there_is_400_and_the_state_stays_8830eb65dbc5(self):
        bad = [dict(cpc_dict()['contributionConfigurations'][0], certificateId='nothing')]
        self.assertEqual(self.replace(contributionConfigurations=bad), 400)
        self.assertEqual(self.ctx.findContentPublishingConfiguration('p1').name, 'uplink')

    def test_a_resource_that_is_not_there_is_404_and_a_destroyed_one_410_4276903fd6ee_2b1e3c742fec(self):
        # clauses 4.5.5.5 to 4.5.5.8: 410 for a resource that was destroyed, otherwise 404
        self.assertEqual(self.replace('p9'), 404)
        self.assertEqual(self.outcome(self.server.destroy_content_publishing_configuration, 'p1', request=request('/content-publishing-configurations/p1', None))[0], 204)
        self.assertEqual(self.replace('p1'), 410)
        for call, args in ((self.server.destroy_content_publishing_configuration, ()), (self.server.interrogate_content_publishing_configuration_state, ()),
                           (self.server.modify_content_publishing_configuration_state, (True,))):
            self.assertEqual(self.outcome(call, 'p1', *args, request=request('/content-publishing-configurations/p1/active'))[0], 410)
            self.assertEqual(self.outcome(call, 'p9', *args, request=request('/content-publishing-configurations/p9/active'))[0], 404)

    def test_destroy_is_204_536618639e96(self):
        self.assertEqual(self.outcome(self.server.destroy_content_publishing_configuration, 'p1', request=request('/content-publishing-configurations/p1', None))[0], 204)
        self.assertFalse(self.ctx.haveContentPublishingConfiguration('p1'))

    def test_the_state_is_a_boolean_4f07750793f6_and_it_changes_at_once_794808cbf084(self):
        # clauses 4.5.5.7 and 4.5.5.8: true for active and false for inactive; 204 also when it is in the desired state already
        state = lambda: asyncio.run(self.server.interrogate_content_publishing_configuration_state('p1', request=request('/content-publishing-configurations/p1/active', None)))
        modify = lambda value: self.outcome(self.server.modify_content_publishing_configuration_state, 'p1', value,
                                            request=request('/content-publishing-configurations/p1/active', payload=value))[0]
        self.assertIs(state(), True)
        self.assertEqual(modify(True), 204)
        self.assertEqual(modify(False), 204)
        self.assertIs(state(), False)
        self.assertEqual(modify(False), 204)
        self.assertEqual(modify(True), 204)
        self.assertIs(state(), True)

    def test_a_state_that_the_proxy_cannot_apply_is_not_kept(self):
        self.ctx.setWebProxy(PublishingProxy((False,)))
        status = self.outcome(self.server.modify_content_publishing_configuration_state, 'p1', False,
                              request=request('/content-publishing-configurations/p1/active', payload=False))[0]
        self.assertEqual(status, 500)
        self.assertTrue(self.ctx.isContentPublishingConfigurationActive('p1'))


class Purge(Fixture):
    PATH = '/content-publishing-configurations/p1/purge'

    def purge(self, pattern, resource='p1', raw=None, content_type='application/x-www-form-urlencoded'):
        path = self.PATH.replace('p1', resource)
        body = raw if raw is not None else ('pattern=' + pattern).encode()
        return self.outcome(self.server.purge_content_publishing_cache, resource, pattern, request=request(path, content_type, raw_body=body))

    def setUp(self):
        super().setUp()
        self.assertEqual(self.create('p1'), 201)

    def test_the_answer_is_the_number_purged_c9e2839d91d1(self):
        # clause 4.5.5.9: "the 5GMSu AS shall return an HTTP 200 (OK) response. The resource body should indicate the total number of cache entries purged"
        self.proxy.purged = 3
        self.assertEqual(self.purge('.*'), (200, 3))

    def test_nothing_purged_is_204_with_an_empty_body_dd6143a1e6ff(self):
        status, answer = self.purge('nothing')
        self.assertEqual(status, 204)
        self.assertEqual(answer.body, '')

    def test_a_body_or_an_expression_that_is_malformed_is_400_5c13f3c83724(self):
        for raw in (b'pattern=%zz', b'pattern=a&other=b', b'other=a', b'pattern', b'pattern='):
            with self.subTest(raw=raw):
                self.assertEqual(self.purge('' if raw == b'pattern=' else None, raw=raw)[0], 400)

    def test_an_expression_that_does_not_compile_is_400_5c13f3c83724(self):
        class Refusing(PublishingProxy):
            async def purgeContentPublishing(self, resource_id, pattern):
                import regex
                regex.compile(pattern)
        self.ctx.setWebProxy(Refusing((True,)))
        self.assertEqual(self.purge('(')[0], 400)

    def test_a_resource_that_is_not_there_is_404_and_a_destroyed_one_410(self):
        self.assertEqual(self.purge('.*', resource='p9')[0], 404)
        self.ctx.deleteContentPublishingConfiguration('p1')
        self.assertEqual(self.purge('.*')[0], 410)

    def test_the_body_is_form_urlencoded(self):
        self.assertEqual(self.purge('.*', content_type='application/json')[0], 415)


class PurgeOfTheStore(Fixture):
    '''The objects that the contributions put in the store are the media resources at the egest base URL (TS 26.510 V19.2.0 clause 5.2.9.6)'''
    def setUp(self):
        super().setUp()
        self.assertEqual(self.create('p1'), 201)
        self.objects = os.path.join(self.ctx.publishingDir(), 'p1', 'objects')
        for name in ('a/seg1.m4s', 'a/seg2.m4s', 'live.mpd'):
            os.makedirs(os.path.dirname(os.path.join(self.objects, name)), exist_ok=True)
            with open(os.path.join(self.objects, name), 'w') as fh:
                fh.write(name)
        self.proxy = bare_proxy(OpenRestyWebProxy, self.ctx)

    def left(self):
        return sorted(os.path.relpath(os.path.join(d, f), self.objects) for d, _, files in os.walk(self.objects) for f in files)

    def test_the_media_resources_whose_url_matches_are_purged_c9e2839d91d1(self):
        self.assertEqual(asyncio.run(self.proxy.purgeContentPublishing('p1', r'\.m4s$')), 2)
        self.assertEqual(self.left(), ['live.mpd'])

    def test_the_expression_is_searched_for_in_the_path_of_the_egest_url_dd6143a1e6ff(self):
        self.assertEqual(asyncio.run(self.proxy.purgeContentPublishing('p1', '^/m2u/ps1/a/seg1')), 1)
        self.assertEqual(asyncio.run(self.proxy.purgeContentPublishing('p1', 'nothing')), 0)
        self.assertEqual(self.left(), ['a/seg2.m4s', 'live.mpd'])

    def test_an_expression_that_does_not_compile_raises_the_error_that_is_400_5c13f3c83724(self):
        import regex
        with self.assertRaises(regex.error):
            asyncio.run(self.proxy.purgeContentPublishing('p1', '('))
        self.assertEqual(len(self.left()), 3)

    def test_destroying_the_configuration_removes_its_objects(self):
        asyncio.run(self.proxy.purgeContentPublishingAll('p1'))
        self.assertFalse(os.path.exists(os.path.join(self.ctx.publishingDir(), 'p1')))


class Refusals(Fixture):
    '''A Content Publishing Configuration that is acceptable but that this AS cannot realise is refused with 500 and leaves nothing (the OpenAPI response table)'''
    def contribution(self, **changes):
        return [dict(cpc_dict()['contributionConfigurations'][0], **changes)]

    def egest(self, **changes):
        return dict(cpc_dict()['egestConfiguration'], **changes)

    def test_what_the_text_gives_this_as_no_way_to_realise_is_500(self):
        # e0a0aaa6949a: a contribution configuration that is to be realised as EAS instances cannot be provisioned in this AS (no Edge Resources Configuration)
        self.ctx.addCertificate('cert1', PEM)
        for what, changes in (('edge resources', {'contributionConfigurations': self.contribution(edgeResourcesConfigurationId='edge1')}),
                              ('a contribution protocol that is not DASH-IF interface 1', {'contributionConfigurations': self.contribution(
                                  entryPoint={'relativePath': 'm.mpd', 'protocol': 'urn:example:other'})}),
                              ('https without a certificate', {'contributionConfigurations': self.contribution(baseURL='https://up.example.net/m4u/ps1/')}),
                              ('an https egest', {'egestConfiguration': self.egest(baseURL='https://as.example.net/m2u/ps1/')}),
                              ('an egest protocol that is not known', {'egestConfiguration': self.egest(protocol='urn:example:other')}),
                              ('the low-latency pull egest of stored objects', {'egestConfiguration': self.egest(protocol='urn:3gpp:5gms:content-protocol:http-ll-pull')})):
            with self.subTest(what):
                self.assertEqual(self.create('p1', **changes), 500)
                self.assertFalse(self.ctx.haveContentPublishingConfiguration('p1'))
                self.assertFalse(self.ctx.wasContentPublishingConfigurationDestroyed('p1'))

    def test_what_cannot_be_a_configuration_is_400_and_a_500_does_not_hide_it(self):
        # clause 5.2.9.2 of TS 26.510 V19.2.0: the 500 is for a request that is acceptable; each one below has an https egest or an edge reference, which would
        # be a 500 on its own
        refused = {'edgeResourcesConfigurationId': 'edge1'}
        for number, (what, changes) in enumerate((
                ('a base URL with a query', {'contributionConfigurations': self.contribution(baseURL='http://up.example.net/m4u/?a=b', **refused)}),
                ('a canonical domain name that is not a host name', {'contributionConfigurations': self.contribution(canonicalDomainName='up example', **refused)}),
                ('no canonical domain name for a contribution by push', {'contributionConfigurations': [
                    {k: v for k, v in self.contribution(**refused)[0].items() if k != 'canonicalDomainName'}]}),
                ('two contributions with one identifier', {'contributionConfigurations': self.contribution(**refused) + self.contribution(baseURL='http://up.example.net/m4u/ps2/')}),
                ('caching configurations of an egest by push', {'egestConfiguration': self.egest(mode='PUSH', cachingConfigurations=[
                    {'urlPatternFilter': '.*', 'cachingDirectives': {'maxAge': 5}}]), 'contributionConfigurations': self.contribution(**refused)}),
                ('no contribution at all', {'contributionConfigurations': []}),
                ('an entry point with a contentType and a protocol', {'egestConfiguration': self.egest(
                    entryPoint={'relativePath': 'm.mpd', 'contentType': 'application/dash+xml', 'protocol': 'urn:x'}), 'contributionConfigurations': self.contribution(**refused)}),
                ('a relative path that leaves the base URL', {'egestConfiguration': self.egest(
                    entryPoint={'relativePath': '../m.mpd', 'contentType': 'application/dash+xml'}), 'contributionConfigurations': self.contribution(**refused)}))):
            with self.subTest(what):
                name = 'p%d' % number
                self.assertEqual(self.create(name, **changes), 400)
                self.assertFalse(self.ctx.haveContentPublishingConfiguration(name))
                self.assertFalse(self.ctx.wasContentPublishingConfigurationDestroyed(name))


class EdgeEnabled(Fixture):
    '''e0a0aaa6949a: an AS that is an EAS (the section 5gms_as.edge names an EES) can realise a contribution configuration as EAS instances'''
    def test_an_edge_enabled_as_accepts_the_edge_resources_configuration_e0a0aaa6949a(self):
        contribution = [dict(cpc_dict()['contributionConfigurations'][0], edgeResourcesConfigurationId='edge1')]
        self.assertEqual(self.create('p1', contributionConfigurations=contribution), 500)
        self.assertFalse(self.ctx.haveContentPublishingConfiguration('p1'))
        with open(self.config, 'a') as fh:
            fh.write('\n[5gms_as.edge]\nees_url = https://ees.example.net/\neas_id = urn:example:5gms-as\nendpoint_fqdn = as1.edge.example.net\n')
        self.ctx = Context(self.config)
        self.ctx.setAppLog(logging.getLogger('test'))
        self.server.setContext(self.ctx)
        self.ctx.setWebProxy(self.proxy)
        self.assertTrue(self.ctx.edgeEnabled())
        self.assertEqual(self.create('p1', contributionConfigurations=contribution), 201)
        self.assertTrue(self.ctx.haveContentPublishingConfiguration('p1'))


class RealisationBase(Fixture):
    def realise(self):
        proxy = bare_proxy(OpenRestyWebProxy, self.ctx)
        servers = {}
        self.assertTrue(proxy._addPublishingConfigurations(servers, True, None))
        return servers, '\n'.join(asyncio.run(server.config(2)) for server in servers.values())

    def ingest_json(self, text, location):
        start = text.index('pushingest.cfg("', text.index(location)) 
        return json.loads(text[text.index('[==[', start) + 4:text.index(']==]', start)])


class Realisation(RealisationBase):
    '''What the AS gives the web proxy to realise: the servers and locations of the active configurations'''
    def test_the_contribution_is_received_at_its_base_url_by_interface_1_afb0dacc60d8_and_published_at_the_egest_base_url_f3c6e608aea3(self):
        # clause 8.5: "In the absence of content preparation, the 5GMSu AS shall publish media resources by replacing the prefix ContributionConfiguration.baseURL
        # of its URL at M4u with that of the corresponding EgestConfiguration.baseURL."
        self.assertEqual(self.create('p1'), 201)
        servers, text = self.realise()
        objects = os.path.join(self.ctx.publishingDir(), 'p1', 'objects')
        meta = os.path.join(self.ctx.publishingDir(), 'p1', 'meta')
        self.assertIn('server_name up.example.net;', text)
        self.assertIn('server_name as.example.net;', text)
        ingest = self.ingest_json(text, 'location "/m4u/ps1/"')
        # the objects below the contribution baseURL go to the store without a path rewrite rule, which the egest location serves below its baseURL
        self.assertEqual(ingest['prefix'], '/m4u/ps1/')
        self.assertEqual(ingest['distributions'], [{'dir': objects, 'rules': [], 'meta': meta}])
        self.assertEqual((ingest['check_init'], ingest['check_types'], ingest['delete']), (True, False, False))
        self.assertIn('location /m2u/ps1/ {\n    alias %s/;' % objects, text.replace('\n  ', '\n'))

    def test_a_deactivated_configuration_is_not_realised_and_a_destroyed_one_is_not_either(self):
        self.assertEqual(self.create('p1'), 201)
        self.assertEqual(self.outcome(self.server.modify_content_publishing_configuration_state, 'p1', False, request=request('/content-publishing-configurations/p1/active', payload=False))[0], 204)
        self.assertEqual(self.realise()[0], {})
        self.ctx.setContentPublishingConfigurationActive('p1', True)
        self.assertNotEqual(self.realise()[0], {})
        self.ctx.deleteContentPublishingConfiguration('p1')
        self.assertEqual(self.realise()[0], {})

    def test_the_certificate_of_a_contribution_is_the_server_certificate_of_its_host_7220261d36e3(self):
        # table 8.9.3.1-1 certificateId: "In the case of push-based content contribution (content contribution mode is set to PUSH), the referenced
        # certificate shall be presented as a server certificate to the contributing Media Client at reference point M4"
        self.ctx.addCertificate('cert1', PEM)
        contribution = [dict(cpc_dict()['contributionConfigurations'][0], certificateId='cert1', baseURL='https://up.example.net/m4u/ps1/')]
        self.assertEqual(self.create('p1', contributionConfigurations=contribution), 201)
        servers, text = self.realise()
        certificate = self.ctx.getCertificateFilename('cert1')
        self.assertIn('ssl_certificate %s;' % certificate, text)
        self.assertIn('listen 443 ssl;', text)
        # the egest host has none
        self.assertEqual(sorted(s.certificate_file or '' for s in servers.values()), ['', certificate])
        # a certificate that a configuration uses is not destroyed
        self.assertEqual(self.outcome(self.server.destroy_server_certificate, 'cert1', request=request('/certificates/cert1', None))[0], 409)

    def test_a_domain_name_alias_is_a_name_of_the_contribution_server(self):
        self.ctx.addCertificate('cert1', PEM)
        contribution = [dict(cpc_dict()['contributionConfigurations'][0], certificateId='cert1', domainNameAlias='alias.example.net')]
        self.assertEqual(self.create('p1', contributionConfigurations=contribution), 201)
        text = self.realise()[1]
        self.assertTrue(any('server_name' in line and 'up.example.net' in line and 'alias.example.net' in line for line in text.split('\n')))

    def test_two_contributions_have_their_own_endpoints_and_share_the_store(self):
        second = dict(cpc_dict()['contributionConfigurations'][0], contributionId='c2', baseURL='http://up2.example.net/other/', canonicalDomainName='up2.example.net')
        self.assertEqual(self.create('p1', contributionConfigurations=cpc_dict()['contributionConfigurations'] + [second]), 201)
        text = self.realise()[1]
        objects = os.path.join(self.ctx.publishingDir(), 'p1', 'objects')
        meta = os.path.join(self.ctx.publishingDir(), 'p1', 'meta')
        self.assertEqual(self.ingest_json(text, 'location "/other/"')['distributions'], [{'dir': objects, 'rules': [], 'meta': meta}])
        self.assertEqual(self.ingest_json(text, 'location "/m4u/ps1/"')['distributions'], [{'dir': objects, 'rules': [], 'meta': meta}])

    def test_the_token_of_a_publishing_configuration_is_not_that_of_a_hosting_configuration(self):
        # an identifier of a Content Hosting Configuration is written percent-encoded, so that it has no colon
        from rt_5gms_as.proxies.openresty import publishing_token
        from rt_5gms_as.utils import encode_resource_id
        self.assertEqual(publishing_token('p1'), 'cpc:p1')
        self.assertNotEqual(publishing_token('x'), encode_resource_id('cpc:x'))
        self.assertNotIn(':', encode_resource_id('cpc:x'))


CACHING = [{'urlPatternFilter': r'^.*\.m4s$', 'cachingDirectives': {'maxAge': 60, 'statusCodeFilters': [200]}},
           {'urlPatternFilter': r'\.mpd$', 'cachingDirectives': {'noCache': True}},
           {'urlPatternFilter': 'init', 'cachingDirectives': {'maxAge': 3600}}]


class Caching(RealisationBase):
    '''The caching directives of the egest configuration (TS 26.510 V19.2.0 table 8.9.3.1-1, cachingConfigurations) apply at the egest baseURL'''
    def rules(self, text):
        start = text.index('pushingest.cfg("cpc:p1:/m2u/ps1/:rules", [==[') + len('pushingest.cfg("cpc:p1:/m2u/ps1/:rules", [==[')
        return json.loads(text[start:text.index(']==]', start)])

    def test_the_url_pattern_filters_are_regular_expressions_that_the_proxy_matches_in_order_e3aec8beb012(self):
        # table 8.9.3.1-1: "The format of the pattern shall be a regular expression", and the first one that applies to a resource is the one
        self.assertEqual(self.create('p1', egestConfiguration=dict(cpc_dict()['egestConfiguration'], cachingConfigurations=CACHING)), 201)
        rules = self.rules(self.realise()[1])
        self.assertEqual([rule['pattern'] for rule in rules], ['^/m2u/ps1' + r'.*\.m4s$', r'\.mpd$', 'init'])

    def test_a_pattern_that_is_not_a_regular_expression_is_400_e3aec8beb012(self):
        for number, pattern in enumerate(('(', 'a"b', 'a\\')):
            with self.subTest(pattern):
                caching = [{'urlPatternFilter': pattern, 'cachingDirectives': {'maxAge': 1}}]
                self.assertEqual(self.create('q%d' % number, egestConfiguration=dict(cpc_dict()['egestConfiguration'], cachingConfigurations=caching)), 400)

    def test_the_directives_are_given_to_the_proxy_with_the_status_codes_they_apply_to_04a1a5e458f6(self):
        self.assertEqual(self.create('p1', egestConfiguration=dict(cpc_dict()['egestConfiguration'], cachingConfigurations=CACHING)), 201)
        rules = self.rules(self.realise()[1])
        self.assertEqual(rules[0], {'pattern': rules[0]['pattern'], 'noCache': False, 'maxAge': 60, 'codes': {'200': True}})
        self.assertEqual(rules[1], {'pattern': r'\.mpd$', 'noCache': True})
        self.assertEqual(rules[2], {'pattern': 'init', 'noCache': False, 'maxAge': 3600})

    def test_the_lifetime_that_the_streamer_gave_an_object_is_kept_and_read_with_the_directives_04a1a5e458f6(self):
        # "Any caching directives set by the Media Streamer on content contributed at a reference point M4 service location which define a shorter
        # lifetime for the content shall take precedence over these parameters": the endpoint of the contribution keeps what the request had in the folder
        # meta and the egest location reads it from there (pushingest.lua)
        self.assertEqual(self.create('p1', egestConfiguration=dict(cpc_dict()['egestConfiguration'], cachingConfigurations=CACHING)), 201)
        text = self.realise()[1]
        meta = os.path.join(self.ctx.publishingDir(), 'p1', 'meta')
        self.assertIn('"%s", "/m2u/ps1/")' % meta, text)
        self.assertEqual(self.ingest_json(text, 'location "/m4u/ps1/"')['distributions'][0]['meta'], meta)

    def test_the_no_cache_flag_and_the_max_age_are_those_of_the_rule_4ed661647e1b_e383c0d69420(self):
        # noCache true: marked as not to be cached when served at M2u; maxAge: the time-to-live signalled, counted from the contribution (pushingest.response)
        self.assertEqual(self.create('p1', egestConfiguration=dict(cpc_dict()['egestConfiguration'], cachingConfigurations=CACHING)), 201)
        rules = self.rules(self.realise()[1])
        self.assertTrue(rules[1]['noCache'])
        self.assertEqual((rules[0]['noCache'], rules[0]['maxAge']), (False, 60))


PUSH_EGEST = {'mode': 'PUSH', 'protocol': IF1, 'baseURL': 'http://ap.example.net/ingest/up1/'}


class EgestByPush(RealisationBase):
    '''Egest by the DASH-IF push protocol (TS 26.512 V19.3.0 clause 8.6): the AS publishes each contributed object to the egest baseURL'''
    def distributions(self, text, location='location "/m4u/ps1/"'):
        return self.ingest_json(text, location)['distributions']

    def test_an_egest_by_interface_1_is_a_configuration_this_as_realises_8658e710eb90(self):
        # clause 8.6: "If EgestConfiguration.protocol is set to http://dashif.org/ingest/v1.2/interface-1 or http://dashif.org/ingest/v1.2/interface-2 in the
        # Content Publishing Configuration, media resources shall be published by the 5GMSu AS to the 5GMSu Application Provider at reference point M2u or
        # to an upstream 5GMSu AS at reference point M10u as specified in the DASH-IF Live Media Ingest specification [3]."
        self.assertEqual(self.create('p1', egestConfiguration=PUSH_EGEST), 201)
        self.assertTrue(self.ctx.haveContentPublishingConfiguration('p1'))

    def test_each_object_is_published_with_the_method_put_to_the_egest_base_url_f3c6e608aea3_8658e710eb90(self):
        # clause 8.6: "each media resource uploaded at reference point M4u shall be published to the 5GMSu Application Provider at the URL formed by replacing
        # the prefix ContributionConfiguration.baseURL of its URL at M4u with that of the corresponding EgestConfiguration.baseURL"; clause 5.1: "push-based and
        # initiated by the 5GMSu AS using the HTTP PUT method"
        self.assertEqual(self.create('p1', egestConfiguration=PUSH_EGEST), 201)
        servers, text = self.realise()
        self.assertEqual(self.distributions(text), [{'url': 'http://ap.example.net/ingest/up1/', 'rules': [], 'method': 'PUT'}])
        # nothing is stored or served here: no server of the egest host, and no store of objects
        self.assertNotIn('ap.example.net;', text)
        self.assertNotIn('alias', text)
        self.assertEqual(sorted(name for server in servers.values() for name in server.hostnames), ['up.example.net'])

    def test_the_contribution_endpoint_is_a_media_streamer_entry_read_with_get_29db08973406(self):
        # TS 26.512 V19.3.0 clause 5.6.1: "The Media Streamer shall send an HTTP GET message to the 5GMSu AS including the URL of the Media Streamer Entry
        # resource." implementation choice (the specification is silent): the contribution baseURL and the entry point document of the contribution
        # configuration are the entry; the web proxy is told which (see pushingest.lua)
        contribution = [dict(cpc_dict()['contributionConfigurations'][0], entryPoint={'relativePath': 'in/manifest.mpd', 'contentType': 'application/dash+xml'})]
        self.assertEqual(self.create('p1', contributionConfigurations=contribution, egestConfiguration=PUSH_EGEST), 201)
        config = self.ingest_json(self.realise()[1], 'location "/m4u/ps1/"')
        self.assertTrue(config['streamer_entry'])
        self.assertEqual(config['entry'], 'in/manifest.mpd')
        self.assertEqual(config['entry_type'], 'application/dash+xml')

    def test_a_contribution_without_an_entry_point_document_has_the_endpoint_only_29db08973406(self):
        self.assertEqual(self.create('p1', egestConfiguration=PUSH_EGEST), 201)
        config = self.ingest_json(self.realise()[1], 'location "/m4u/ps1/"')
        self.assertTrue(config['streamer_entry'])
        self.assertNotIn('entry', config)
        # the ingest of a hosting configuration (M2d) is not a Media Streamer Entry: a GET there stays refused
        from rt_5gms_as.proxies.openresty import OpenRestyPushIngestConfig
        self.assertFalse(OpenRestyPushIngestConfig(self.ctx, '/ingest/', 'ps9', self.dir.name, IF1).streamer_entry)

    def test_a_push_distribution_of_a_hosting_configuration_keeps_the_method_post(self):
        proxy = bare_proxy(OpenRestyWebProxy, self.ctx)
        from rt_5gms_as.proxies.openresty import OpenRestyPushIngestConfig
        ingest = OpenRestyPushIngestConfig(self.ctx, '/ingest/', 'ps1', self.dir.name, IF1)
        ingest.addPushDistribution('http://downstream.example.net/in', [])
        self.assertEqual(ingest.distributions, [{'url': 'http://downstream.example.net/in/', 'rules': []}])

    def test_the_entry_point_that_was_contributed_is_published_at_the_egest_entry_point_3046329d3772(self):
        # clause 8.6: "If the 5GMSu Application Provider has provisioned an egest Media Entry Point, and if such document has been contributed to or produced by
        # 5GMSu AS, the 5GMSu AS shall publish this document to the URL formed by the concatenation of EgestConfiguration.baseURL with
        # EgestConfiguration.entryPoint.relativePath, as specified in table 8.9.3.1-1 of TS 26.510 [56]."
        contribution = [dict(cpc_dict()['contributionConfigurations'][0], entryPoint={'relativePath': 'in/manifest.mpd', 'contentType': 'application/dash+xml'})]
        egest = dict(PUSH_EGEST, entryPoint={'relativePath': 'live/main.mpd', 'contentType': 'application/dash+xml'})
        self.assertEqual(self.create('p1', contributionConfigurations=contribution, egestConfiguration=egest), 201)
        distribution = self.distributions(self.realise()[1])[0]
        self.assertEqual(distribution['rules'], [[r'^/m4u/ps1/in/manifest\.mpd$', '/m4u/ps1/live/main.mpd']])
        # the other objects keep their path below the base URL (the rule applies to the entry point only)
        import re
        self.assertIsNone(re.match(distribution['rules'][0][0], '/m4u/ps1/in/manifest.mpd.old'))
        self.assertIsNone(re.match(distribution['rules'][0][0], '/m4u/ps1/in/manifestxmpd'))

    def test_without_a_contributed_or_provisioned_entry_point_the_prefix_is_replaced_alone_3046329d3772(self):
        for number, (name, contribution_point, egest_point) in enumerate((('only the egest has one', None, {'relativePath': 'live/main.mpd', 'contentType': 'application/dash+xml'}),
                                                      ('only the contribution has one', {'relativePath': 'in/manifest.mpd', 'contentType': 'application/dash+xml'}, None),
                                                      ('both are the same', {'relativePath': 'a/m.mpd', 'contentType': 'application/dash+xml'},
                                                       {'relativePath': 'a/m.mpd', 'contentType': 'application/dash+xml'}))):
            with self.subTest(name):
                contribution = [dict(cpc_dict()['contributionConfigurations'][0])]
                if contribution_point is not None:
                    contribution[0]['entryPoint'] = contribution_point
                egest = dict(PUSH_EGEST)
                if egest_point is not None:
                    egest['entryPoint'] = egest_point
                self.assertEqual(self.create('p%d' % number, contributionConfigurations=contribution, egestConfiguration=egest), 201)
                self.assertEqual(self.distributions(self.realise()[1])[0]['rules'], [])
                self.ctx.setContentPublishingConfigurationActive('p%d' % number, False)

    def test_each_contribution_has_its_own_entry_point_rule_3046329d3772(self):
        first = dict(cpc_dict()['contributionConfigurations'][0], entryPoint={'relativePath': 'a.mpd', 'contentType': 'application/dash+xml'})
        second = dict(first, contributionId='c2', baseURL='http://up2.example.net/other/', canonicalDomainName='up2.example.net', entryPoint={'relativePath': 'b/c.mpd', 'contentType': 'application/dash+xml'})
        egest = dict(PUSH_EGEST, entryPoint={'relativePath': 'main.mpd', 'contentType': 'application/dash+xml'})
        self.assertEqual(self.create('p1', contributionConfigurations=[first, second], egestConfiguration=egest), 201)
        text = self.realise()[1]
        self.assertEqual(self.distributions(text)[0]['rules'], [[r'^/m4u/ps1/a\.mpd$', '/m4u/ps1/main.mpd']])
        self.assertEqual(self.distributions(text, 'location "/other/"')[0]['rules'], [[r'^/other/b/c\.mpd$', '/other/main.mpd']])

    def test_what_this_as_cannot_publish_is_500_and_leaves_nothing(self):
        for what, egest in (('interface 2: no DASH presentation manifest is produced', dict(PUSH_EGEST, protocol=IF2)),
                            ('an egest baseURL with https', dict(PUSH_EGEST, baseURL='https://ap.example.net/ingest/up1/')),
                            ('a protocol that is not for push', dict(PUSH_EGEST, protocol=PULL_EGEST))):
            with self.subTest(what):
                self.assertEqual(self.create('p1', egestConfiguration=egest), 500)
                self.assertFalse(self.ctx.haveContentPublishingConfiguration('p1'))


DOWN_EGEST = 'http://down.example.net/m2u/down1/'
UP_EGEST = {'mode': 'PULL', 'protocol': PULL_EGEST, 'baseURL': 'http://as.example.net/m2u/up1/'}


def pulling(**changes):
    '''A Content Publishing Configuration whose only contribution is pulled from a downstream AS at M10u (TS 26.510 V19.2.0 clause 5.2.9.2): its baseURL is the
    egest baseURL of the downstream configuration, nominated by the Application Provider'''
    return dict({'contributionConfigurations': [{'contributionId': 'c1', 'mode': 'PULL', 'baseURL': DOWN_EGEST}], 'egestConfiguration': UP_EGEST}, **changes)


class PullContribution(RealisationBase):
    '''The contribution from a downstream AS by pull at M10u (TS 26.510 V19.2.0 clause 5.2.9.2, TS 26.512 V19.3.0 clause 8.5): the AS pulls what is requested at
    its egest baseURL from the contribution baseURL'''
    def test_a_contribution_by_pull_is_a_configuration_this_as_realises_efb421e8d041(self):
        # clause 5.2.9.2: "It shall use the pull-based content egest method, i.e., the EgestConfiguration.mode attribute is set to PULL, and it shall contain
        # at least one contribution configuration intended to serve the downstream Media AS at reference point M10. This contribution configuration shall use
        # the pull-based content contribution method, i.e., the ContributionConfiguration.mode shall be set to PULL."
        self.assertEqual(self.create('p1', **pulling()), 201)
        self.assertTrue(self.ctx.haveContentPublishingConfiguration('p1'))

    def test_what_is_requested_at_the_egest_base_url_is_pulled_from_the_contribution_base_url_efb421e8d041_7929ebd94836(self):
        self.assertEqual(self.create('p1', **pulling()), 201)
        servers, text = self.realise()
        # one server, the one of the egest host: nothing is received and nothing is stored
        self.assertEqual(sorted(name for server in servers.values() for name in server.hostnames), ['as.example.net'])
        self.assertIn('location /m2u/up1/ {', text)
        self.assertIn('set $downstream_prefix_url "%s";' % DOWN_EGEST, text)
        self.assertNotIn('pushingest', text)
        self.assertNotIn('alias', text)
        self.assertFalse(os.path.exists(os.path.join(self.ctx.publishingDir(), 'p1', 'objects')))

    def test_the_certificate_is_presented_to_the_downstream_as_as_a_client_certificate_7220261d36e3(self):
        # table 8.9.3.1-1 certificateId: "In the case of pull-based content contribution (content contribution mode is set to PULL), the referenced
        # certificate shall be presented as a client certificate to the downstream contributing Media AS at reference point M10."
        self.ctx.addCertificate('cert1', PEM)
        contribution = [{'contributionId': 'c1', 'mode': 'PULL', 'baseURL': 'https://down.example.net/m2u/down1/', 'certificateId': 'cert1'}]
        self.assertEqual(self.create('p1', **pulling(contributionConfigurations=contribution)), 201)
        servers, text = self.realise()
        certificate = self.ctx.getCertificateFilename('cert1')
        self.assertIn('proxy_ssl_certificate %s;' % certificate, text)
        self.assertIn('proxy_ssl_certificate_key %s;' % certificate, text)
        self.assertIn('proxy_ssl_server_name on;', text)
        # it is not the server certificate of this AS: the egest host has none
        self.assertEqual([server.certificate_file for server in servers.values()], [None])
        self.assertNotIn('listen 443', text)
        self.assertEqual(self.outcome(self.server.destroy_server_certificate, 'cert1', request=request('/certificates/cert1', None))[0], 409)

    def test_without_a_certificate_no_client_certificate_is_presented_7220261d36e3(self):
        contribution = [{'contributionId': 'c1', 'mode': 'PULL', 'baseURL': 'https://down.example.net/m2u/down1/'}]
        self.assertEqual(self.create('p1', **pulling(contributionConfigurations=contribution)), 201)
        text = self.realise()[1]
        self.assertNotIn('proxy_ssl_certificate', text)
        self.assertIn('set $downstream_prefix_url "https://down.example.net/m2u/down1/";', text)

    def test_a_certificate_that_is_not_there_is_400_7220261d36e3(self):
        contribution = [{'contributionId': 'c1', 'mode': 'PULL', 'baseURL': 'https://down.example.net/m2u/down1/', 'certificateId': 'nothere'}]
        self.assertEqual(self.create('p1', **pulling(contributionConfigurations=contribution)), 400)

    def test_the_caching_configurations_of_the_egest_apply_to_the_content_that_is_pulled_e3aec8beb012_4ed661647e1b_e383c0d69420(self):
        egest = dict(UP_EGEST, cachingConfigurations=[{'urlPatternFilter': r'\.m4s$', 'cachingDirectives': {'maxAge': 60}},
                                                       {'urlPatternFilter': r'\.mpd$', 'cachingDirectives': {'noCache': True}}])
        self.assertEqual(self.create('p1', **pulling(egestConfiguration=egest)), 201)
        text = self.realise()[1]
        self.assertIn('proxy_cache_valid any 60s;', text)
        self.assertIn('add_header Cache-Control "no-cache, no-store, max-age=0" always;', text)

    def test_the_low_latency_egest_is_for_the_content_that_is_pulled(self):
        egest = dict(UP_EGEST, protocol='urn:3gpp:5gms:content-protocol:http-ll-pull')
        self.assertEqual(self.create('p1', **pulling(egestConfiguration=egest)), 201)
        self.assertIn('proxy_buffering off;', self.realise()[1])

    def test_no_media_player_information_is_collected_at_the_egest(self):
        self.assertEqual(self.create('p1', **pulling()), 201)
        text = self.realise()[1]
        self.assertNotIn('m3d_cmcd', text)
        self.assertNotIn('cmcd_response', text)

    def test_what_this_as_cannot_pull_is_500_and_leaves_nothing(self):
        second = {'contributionId': 'c2', 'mode': 'PULL', 'baseURL': 'http://down2.example.net/m2u/down2/'}
        pushed = dict(cpc_dict()['contributionConfigurations'][0], contributionId='c3')
        for what, changes in (('two contributions by pull', pulling(contributionConfigurations=pulling()['contributionConfigurations'] + [second])),
                              ('a contribution by pull and one by push', pulling(contributionConfigurations=pulling()['contributionConfigurations'] + [pushed])),
                              ('a contribution by pull for an egest by push', pulling(egestConfiguration=PUSH_EGEST)),
                              ('a contribution by pull for the interface 1 egest', pulling(egestConfiguration=dict(UP_EGEST, protocol=IF1)))):
            with self.subTest(what):
                self.assertEqual(self.create('p1', **changes), 500)
                self.assertFalse(self.ctx.haveContentPublishingConfiguration('p1'))

    def test_a_contribution_by_pull_has_no_domain_name_of_its_own_efb421e8d041(self):
        # table 8.9.3.1-1: "this property shall be omitted because the Media AS acts as the pulling client in this case"
        contribution = [{'contributionId': 'c1', 'mode': 'PULL', 'baseURL': DOWN_EGEST, 'canonicalDomainName': 'up.example.net'}]
        self.assertEqual(self.create('p1', **pulling(contributionConfigurations=contribution)), 400)


class ServiceChaining(RealisationBase):
    '''Two Content Publishing Configurations that are chained at M10u (TS 26.510 V19.2.0 clause 5.2.9.2): the upstream one is provisioned first for a push, the
    downstream one first for a pull'''
    UP_CONTRIBUTION = 'http://up.example.net/m4u/up1/'

    def upstream(self, **egest):
        contribution = {'contributionId': 'u1', 'mode': 'PUSH', 'canonicalDomainName': 'up.example.net', 'baseURL': self.UP_CONTRIBUTION}
        return {'contributionConfigurations': [contribution], 'egestConfiguration': dict(UP_EGEST, **egest)}

    def downstream_push(self):
        contribution = {'contributionId': 'd1', 'mode': 'PUSH', 'canonicalDomainName': 'down.example.net', 'baseURL': 'http://down.example.net/m4u/down1/'}
        return {'contributionConfigurations': [contribution], 'egestConfiguration': {'mode': 'PUSH', 'protocol': IF1, 'baseURL': self.UP_CONTRIBUTION}}

    def test_a_downstream_as_pushes_to_the_contribution_of_the_upstream_as_36696ee2dab2_2a19ee94f425_de8af5734ca4(self):
        # clause 5.2.9.2: "The upstream Media AS Content Publishing Configuration shall be provisioned first. It may use either the push-based content egest
        # method [...] or the pull-based content egest method"; "The downstream Media AS Content Publishing Configuration shall be provisioned after the
        # upstream Media AS using the push-based content egress method"; "The EgestConfiguration.baseURL property shall be set by the Media Application
        # Provider in the request message body to be the same value as the ContributionConfiguration.baseURL"
        for number, egest in enumerate(({}, {'mode': 'PUSH', 'protocol': IF1, 'baseURL': 'http://ap.example.net/in/up1/'})):
            with self.subTest(egest or 'upstream egest by pull'):
                up, down = 'up%d' % number, 'down%d' % number
                self.assertEqual(self.create(up, **self.upstream(**egest) if egest == {} else dict(self.upstream(), egestConfiguration=egest)), 201)
                self.assertEqual(self.create(down, **self.downstream_push()), 201)
                text = self.realise()[1]
                # the downstream AS publishes by PUT to the contribution baseURL of the upstream AS, which receives it at that baseURL
                self.assertEqual(self.ingest_json(text, 'location "/m4u/down1/"')['distributions'], [{'url': self.UP_CONTRIBUTION, 'rules': [], 'method': 'PUT'}])
                received = self.ingest_json(text, 'location "/m4u/up1/"')['distributions'][0]
                self.assertEqual(('dir' in received, 'url' in received), (egest == {}, egest != {}))
                for name in (up, down):
                    self.ctx.setContentPublishingConfigurationActive(name, False)

    def test_an_upstream_as_pulls_from_the_egest_of_a_downstream_as_7929ebd94836_efb421e8d041(self):
        # clause 5.2.9.2: "The downstream Media AS Content Publishing Configuration shall be provisioned first using the pull-based content egress method"
        down_contribution = {'contributionId': 'd1', 'mode': 'PUSH', 'canonicalDomainName': 'down.example.net', 'baseURL': 'http://down.example.net/m4u/down1/'}
        down_egest = {'mode': 'PULL', 'protocol': PULL_EGEST, 'baseURL': DOWN_EGEST}
        self.assertEqual(self.create('down', contributionConfigurations=[down_contribution], egestConfiguration=down_egest), 201)
        self.assertEqual(self.create('up', **pulling()), 201)
        servers, text = self.realise()
        objects = os.path.join(self.ctx.publishingDir(), 'down', 'objects')
        # the downstream AS serves what it received at its egest baseURL, the upstream AS pulls it from there
        self.assertIn('location /m2u/down1/ {\n    alias %s/;' % objects, text.replace('\n  ', '\n'))
        self.assertIn('set $downstream_prefix_url "%s";' % DOWN_EGEST, text)
        self.assertIn('location /m2u/up1/ {', text)


class TableOfOperations(Fixture):
    '''97089b69cd5e: "Table 9.5.2-1 specifies the operations and the corresponding HTTP methods that are supported by this API" (clause 9.5.2, TS 26.512 V19.3.0)'''
    COLLECTION = '/content-publishing-configurations'
    # operation, sub-resource path, method, the handler of the AS
    TABLE = (('Enumerate Content Publishing Configurations', '', 'GET', 'enumerate_content_publishing_configurations'),
             ('Create Content Publishing Configuration', '/p1', 'POST', 'create_content_publishing_configuration'),
             ('Update Content Publishing Configuration', '/p1', 'PUT', 'replace_content_publishing_configuration'),
             ('Destroy Content Publishing Configuration', '/p1', 'DELETE', 'destroy_content_publishing_configuration'),
             ('(De)activate Content Publishing Configuration', '/p1/active', 'POST', 'modify_content_publishing_configuration_state'),
             ('Interrogate Content Publishing Configuration state', '/p1/active', 'GET', 'interrogate_content_publishing_configuration_state'),
             ('Purge Content Publishing cache', '/p1/purge', 'POST', 'purge_content_publishing_cache'))

    def test_each_operation_of_the_table_is_routed_by_its_method_to_its_handler_97089b69cd5e(self):
        for operation, path, method, handler in self.TABLE:
            with self.subTest(operation):
                routes = [r for r in router.routes if method in r.methods and r.path_regex.match(self.COLLECTION + path)]
                self.assertEqual([r.endpoint.__name__ for r in routes], [handler])
                self.assertTrue(callable(getattr(M3Server, handler)))

    def test_no_other_method_is_supported_on_the_paths_of_the_table_97089b69cd5e(self):
        for path, methods in (('', {'GET'}), ('/p1', {'POST', 'PUT', 'DELETE'}), ('/p1/active', {'GET', 'POST'}), ('/p1/purge', {'POST'})):
            with self.subTest(path):
                self.assertEqual(set(allowed_methods(router, M3_PATH_PREFIX + self.COLLECTION + path)), methods)

    def test_the_operations_of_the_table_configure_a_resource_in_order_97089b69cd5e(self):
        # every operation does what the table says on a resource that is there: the answers are those of clauses 4.5.5.2 to 4.5.5.9
        path = lambda sub: self.COLLECTION + sub
        self.assertEqual(self.outcome(self.server.enumerate_content_publishing_configurations, request=request(self.COLLECTION, None)), (200, []))
        self.assertEqual(self.create('p1'), 201)
        self.assertEqual(self.outcome(self.server.enumerate_content_publishing_configurations, request=request(self.COLLECTION, None)), (200, ['p1']))
        self.assertEqual(self.outcome(self.server.replace_content_publishing_configuration, 'p1', cpc(name='changed'), request=request(path('/p1')))[0], 200)
        self.assertEqual(self.outcome(self.server.modify_content_publishing_configuration_state, 'p1', False, request=request(path('/p1/active'), payload=False))[0], 204)
        self.assertEqual(self.outcome(self.server.interrogate_content_publishing_configuration_state, 'p1', request=request(path('/p1/active'), None)), (200, False))
        self.assertEqual(self.outcome(self.server.purge_content_publishing_cache, 'p1', '.*', request=request(path('/p1/purge'), 'application/x-www-form-urlencoded', raw_body=b'pattern=.*'))[0], 204)
        self.assertEqual(self.outcome(self.server.destroy_content_publishing_configuration, 'p1', request=request(path('/p1'), None))[0], 204)
        self.assertEqual(self.outcome(self.server.enumerate_content_publishing_configurations, request=request(self.COLLECTION, None)), (200, []))


class AsReady(Fixture):
    '''7afdb2d299d8: "3. 5GMSu AS ready: The 5GMSu AS confirms the correct configuration and informs the 5GMSu AF that it is ready to receive and process media as requested."
    (clause 7.3 of TS 26.501 V19.4.0, step 3 of the media processing procedure for uplink media streaming)'''
    def test_the_as_confirms_by_the_answer_of_the_create_when_the_web_proxy_has_taken_the_configuration_7afdb2d299d8(self):
        status, answer = self.outcome(self.server.create_content_publishing_configuration, 'p1', cpc(), request=request('/content-publishing-configurations/p1'))
        self.assertEqual(status, 201)
        # the confirmation is given after the web proxy was told to use the configuration, and it is the AF that is told (the Location is that of the resource)
        self.assertEqual(self.proxy.reloads, 1)
        self.assertIn('Location', answer.headers)

    def test_a_configuration_that_the_web_proxy_cannot_use_is_not_confirmed_7afdb2d299d8(self):
        for result in (None, False):
            with self.subTest(result=result):
                self.ctx.setWebProxy(PublishingProxy((result,)))
                self.assertEqual(self.create('p1'), 500)
                self.assertFalse(self.ctx.haveContentPublishingConfiguration('p1'))


class PullEgestOrigin(RealisationBase):
    '''d9e2ad000d8f and 397f1ec22bf7: "The 5GMSu AS shall expose an HTTP/1.1-based origin endpoint to the 5GMSu Application Provider at reference point M2u" and
    "The 5GMSu AS shall expose an HTTP/1.1-based origin endpoint at reference point M10u" (clause 6.2.1.2 of TS 26.512 V19.3.0, pull-based content egest from the 5GMSu AS).
    The egest baseURL of a configuration with pull-based egest is that endpoint, served by the web proxy, which speaks HTTP/1.1 on every port it listens on: the
    configuration of the AS never switches it off (no HTTP/2-only or QUIC-only listener); the request over HTTP/1.1 is in test_content_publishing_rig.py.'''
    def egest_server(self, servers, host):
        return [server for server in servers.values() if host in server.hostnames][0]

    def check_origin(self, host, location):
        servers, text = self.realise()
        server = self.egest_server(servers, host)
        block = asyncio.run(server.config(0))
        # a plain listener: nginx answers HTTP/1.1 on it
        self.assertIn('listen %d;' % server.port, block)
        self.assertNotIn('http2', block)
        self.assertNotIn('quic', block)
        self.assertIn('location %s {' % location, block)
        self.assertIn('alias', block)

    def test_the_egest_base_url_is_an_http_1_1_origin_endpoint_for_the_application_provider_at_m2u_d9e2ad000d8f(self):
        self.assertEqual(self.create('p1'), 201)
        self.check_origin('as.example.net', '/m2u/ps1/')

    def test_the_egest_base_url_is_an_http_1_1_origin_endpoint_for_an_upstream_as_at_m10u_397f1ec22bf7(self):
        # the egest of a downstream AS whose objects the upstream AS pulls (TS 26.510 V19.2.0 clause 5.2.9.2): the same endpoint, at M10u
        down_contribution = {'contributionId': 'd1', 'mode': 'PUSH', 'canonicalDomainName': 'down.example.net', 'baseURL': 'http://down.example.net/m4u/down1/'}
        down_egest = {'mode': 'PULL', 'protocol': PULL_EGEST, 'baseURL': DOWN_EGEST}
        self.assertEqual(self.create('down', contributionConfigurations=[down_contribution], egestConfiguration=down_egest), 201)
        self.assertEqual(self.create('up', **pulling()), 201)
        self.check_origin(urlparse(DOWN_EGEST).hostname, urlparse(DOWN_EGEST).path)


class InterfaceTwoEgest(Fixture):
    '''ceb17c751531: "NOTE 2: A 5GMSu AS implementation that advertises support for the egest of content at reference point M2u or M10u using interface 2 of the
    DASH-IF Live Media Ingest specification [3] is required to produce a suitable DASH presentation manifest." (clause 8.6 of TS 26.512 V19.3.0)
    This AS produces no manifest (no packager) and so it does not claim the egest by interface 2: it refuses the configuration (the Media AF lists no
    egest protocol among the content protocols it advertises). The condition of the NOTE is not met.'''
    def test_the_as_does_not_claim_the_egest_by_interface_2_ceb17c751531(self):
        self.assertEqual(self.create('p1', egestConfiguration={'mode': 'PUSH', 'protocol': IF2, 'baseURL': 'http://ap.example.net/in/up1/'}), 500)
        self.assertFalse(self.ctx.haveContentPublishingConfiguration('p1'))
        self.assertFalse(self.ctx.wasContentPublishingConfigurationDestroyed('p1'))


if __name__ == '__main__':
    unittest.main()
