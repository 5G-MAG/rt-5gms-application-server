# Tests of the media stream context of the 5GMS AS that is subject to transfer at the application context relocation of an edge-deployed AS
# (TS 26.501 clause 4.5.4.2): the configuration for the uplink streaming endpoint (the Content Publishing Configurations that the AS holds, with their
# state) and the collected QoE reports (what the AS collected for the metrics reporting configurations of the AF and has not delivered yet).
# License: 5G-MAG Public License (v1.0)
import asyncio
import json
import logging
import os
import tempfile
import unittest

from rt_5gms_as import m3d, media_stream_context
from rt_5gms_as.context import Context
from rt_5gms_as.exceptions import NoProblemException, ProblemException
from rt_5gms_as.oauth import Authorizer
from rt_5gms_as.server import M3Server

from tests.unit.test_content_publishing import PublishingProxy, cpc, cpc_dict, request
from tests.unit.test_context import CONFIG
from tests.unit.test_m3d import Clock, FakeAf, FakeContext, config_entry, sai
from tests.unit.test_oauth import FORM, FakeContext as OAuthContext, basic

CASE = '0029612be3cd'
PATH = media_stream_context.API_PATH


def run(coro):
    return asyncio.run(coro)


class Node(object):
    '''One AS: its context, its M3 server and its web proxy'''
    def __init__(self, case, name, proxy_results=(True,)):
        self.dir = tempfile.TemporaryDirectory()
        case.addCleanup(self.dir.cleanup)
        config = os.path.join(self.dir.name, 'as.conf')
        with open(config, 'w') as fh:
            fh.write(CONFIG.format(d=self.dir.name))
        self.ctx = Context(config)
        self.ctx.setAppLog(logging.getLogger(name))
        self.server = M3Server()
        self.server.setContext(self.ctx)
        self.proxy = PublishingProxy(proxy_results)
        self.ctx.setWebProxy(self.proxy)
        self.name = name

    def outcome(self, call, *args, **kwargs):
        try:
            result = run(call(*args, **kwargs))
        except (ProblemException, NoProblemException) as caught:
            return caught.status_code, caught
        return 200, result

    def create(self, resource_id, **changes):
        return self.outcome(self.server.create_content_publishing_configuration, resource_id, cpc(**changes),
                            request=request('/content-publishing-configurations/' + resource_id))[0]

    def export(self):
        status, document = self.outcome(self.server.media_stream_context, request=request(PATH, None))
        assert status == 200, document
        return json.loads(json.dumps(document))

    def take_over(self, document, content_type='application/json'):
        return self.outcome(self.server.import_media_stream_context, document, request=request(PATH, content_type))


class UplinkStreamingEndpoints(unittest.TestCase):
    def test_0029612be3cd_the_context_has_the_configurations_for_the_uplink_streaming_endpoint_with_their_state(self):
        source = Node(self, 'source')
        self.assertEqual(source.export()['contentPublishingConfigurations'], [])
        self.assertEqual(source.create('p1'), 201)
        self.assertEqual(source.create('p2', name='second'), 201)
        source.ctx.setContentPublishingConfigurationActive('p2', False)
        document = source.export()
        entries = {e['afResourceId']: e for e in document['contentPublishingConfigurations']}
        self.assertEqual(sorted(entries), ['p1', 'p2'])
        self.assertEqual(entries['p1']['active'], True)
        self.assertEqual(entries['p2']['active'], False)
        self.assertEqual(entries['p1']['contentPublishingConfiguration']['contributionConfigurations'][0]['canonicalDomainName'], 'up.example.net')
        self.assertEqual(entries['p2']['contentPublishingConfiguration']['name'], 'second')
        # without the reporting of M3d there are no collected reports to give
        self.assertNotIn('collectedReports', document)

    def test_0029612be3cd_the_other_as_takes_the_context_over_and_the_web_proxy_serves_it(self):
        source, target = Node(self, 'source'), Node(self, 'target')
        self.assertEqual(source.create('p1'), 201)
        self.assertEqual(source.create('p2', name='second'), 201)
        source.ctx.setContentPublishingConfigurationActive('p2', False)
        status, answer = target.take_over(source.export())
        self.assertEqual(status, 204)
        self.assertEqual(sorted(target.ctx.getContentPublishingConfigurationIds()), ['p1', 'p2'])
        self.assertEqual(target.ctx.findContentPublishingConfiguration('p1'), cpc())
        self.assertEqual(target.ctx.findContentPublishingConfiguration('p2'), cpc(name='second'))
        self.assertTrue(target.ctx.isContentPublishingConfigurationActive('p1'))
        self.assertFalse(target.ctx.isContentPublishingConfigurationActive('p2'))
        self.assertEqual(target.proxy.reloads, 1)
        self.assertEqual(target.export()['contentPublishingConfigurations'], source.export()['contentPublishingConfigurations'])

    def test_0029612be3cd_a_configuration_of_the_same_identifier_is_replaced_and_the_others_are_kept(self):
        source, target = Node(self, 'source'), Node(self, 'target')
        self.assertEqual(source.create('p1', name='moved'), 201)
        self.assertEqual(target.create('p1', name='old'), 201)
        self.assertEqual(target.create('p3', name='kept'), 201)
        self.assertEqual(target.take_over(source.export())[0], 204)
        self.assertEqual(sorted(target.ctx.getContentPublishingConfigurationIds()), ['p1', 'p3'])
        self.assertEqual(target.ctx.findContentPublishingConfiguration('p1'), cpc(name='moved'))
        self.assertEqual(target.ctx.findContentPublishingConfiguration('p3'), cpc(name='kept'))

    def test_0029612be3cd_what_the_web_proxy_cannot_apply_is_500_and_leaves_the_previous_state(self):
        source = Node(self, 'source')
        target = Node(self, 'target', proxy_results=(False, True))
        self.assertEqual(source.create('p1', name='moved'), 201)
        target.proxy.results = [True]
        self.assertEqual(target.create('p1', name='old'), 201)
        target.proxy.results = [False, True]
        self.assertEqual(source.create('p2'), 201)
        self.assertEqual(target.take_over(source.export())[0], 500)
        self.assertEqual(sorted(target.ctx.getContentPublishingConfigurationIds()), ['p1'])
        self.assertEqual(target.ctx.findContentPublishingConfiguration('p1'), cpc(name='old'))
        self.assertFalse(target.ctx.wasContentPublishingConfigurationDestroyed('p2'))

    def test_0029612be3cd_a_destroyed_identifier_is_410_and_nothing_is_changed(self):
        source, target = Node(self, 'source'), Node(self, 'target')
        self.assertEqual(source.create('p1'), 201)
        self.assertEqual(source.create('p2'), 201)
        self.assertEqual(target.create('p2'), 201)
        self.assertEqual(target.outcome(target.server.destroy_content_publishing_configuration, 'p2', request=request('/content-publishing-configurations/p2', None))[0], 204)
        self.assertEqual(target.take_over(source.export())[0], 410)
        self.assertEqual(list(target.ctx.getContentPublishingConfigurationIds()), [])

    def test_0029612be3cd_a_context_that_is_not_acceptable_is_refused_and_nothing_is_changed(self):
        source, target = Node(self, 'source'), Node(self, 'target')
        self.assertEqual(source.create('p1'), 201)
        good = source.export()
        entry = good['contentPublishingConfigurations'][0]
        bad = [
            ({'contentPublishingConfigurations': {}}, 'contentPublishingConfigurations'),
            ({'contentPublishingConfigurations': [{'contentPublishingConfiguration': entry['contentPublishingConfiguration'], 'active': True}]}, 'contentPublishingConfigurations[0].afResourceId'),
            ({'contentPublishingConfigurations': [dict(entry, active='yes')]}, 'contentPublishingConfigurations[0].active'),
            ({'contentPublishingConfigurations': [dict(entry, contentPublishingConfiguration={'name': 'incomplete'})]}, 'contentPublishingConfigurations[0].contentPublishingConfiguration'),
            ({'contentPublishingConfigurations': [entry, entry]}, 'contentPublishingConfigurations[1].afResourceId'),
            (dict(good, collectedReports={'sessions': 'none', 'retry': []}), 'collectedReports.sessions'),
        ]
        for document, parameter in bad:
            with self.subTest(parameter=parameter):
                status, problem = target.take_over(document)
                self.assertEqual(status, 400)
                self.assertEqual(problem.object['invalidParams'][0]['param'], parameter)
                self.assertEqual(list(target.ctx.getContentPublishingConfigurationIds()), [])
        self.assertEqual(target.proxy.reloads, 0)
        self.assertEqual(target.take_over(good, 'text/plain')[0], 415)
        self.assertEqual(target.take_over(None)[0], 400)


class CollectedReports(unittest.TestCase):
    def setUp(self):
        self.ctx = FakeContext()
        self.clock = Clock()
        self.random = [0.0]

    def reporter(self, af, *entries, idle=60.0):
        af.sai_body = sai(*entries)
        client = m3d.AfClient('http://af.example:7777', transport=af.transport(), clock=self.clock)
        reporter = m3d.MetricsReporter(self.ctx, client, clock=self.clock, rng=lambda: self.random[0], session_idle_timeout=idle)
        run(reporter.refresh_due())
        return reporter

    @staticmethod
    def sample(reporter, sid='s1', url='http://as.example/m4d/ps/seg1.m4s'):
        reporter.add_sample('chc-1', url, None, {'CMCD-Session': 'sid="%s",cid="c1"' % sid, 'CMCD-Object': 'br=3200,ot=v', 'CMCD-Request': 'su,mtp=100'})

    def test_0029612be3cd_the_samples_that_are_collected_go_to_the_other_as_which_reports_them(self):
        source_af, target_af = FakeAf(), FakeAf()
        source = self.reporter(source_af, config_entry('object'))
        target = self.reporter(target_af, config_entry('object'))
        self.sample(source)
        self.sample(source, url='http://as.example/m4d/ps/seg2.m4s')
        state = json.loads(json.dumps(source.export_state()))
        self.assertEqual(len(state['sessions']), 1)
        self.assertEqual((state['sessions'][0]['afResourceId'], state['sessions'][0]['sessionId'], state['sessions'][0]['contentId']), ('chc-1', 's1', 'c1'))
        self.assertEqual(len(state['sessions'][0]['pending']['mrc-object']), 2)
        # the source goes on: giving the context does not take it away
        self.assertEqual(len(source.export_state()['sessions'][0]['pending']['mrc-object']), 2)

        target.import_state(state)
        self.clock.now += 61
        run(target.flush())
        request_sent, = target_af.reports()
        session, = json.loads(request_sent.content)['sessions']
        self.assertEqual((session['sessionId'], session['provisioningSessionId'], session['contentId']), ('s1', 'ps-1', 'c1'))
        self.assertEqual([s['mediaStreamingClientData']['requestUrl'] for s in session['samples']],
                         ['http://as.example/m4d/ps/seg1.m4s', 'http://as.example/m4d/ps/seg2.m4s'])

    def test_0029612be3cd_samples_that_come_after_the_transfer_are_added_to_those_that_were_taken_over(self):
        source_af, target_af = FakeAf(), FakeAf()
        source = self.reporter(source_af, config_entry('object'))
        target = self.reporter(target_af, config_entry('object'))
        self.sample(source)
        target.import_state(source.export_state())
        self.sample(target, url='http://as.example/m4d/ps/seg3.m4s')
        self.clock.now += 61
        run(target.flush())
        session, = json.loads(target_af.reports()[0].content)['sessions']
        self.assertEqual(len(session['samples']), 2)

    def test_0029612be3cd_a_report_that_the_af_has_not_taken_is_still_to_be_delivered_by_the_other_as(self):
        source_af, target_af = FakeAf(report_status=503), FakeAf()
        source = self.reporter(source_af, config_entry('object'))
        self.sample(source)
        self.clock.now += 61
        run(source.flush())
        self.assertEqual(len(source_af.reports()), 1)
        state = json.loads(json.dumps(source.export_state()))
        self.assertEqual(len(state['retry']), 1)
        self.assertEqual(state['sessions'], [])

        target = self.reporter(target_af, config_entry('object'))
        target.import_state(state)
        self.clock.now += 8
        run(target.flush())
        delivered, = target_af.reports()
        self.assertEqual(json.loads(delivered.content)['sessions'][0]['sessionId'], 's1')
        self.assertEqual(target.export_state()['retry'], [])

    def test_0029612be3cd_a_state_that_is_not_acceptable_is_refused_and_nothing_is_taken(self):
        af = FakeAf()
        reporter = self.reporter(af, config_entry('object'))
        for state in ({'sessions': 'none', 'retry': []},
                      {'sessions': [{'afResourceId': 'chc-1', 'pending': {'mrc-object': 'x'}}], 'retry': []},
                      {'sessions': [], 'retry': [{'notBefore': 'soon', 'url': 'http://x', 'body': {}, 'tries': 1}]},
                      {'sessions': [], 'retry': [{'notBefore': 1.0, 'url': 3, 'body': {}, 'tries': 1}]},
                      {'sessions': [{'afResourceId': 'chc-1', 'sessionId': 's1', 'pending': {'mrc-object': [{'sampleTimestamp': 't'}]}}], 'retry': [{'notBefore': 'late'}]}):
            with self.subTest(state=state):
                with self.assertRaises(ValueError):
                    reporter.import_state(state)
                self.assertEqual(reporter.export_state(), {'sessions': [], 'retry': []})


class Access(unittest.TestCase):
    def authorizer(self):
        return Authorizer(OAuthContext({
            '5gms_as.oauth': {'token_lifetime': '3600'},
            '5gms_as.oauth.client.af': {'secret': 's', 'scopes': '*'},
            '5gms_as.oauth.client.reader': {'secret': 'r', 'scopes': media_stream_context.SCOPE_RETRIEVE},
        }))

    @staticmethod
    def token(authorizer, user, secret):
        response = authorizer.token_endpoint('POST', FORM, b'grant_type=client_credentials', basic(user, secret))
        return 'Bearer ' + json.loads(response.body)['access_token']

    def test_0029612be3cd_the_context_is_given_to_a_token_with_the_scope_and_taken_over_from_one_with_the_other_scope(self):
        authorizer = self.authorizer()
        reader, everything = self.token(authorizer, 'reader', 'r'), self.token(authorizer, 'af', 's')
        self.assertIsNone(authorizer.check('GET', PATH, reader))
        self.assertEqual(authorizer.check('PUT', PATH, reader).status_code, 403)
        self.assertIsNone(authorizer.check('PUT', PATH, everything))
        self.assertEqual(authorizer.check('GET', PATH, None).status_code, 401)

    def test_0029612be3cd_the_routes_are_added_to_the_application(self):
        from fastapi import FastAPI
        app = FastAPI()
        media_stream_context.add_routes(app, M3Server())
        self.assertEqual(sorted((tuple(sorted(r.methods)), r.path) for r in app.routes if r.path == PATH), [(('GET',), PATH), (('PUT',), PATH)])


class Routes(unittest.TestCase):
    '''The operations through the application, with the answers of the M3 application for the exceptions of the handlers'''
    def setUp(self):
        from fastapi import FastAPI
        from fastapi.responses import JSONResponse, Response
        from fastapi.testclient import TestClient
        self.source, self.target = Node(self, 'source'), Node(self, 'target')

        def application(node):
            app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

            @app.exception_handler(ProblemException)
            async def problem(request, exc):
                return JSONResponse(status_code=exc.status_code, content=exc.object, headers=exc.headers, media_type='application/problem+json')

            @app.exception_handler(NoProblemException)
            async def no_problem(request, exc):
                return Response(exc.body, status_code=exc.status_code, headers=exc.headers, media_type=exc.media_type)
            media_stream_context.add_routes(app, node.server)
            return TestClient(app)
        self.source_client, self.target_client = application(self.source), application(self.target)

    def test_0029612be3cd_the_context_goes_from_one_application_to_the_other(self):
        self.assertEqual(self.source.create('p1'), 201)
        answer = self.source_client.get(PATH)
        self.assertEqual(answer.status_code, 200)
        self.assertEqual([e['afResourceId'] for e in answer.json()['contentPublishingConfigurations']], ['p1'])
        answer = self.target_client.put(PATH, json=answer.json())
        self.assertEqual(answer.status_code, 204)
        self.assertEqual(list(self.target.ctx.getContentPublishingConfigurationIds()), ['p1'])

    def test_0029612be3cd_a_body_that_is_not_json_or_not_a_context_is_400_and_another_media_type_is_415(self):
        self.assertEqual(self.target_client.put(PATH, content=b'{', headers={'content-type': 'application/json'}).status_code, 400)
        self.assertEqual(self.target_client.put(PATH, json=['not', 'a', 'context']).status_code, 400)
        self.assertEqual(self.target_client.put(PATH, content=b'{}', headers={'content-type': 'text/plain'}).status_code, 415)
        self.assertEqual(self.target_client.request('GET', PATH, content=b'body').status_code, 413)
