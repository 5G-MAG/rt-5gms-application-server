# Tests, through the whole AS (HTTP requests of an M3 client to the M3 server of the AS, HTTP requests of a Media Player at M4d to its OpenResty, a mock origin and, for
# the chains of Media AS instances at reference point M10, a second AS), of the content ingest and the distribution of a Content Hosting Configuration: TS 26.512 V19.3.0
# clause 8.2, TS 26.510 V19.2.0 clause 5.2.8.2 and table 8.8.3.1-1, TS 26.501 clauses 5.4.2 and 5.4.3. Each test carries the identifiers of the requirement rows that
# it proves.
# License: 5G-MAG Public License (v1.0)
import http.client
import itertools
import json
import threading
import time
import unittest

from tests.unit.as_rig import ApplicationServer, RealAS, problem_of
from tests.unit.nginx_rig import HAVE_NGINX, Origin, chc_dict

HOSTING = '/content-hosting-configurations'
PROCESSING = 'application/vnd.5gmag.content-processing+json'
PUSH_INTERFACE_1 = 'http://dashif.org/ingest/v1.2/interface-1'
PUSH_INTERFACE_2 = 'http://dashif.org/ingest/v1.2/interface-2'
HTTP_PULL = 'urn:3gpp:5gms:content-protocol:http-pull'
HTTP_LL_PULL = 'urn:3gpp:5gms:content-protocol:http-ll-pull'
NUMBER = itertools.count(1)


class PullIngest(RealAS):
    def add_template(self, name, replacements):
        response = self.server.m3.post('/content-preparation-templates/' + name, content=json.dumps({'replacements': replacements}).encode(), headers={'Content-Type': PROCESSING})
        self.assertEqual(response.status_code, 201, response.text)
        self.addCleanup(lambda: self.server.m3.delete('/content-preparation-templates/' + name))

    def route(self, path, body, headers=None):
        self.origin.routes[path] = self.origin.answer(200, headers or {'Content-Type': 'application/octet-stream'}, body)

    def test_2c810cdbbd7e_the_as_pulls_the_content_from_the_origin_and_prepares_it_before_it_gives_access_to_it(self):
        # TS 26.501 clause 5.4.2, step 6: "The 5GMSd AS performs the requested content preparation prior to providing access to the content."
        self.add_template('tpl-prepare', [{'find': 'http://origin.example/', 'replace': 'https://cdn.example/'}])
        self.route('/media/prep.mpd', b'<BaseURL>http://origin.example/</BaseURL>', {'Content-Type': 'application/dash+xml'})
        prepared = self.provision(dist={'contentPreparationTemplateId': 'tpl-prepare'})
        plain = self.provision()
        # the first request is the pull, the second is answered from the cache of the AS: what the client gets is the prepared content both times, never the origin one
        for _ in range(2):
            status, _, body = self.m4d(prepared, 'prep.mpd')
            self.assertEqual((status, body), (200, b'<BaseURL>https://cdn.example/</BaseURL>'))
        self.assertEqual([entry[:2] for entry in self.origin.log], [('GET', '/media/prep.mpd')])
        # a configuration without a template gives the content as the origin has it
        self.assertEqual(self.m4d(plain, 'prep.mpd')[2], b'<BaseURL>http://origin.example/</BaseURL>')

    def test_5320f3dc6345_a_configuration_that_is_provisioned_while_another_one_is_being_served_also_pulls_and_prepares_the_content(self):
        # TS 26.501 clause 5.4.3, step 6 (dynamic provisioning): "The 5GMSd AS performs the requested content preparation prior to providing access to the content."
        def slow(handler):
            handler.send_response(200)
            handler.send_header('Content-Type', 'video/mp4')
            handler.send_header('Content-Length', '8')
            handler.end_headers()
            handler.wfile.write(b'abcd')
            handler.wfile.flush()
            time.sleep(1.0)
            handler.wfile.write(b'efgh')
        self.origin.routes['/media/slow.m4s'] = slow
        first = self.provision()
        answer = {}
        client = threading.Thread(target=lambda: answer.update(result=self.m4d(first, 'slow.m4s')))
        client.start()
        deadline = time.time() + 10
        while time.time() < deadline and not self.origin.log:
            time.sleep(0.02)
        self.assertEqual(len(self.origin.log), 1)
        # the second configuration is provisioned while the first one is serving this request
        self.add_template('tpl-dynamic', [{'find': 'http://origin.example/', 'replace': 'https://cdn.example/'}])
        self.route('/alt/dyn.mpd', b'<BaseURL>http://origin.example/</BaseURL>', {'Content-Type': 'application/dash+xml'})
        second = self.provision(origin_path='/alt/', dist={'contentPreparationTemplateId': 'tpl-dynamic'})
        client.join(15)
        # the request that was being answered is answered to the end, and the first configuration goes on being served
        self.assertEqual(answer['result'][0::2], (200, b'abcdefgh'))
        self.assertEqual(self.m4d(first, 'seg.m4s')[0::2], (200, b'segment'))
        # the new one pulls from its own origin path and prepares the content
        self.assertEqual(self.m4d(second, 'dyn.mpd')[0::2], (200, b'<BaseURL>https://cdn.example/</BaseURL>'))

    def test_490dba3edeaa_with_the_http_pull_protocol_the_media_resources_are_ingested_with_http_get_and_the_mode_is_pull(self):
        # TS 26.512 clause 8.2: "Media resources shall be ingested by the 5GMSd AS from the 5GMSd Application Provider or from another 5GMSd AS using HTTP [25]."
        svc = self.provision()
        self.assertEqual(self.m4d(svc, 'seg.m4s')[0::2], (200, b'segment'))
        # a request with HEAD at M4d is transformed into a GET to the origin, as clause 8.2 says
        self.assertEqual(self.m4d(svc, 'other.bin', method='HEAD')[0], 200)
        self.assertEqual([entry[:2] for entry in self.origin.log], [('GET', '/media/seg.m4s'), ('GET', '/media/other.bin')])
        # "The IngestConfiguration.mode property shall be set to PULL, indicating that a pull-based protocol is used."
        for mode in ('PUSH', 'PULL'):
            expect = 201 if mode == 'PULL' else 400
            with self.subTest(mode=mode):
                other = self.provision(expect=expect, ingest={'mode': mode})
                if expect == 400:
                    problem_of(self, other.response, 400)

    def test_ed610044d9a9_the_request_is_transformed_by_replacing_the_prefix_of_the_distribution_base_url_with_the_ingest_base_url(self):
        # TS 26.512 clause 8.2: "The prefix of the request URL indicated in the DistributionConfiguration.baseURL of the applicable Content Hosting Configuration is
        # replaced with that of the corresponding IngestConfiguration.baseURL."
        svc = self.provision(origin_path='/media/deep/', below='live/')
        self.route('/media/deep/a/b/seg.m4s', b'deep')
        self.assertEqual(self.m4d(svc, 'a/b/seg.m4s?x=1&y=two')[0::2], (200, b'deep'))
        # the rest of the path and the query follow the ingest baseURL
        self.assertEqual([entry[1] for entry in self.origin.log], ['/media/deep/a/b/seg.m4s?x=1&y=two'])
        # it is the prefix that is replaced: the same text in the rest of the path stays
        again = svc.prefix.lstrip('/') + 'x.m4s'
        self.route('/media/deep/' + again, b'twice')
        self.assertEqual(self.m4d(svc, again)[0::2], (200, b'twice'))
        # no request at M4d reaches the origin outside the prefix
        self.assertEqual(self.server.m4d(svc.host, '/m4d/elsewhere/a/b/seg.m4s')[0], 404)
        self.assertEqual(len(self.origin.log), 2)

    def test_41eda3e625ba_the_entry_point_document_is_at_the_relative_path_below_the_ingest_base_url_and_below_the_distribution_base_url(self):
        # table 8.8.3.1-1 (entryPoint): "The path shall be valid at reference point M2 or M10 when appended to the ingest base URL and at reference point M4 when
        # appended to the service location distribution base URL."
        entry = {'relativePath': 'dash/entry.mpd', 'contentType': 'application/dash+xml', 'profiles': ['urn:mpeg:dash:profile:isoff-live:2011']}
        self.route('/media/dash/entry.mpd', b'<MPD/>', {'Content-Type': 'application/dash+xml'})
        svc = self.provision(dist={'entryPoint': entry})
        base = svc.body['distributionConfigurations'][0]['baseURL']
        self.assertEqual(svc.url(entry['relativePath']), base + entry['relativePath'])
        status, headers, body = self.m4d(svc, entry['relativePath'])
        self.assertEqual((status, body, headers['content-type']), (200, b'<MPD/>', 'application/dash+xml'))
        self.assertEqual([item[1] for item in self.origin.log], ['/media/' + entry['relativePath']])

    def test_966f93ee2af1_every_distribution_configuration_has_its_own_service_location_at_m4_and_a_pull_distribution_is_served_there(self):
        # TS 26.510 clause 5.2.8.2: "As a side-effect of provisioning, the Media AF associates a Media AS service location exposed at reference point M4 or M10 with
        # every distribution."
        number = next(NUMBER)
        body = chc_dict(self.origin.port, host='one.example.net', prefix='/m4d/s%d/one/' % number)
        body['distributionConfigurations'].append({'distributionId': 'd2', 'canonicalDomainName': 'two.example.net', 'baseURL': 'http://two.example.net/m4d/s%d/two/' % number,
                                                  'cachingConfigurations': [{'urlPatternFilter': '.*', 'cachingDirectives': {'maxAge': 77}}]})
        response = self.server.m3.post(HOSTING + '/two-locations', json=body)
        self.assertEqual(response.status_code, 201, response.text)
        self.addCleanup(lambda: self.server.m3.delete(HOSTING + '/two-locations'))
        first = self.server.m4d('one.example.net', '/m4d/s%d/one/seg.m4s' % number)
        second = self.server.m4d('two.example.net', '/m4d/s%d/two/seg.m4s' % number)
        self.assertEqual((first[0], first[2], second[0], second[2]), (200, b'segment', 200, b'segment'))
        # each location has its own distribution configuration (the caching rule of the second one is not at the first one)
        self.assertTrue(second[1]['cache-control'].startswith('max-age='), second[1])
        self.assertNotEqual(first[1].get('cache-control'), second[1]['cache-control'])
        # and a location is there only where the distribution configuration puts it
        self.assertEqual(self.server.m4d('one.example.net', '/m4d/s%d/two/seg.m4s' % number)[0], 404)
        self.assertEqual(self.server.m4d('two.example.net', '/m4d/s%d/one/seg.m4s' % number)[0], 404)

    def test_a172d1bda81a_a_distribution_configuration_without_a_mode_is_of_mode_pull_and_is_pulled_from_at_m4(self):
        # table 8.8.3.1-1 (distributionConfigurations.mode): "Default value if omitted: PULL."
        omitted = self.provision()
        self.assertNotIn('mode', omitted.body['distributionConfigurations'][0])
        explicit = self.provision(dist={'mode': 'PULL'})
        for svc in (omitted, explicit):
            self.assertEqual(self.m4d(svc, 'seg.m4s')[0::2], (200, b'segment'))


class Matrix(RealAS):
    def test_77bde295bf2c_the_ingest_mode_is_pull_for_the_pull_protocols_and_push_for_the_push_protocol(self):
        # table 8.8.3.1-1 (ingestConfiguration.mode): "Indicates whether media content is pulled by the Media AS from the Media Application Provider's origin server at
        # reference point M2 or from another Media AS at reference point M10, or else pushed into the Media AS by the Media Application Provider at reference point M2 or
        # from another Media AS at reference point M10"
        cases = [(HTTP_PULL, 'PULL', 201), (HTTP_LL_PULL, 'PULL', 201), (HTTP_PULL, 'PUSH', 400), (HTTP_LL_PULL, 'PUSH', 400),
                 (PUSH_INTERFACE_1, 'PUSH', 201), (PUSH_INTERFACE_2, 'PUSH', 201), (PUSH_INTERFACE_1, 'PULL', 400), (PUSH_INTERFACE_2, 'PULL', 400)]
        for protocol, mode, expect in cases:
            with self.subTest(protocol=protocol, mode=mode):
                ingest = {'mode': mode}
                if mode == 'PUSH':
                    ingest['baseURL'] = 'http://ingest%d.example.net/live/' % next(NUMBER)
                svc = self.provision(expect=expect, protocol=protocol, ingest=ingest)
                if expect == 400:
                    problem_of(self, svc.response, 400)
        # the mode is needed (1..1), and it is one of the two values
        for ingest in ({'mode': None}, {'mode': 'FETCH'}):
            with self.subTest(ingest):
                body = chc_dict(self.origin.port, prefix='/m4d/m%d/' % next(NUMBER), ingest=ingest)
                if ingest['mode'] is None:
                    del body['ingestConfiguration']['mode']
                problem_of(self, self.server.m3.post(HOSTING + '/no-mode', json=body), 400)
        # a pull is what makes the AS fetch from the origin, a push is what makes it receive: both work as the mode says
        pull = self.provision()
        self.assertEqual(self.m4d(pull, 'seg.m4s')[0::2], (200, b'segment'))
        ingest_host = 'ingest%d.example.net' % next(NUMBER)
        push = self.provision(protocol=PUSH_INTERFACE_2, ingest={'mode': 'PUSH', 'baseURL': 'http://%s/live/' % ingest_host})
        self.assertEqual(self.m4d(push, 'pushed.m4s')[0], 404)
        conn = http.client.HTTPConnection('127.0.0.1', self.server.http_port, timeout=10)
        conn.request('PUT', '/live/pushed.m4s', body=b'pushed', headers={'Host': ingest_host})
        self.assertEqual(conn.getresponse().status, 200)
        conn.close()
        self.assertEqual(self.m4d(push, 'pushed.m4s')[0::2], (200, b'pushed'))


@unittest.skipUnless(HAVE_NGINX, 'no openresty binary')
class Chain(unittest.TestCase):
    '''Two Media AS instances: the upstream one (self.up) and the downstream one (self.down) that ingests from it at reference point M10'''
    @classmethod
    def setUpClass(cls):
        cls.origin = Origin()
        cls.origin.routes = {'/media/seg.m4s': cls.origin.answer(200, {'Content-Type': 'video/mp4'}, b'segment')}
        cls.up = cls.down = None
        try:
            cls.up = ApplicationServer()
            cls.down = ApplicationServer()
        except Exception:
            cls.tearDownClass()
            raise

    @classmethod
    def tearDownClass(cls):
        for server in (cls.up, cls.down):
            if server is not None:
                server.stop()
        cls.origin.stop()

    def setUp(self):
        self.origin.log.clear()

    def post(self, server, rid, body, expect=201):
        response = server.m3.post(HOSTING + '/' + rid, json=body)
        self.assertEqual(response.status_code, expect, response.text)
        if expect == 201:
            self.addCleanup(lambda: server.m3.delete(HOSTING + '/' + rid))
        return response

    def upstream_pull(self, **dist):
        '''The upstream AS pulls from the origin; its distribution configuration is served at M10 at the baseURL that is returned'''
        number = next(NUMBER)
        base = 'http://127.0.0.1:%d/m4d/u%d/' % (self.up.http_port, number)
        body = chc_dict(self.origin.port, host='127.0.0.1', prefix='/m4d/u%d/' % number, dist=dict({'baseURL': base}, **dist))
        self.post(self.up, 'up%d' % number, body)
        return base

    def upstream_push(self, ingest_host, **dist):
        '''The upstream AS has the content pushed into it (the ingest endpoint at the host name and the path /live/); its distribution is served at the baseURL that is returned'''
        number = next(NUMBER)
        base = 'http://127.0.0.1:%d/m4d/u%d/' % (self.up.http_port, number)
        body = chc_dict(1, host='127.0.0.1', prefix='/m4d/u%d/' % number, protocol=PUSH_INTERFACE_1, dist=dict({'baseURL': base}, **dist),
                        ingest={'mode': 'PUSH', 'baseURL': 'http://%s/live/' % ingest_host})
        self.post(self.up, 'up%d' % number, body)
        return base

    def downstream(self, base, expect=201, **ingest):
        '''The downstream AS pulls from the distribution of the upstream one: the ingest baseURL is the distribution baseURL of the upstream configuration'''
        number = next(NUMBER)
        body = chc_dict(1, host='as.example.net', prefix='/m4d/d%d/' % number, ingest=dict({'baseURL': base}, **ingest))
        response = self.post(self.down, 'down%d' % number, body, expect)
        return response, '/m4d/d%d/' % number

    def push(self, host, path, body):
        conn = http.client.HTTPConnection('127.0.0.1', self.up.http_port, timeout=10)
        conn.request('PUT', path, body=body, headers={'Host': host})
        status = conn.getresponse().status
        conn.close()
        return status

    def at_down(self, prefix, path):
        return self.down.m4d('as.example.net', prefix + path)

    def eventually(self, call, wanted, seconds=10):
        deadline = time.time() + seconds
        got = call()
        while got != wanted and time.time() < deadline:
            time.sleep(0.1)
            got = call()
        return got

    def test_27bdad73b409_the_upstream_configuration_may_ingest_by_pull_or_by_push_and_the_downstream_as_pulls_from_its_distribution(self):
        # TS 26.510 clause 5.2.8.2: "The upstream Media AS Content Hosting Configuration shall be provisioned first. It may use either the pull-based content ingest
        # method, i.e., the IngestConfiguration.mode attribute is set to PULL, or the push-based content ingest method, i.e., the IngestConfiguration.mode attribute is set to PUSH."
        _, prefix = self.downstream(self.upstream_pull())
        self.assertEqual(self.at_down(prefix, 'seg.m4s')[0::2], (200, b'segment'))
        # the content came from the origin through both Media AS instances
        self.assertEqual([entry[:2] for entry in self.origin.log], [('GET', '/media/seg.m4s')])
        host = 'ingest%d.example.net' % next(NUMBER)
        _, prefix = self.downstream(self.upstream_push(host))
        self.assertEqual(self.push(host, '/live/pushed.m4s', b'pushed'), 200)
        self.assertEqual(self.at_down(prefix, 'pushed.m4s')[0::2], (200, b'pushed'))

    def test_3620839c39c9_the_distribution_for_the_downstream_as_is_of_mode_pull_and_a_distribution_of_mode_push_has_no_service_location_at_the_upstream_as(self):
        # TS 26.510 clause 5.2.8.2: "The DistributionConfiguration.mode for the distribution configuration defined in the upstream Media AS Content Hosting
        # Configuration that is intended to serve the downstream Media AS at reference point M10 shall be set to PULL."
        host = 'ingest%d.example.net' % next(NUMBER)
        number = next(NUMBER)
        pull_base = 'http://127.0.0.1:%d/m4d/u%d/' % (self.up.http_port, number)
        push_base = 'http://127.0.0.1:%d/third/u%d/' % (self.down.http_port, number)
        body = chc_dict(1, host='127.0.0.1', prefix='/m4d/u%d/' % number, protocol=PUSH_INTERFACE_1, ingest={'mode': 'PUSH', 'baseURL': 'http://%s/live/' % host},
                        dist={'baseURL': pull_base, 'mode': 'PULL'})
        body['distributionConfigurations'].append({'distributionId': 'to-third', 'mode': 'PUSH', 'baseURL': push_base})
        self.post(self.up, 'up%d' % number, body)
        self.assertEqual(self.push(host, '/live/s/seg1.m4s', b'one'), 200)
        # the distribution of mode PULL serves the downstream AS, and a client
        _, prefix = self.downstream(pull_base)
        self.assertEqual(self.at_down(prefix, 's/seg1.m4s')[0::2], (200, b'one'))
        self.assertEqual(self.up.m4d('127.0.0.1', '/m4d/u%d/s/seg1.m4s' % number)[0::2], (200, b'one'))
        # the distribution of mode PUSH is pushed to and not pulled from: nothing is served at its baseURL of the upstream AS
        self.assertEqual(self.up.m4d('127.0.0.1', '/third/u%d/s/seg1.m4s' % number)[0], 404)

    def test_6a09ffbf60db_the_downstream_configuration_ingests_with_the_pull_method_and_the_mode_pull_from_the_upstream_distribution(self):
        # TS 26.510 clause 5.2.8.2: "The downstream Media AS Content Hosting Configuration shall be provisioned after the upstream Media AS using the pull-based content
        # ingest method, i.e., the IngestConfiguration.mode property shall be set to PULL."
        base = self.upstream_pull()
        response, prefix = self.downstream(base, mode='PULL')
        self.assertEqual(self.at_down(prefix, 'seg.m4s')[0::2], (200, b'segment'))
        # the pull protocol with the mode PUSH is not a downstream configuration of this kind
        response, _ = self.downstream(base, expect=400, mode='PUSH')
        problem_of(self, response, 400)

    def test_80b6b99988a4_the_downstream_configuration_that_takes_a_push_from_the_upstream_as_is_provisioned_first_with_the_mode_push(self):
        # TS 26.510 clause 5.2.8.2: "The downstream Media AS Content Hosting Configuration shall be provisioned first using the push-based content ingest method, i.e.,
        # the IngestConfiguration.mode property shall be set to PUSH."
        number = next(NUMBER)
        down_body = chc_dict(1, host='as.example.net', prefix='/m4d/dp%d/' % number, protocol=PUSH_INTERFACE_1, ingest={'mode': 'PUSH', 'baseURL': 'http://127.0.0.1/down%d/' % number})
        self.post(self.down, 'push-down%d' % number, down_body)
        # the mode PULL does not go with the push protocol, and the AF has to set the baseURL
        wrong = chc_dict(1, host='as.example.net', prefix='/m4d/dq%d/' % number, protocol=PUSH_INTERFACE_1, ingest={'mode': 'PULL', 'baseURL': 'http://127.0.0.1/downq%d/' % number})
        problem_of(self, self.post(self.down, 'push-down-wrong%d' % number, wrong, 400), 400)
        # the upstream AS: a distribution of mode PUSH names the ingest baseURL of the downstream one
        host = 'ingest%d.example.net' % next(NUMBER)
        up = chc_dict(1, host='127.0.0.1', prefix='/m4d/u%d/' % number, protocol=PUSH_INTERFACE_1, ingest={'mode': 'PUSH', 'baseURL': 'http://%s/live/' % host},
                      dist={'baseURL': 'http://127.0.0.1:%d/m4d/u%d/' % (self.up.http_port, number)})
        up['distributionConfigurations'].append({'distributionId': 'to-down', 'mode': 'PUSH', 'baseURL': 'http://127.0.0.1:%d/down%d/' % (self.down.http_port, number)})
        self.post(self.up, 'push-up%d' % number, up)
        self.assertEqual(self.push(host, '/live/s/seg1.m4s', b'pushed-through'), 200)
        got = self.eventually(lambda: self.down.m4d('as.example.net', '/m4d/dp%d/s/seg1.m4s' % number)[0::2], (200, b'pushed-through'))
        self.assertEqual(got, (200, b'pushed-through'))

    def test_a172d1bda81a_a_distribution_of_mode_push_sends_the_objects_into_the_downstream_as_and_is_no_service_location(self):
        # table 8.8.3.1-1 (distributionConfigurations.mode): "pushed by the Media AS into a downstream Media AS at reference point M10"
        number = next(NUMBER)
        down_body = chc_dict(1, host='as.example.net', prefix='/m4d/dp%d/' % number, protocol=PUSH_INTERFACE_2, ingest={'mode': 'PUSH', 'baseURL': 'http://127.0.0.1/in%d/' % number})
        self.post(self.down, 'push-target%d' % number, down_body)
        host = 'ingest%d.example.net' % next(NUMBER)
        up = chc_dict(1, host='127.0.0.1', prefix='/m4d/u%d/' % number, protocol=PUSH_INTERFACE_2, ingest={'mode': 'PUSH', 'baseURL': 'http://%s/live/' % host},
                      dist={'baseURL': 'http://127.0.0.1:%d/m4d/u%d/' % (self.up.http_port, number)})
        up['distributionConfigurations'].append({'distributionId': 'to-down', 'mode': 'PUSH', 'baseURL': 'http://127.0.0.1:%d/in%d/' % (self.down.http_port, number)})
        self.post(self.up, 'push-source%d' % number, up)
        for name in ('one.m4s', 'sub/two.m4s'):
            self.assertEqual(self.push(host, '/live/' + name, name.encode()), 200)
        for name in ('one.m4s', 'sub/two.m4s'):
            self.assertEqual(self.eventually(lambda: self.down.m4d('as.example.net', '/m4d/dp%d/%s' % (number, name))[0::2], (200, name.encode())), (200, name.encode()))
        # the distribution of mode PUSH is no service location at the upstream AS
        self.assertEqual(self.up.m4d('127.0.0.1', '/in%d/one.m4s' % number)[0], 404)

    def test_490dba3edeaa_the_downstream_as_ingests_from_another_as_with_http_get_at_the_distribution_base_url(self):
        # TS 26.512 clause 8.2: "Media resources shall be ingested by the 5GMSd AS from the 5GMSd Application Provider or from another 5GMSd AS using HTTP [25]."
        _, prefix = self.downstream(self.upstream_pull())
        self.assertEqual(self.at_down(prefix, 'seg.m4s')[0::2], (200, b'segment'))
        self.assertEqual(self.at_down(prefix, 'missing.m4s')[0], 404)
        # the upstream AS got GET requests from the downstream one (the origin got one of them for the object that it has, one for the other)
        self.assertEqual(sorted(entry[:2] for entry in self.origin.log), [('GET', '/media/missing.m4s'), ('GET', '/media/seg.m4s')])


if __name__ == '__main__':
    unittest.main()
