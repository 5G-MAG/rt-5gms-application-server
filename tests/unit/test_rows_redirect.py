# Tests, through the whole AS (HTTP requests of a Media Player at M4d to the OpenResty of the AS, two mock origins), of the handling of an HTTP 3xx redirect of the origin
# at reference point M2d or M10d: TS 26.512 V19.3.0 clause 8.2. Each test carries the identifiers of the requirement rows that it proves.
# License: 5G-MAG Public License (v1.0)
import unittest
from urllib.parse import urlsplit

from tests.unit.as_rig import RealAS
from tests.unit.nginx_rig import Origin

REDIRECTS = (301, 302, 303, 307, 308)


class Redirects(RealAS):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        # the location that the redirects point to is on another origin
        cls.target = Origin()
        cls.target.routes = {'/other/target.m4s': cls.target.answer(200, {'Content-Type': 'video/mp4'}, b'target')}
        for status in REDIRECTS:
            cls.target.routes['/other/target%d.m4s' % status] = cls.target.answer(200, {'Content-Type': 'video/mp4'}, b'target%d' % status)

    @classmethod
    def tearDownClass(cls):
        cls.target.stop()
        super().tearDownClass()

    def setUp(self):
        super().setUp()
        self.target.log.clear()

    def redirect(self, status, location):
        self.origin.routes['/media/r%d.m4s' % status] = self.origin.answer(status, {'Location': location}, b'')

    def endpoint(self, svc, response_headers):
        '''The M4d endpoint that the Location of the answer names, as (host, path with query)'''
        location = urlsplit(response_headers['location'])
        return location.netloc or svc.host, location.path + ('?' + location.query if location.query else '')

    def test_69235bdbd3af_a_redirect_of_the_origin_is_answered_with_an_equivalent_redirect_to_a_generated_m4d_endpoint(self):
        # TS 26.512 clause 8.2: "In the case where the 5GMSd Application Provider's origin server issues an HTTP 3xx redirect at reference point M2d pointing to another
        # location, or an upstream 5GMSd AS issues such a redirect at reference point M10d, the 5GMSd AS shall issue an equivalent HTTP redirect to the Media Player via
        # reference point M4d whose location is a dynamically generated M4d endpoint."
        svc = self.provision()
        origin_location = 'http://127.0.0.1:%d/other/target.m4s?z=1' % self.target.port
        endpoints = set()
        for status in REDIRECTS:
            with self.subTest(status=status):
                self.redirect(status, origin_location)
                answer = self.m4d(svc, 'r%d.m4s' % status)
                # equivalent: the same redirect status
                self.assertEqual(answer[0], status)
                host, path = self.endpoint(svc, answer[1])
                # the location is at M4d (below the distribution baseURL of the configuration), generated for this redirect, and not the location of the origin
                self.assertEqual(host, svc.host)
                self.assertTrue(path.startswith(svc.prefix + 'redir-'), path)
                self.assertNotIn(str(self.target.port), answer[1]['location'])
                endpoints.add(path.split('/target.m4s')[0])
        # an endpoint is generated per location of the targets (their directory) and kept while it is used: the redirects to the same directory lead to the same endpoint
        self.assertEqual(len(endpoints), 1)
        # the redirect is issued for every request, not only for the first one that the origin answered: the answer of the origin is not kept by the cache of the AS
        # (which would keep its status and lose its Location), with the caching directives of the default, of a rule for all status codes and of a rule for this one
        rules = [None, {'urlPatternFilter': '.*', 'cachingDirectives': {'maxAge': 60}},
                 {'urlPatternFilter': '.*', 'cachingDirectives': {'maxAge': 60, 'statusCodeFilters': [302]}},
                 {'urlPatternFilter': '.*', 'cachingDirectives': {'noCache': True, 'statusCodeFilters': [200]}}]
        for rule in rules:
            repeated = self.provision(dist={'cachingConfigurations': [rule]} if rule else {})
            for status in REDIRECTS:
                with self.subTest(rule=rule, repeated=status):
                    self.redirect(status, origin_location)
                    first = self.m4d(repeated, 'r%d.m4s' % status)
                    for _ in range(2):
                        again = self.m4d(repeated, 'r%d.m4s' % status)
                        self.assertEqual((again[0], again[1].get('location')), (status, first[1].get('location')))
        # a redirect to another directory has an endpoint of its own
        self.redirect(302, 'http://127.0.0.1:%d/another/dir/second.m4s' % self.target.port)
        other = self.endpoint(svc, self.m4d(svc, 'r302.m4s')[1])[1]
        self.assertNotEqual(other.split('/second.m4s')[0], endpoints.copy().pop())
        # a Location that is a relative reference is resolved against the request URL first, and the endpoint is the same kind
        self.redirect(307, '/media/rel-target.m4s')
        relative = self.m4d(svc, 'r307.m4s')
        self.assertEqual(relative[0], 307)
        self.assertTrue(self.endpoint(svc, relative[1])[1].startswith(svc.prefix + 'redir-'))
        # an answer that is not a redirect is passed on as it is
        self.assertEqual(self.m4d(svc, 'seg.m4s')[0::2], (200, b'segment'))

    def test_1287265804fd_a_request_to_the_generated_endpoint_is_rewritten_to_the_target_location_of_the_redirection(self):
        # TS 26.512 clause 8.2: "Requests to this location shall be rewritten by the 5GMSd AS to the target location of the M2d or M10d redirection, as appropriate."
        svc = self.provision()
        for status in REDIRECTS:
            with self.subTest(status=status):
                self.redirect(status, 'http://127.0.0.1:%d/other/target%d.m4s?z=%d' % (self.target.port, status, status))
                host, endpoint = self.endpoint(svc, self.m4d(svc, 'r%d.m4s' % status)[1])
                self.target.log.clear()
                status_followed, _, body = self.server.m4d(host, endpoint)
                self.assertEqual((status_followed, body), (200, b'target%d' % status))
                # the request that the Media Player made to the endpoint was made to the target location of the redirection, path and query, by GET
                self.assertEqual([entry[:2] for entry in self.target.log], [('GET', '/other/target%d.m4s?z=%d' % (status, status))])
        # the origin that issued the redirects got no request for the target path
        self.assertNotIn('/other/target.m4s', [entry[1].split('?')[0] for entry in self.origin.log])


if __name__ == '__main__':
    unittest.main()
