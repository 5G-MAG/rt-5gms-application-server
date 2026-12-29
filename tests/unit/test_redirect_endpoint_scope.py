# The endpoint that the web proxy generates for the redirect of an origin (clause 8.2: "the 5GMSd AS shall issue an equivalent HTTP redirect to the Media Player via
# reference point M4d whose location is a dynamically generated M4d endpoint") belongs to the M4d service location of the Content Hosting Configuration whose
# origin issued the redirect. Another Content Hosting Configuration that is served at the same path prefix on another host name (two Application Providers
# may choose the same path) does not lead to the target of that redirect. The whole AS runs (M3 provisioning, a real OpenResty, mock origins).
# License: 5G-MAG Public License (v1.0)
import http.client
import unittest
from urllib.parse import urlsplit

from tests.unit.as_rig import RealAS
from tests.unit.nginx_rig import Origin, chc_dict
from tests.unit.test_dynamic_redirect_lua import RESTY, run_lua

HOST_ONE = 'one.example.net'
HOST_TWO = 'two.example.net'
PREFIX = '/m4d/shared/'
HOSTING = '/content-hosting-configurations'


class RedirectEndpointScope(RealAS):
    def test_the_endpoint_of_a_redirect_is_not_served_for_the_other_content_hosting_configuration_at_the_same_path_prefix(self):
        target = Origin()
        self.addCleanup(target.stop)
        target.routes = {'/other/target.m4s': target.answer(200, {'Content-Type': 'video/mp4'}, b'target of the first origin')}
        second_origin = Origin()
        self.addCleanup(second_origin.stop)
        self.origin.routes['/media/r.m4s'] = self.origin.answer(302, {'Location': 'http://127.0.0.1:%d/other/target.m4s' % target.port}, b'')
        for name, host, origin_port in (('one', HOST_ONE, self.origin.port), ('two', HOST_TWO, second_origin.port)):
            response = self.server.m3.post(HOSTING + '/scope-' + name, json=chc_dict(origin_port, host=host, prefix=PREFIX))
            self.assertEqual(response.status_code, 201, response.text)
            self.addCleanup(lambda name=name: self.server.m3.delete(HOSTING + '/scope-' + name))
        # the first Content Hosting Configuration is redirected to a generated endpoint, which it serves
        status, headers, _ = self.server.m4d(HOST_ONE, PREFIX + 'r.m4s')
        self.assertEqual(status, 302)
        endpoint = urlsplit(headers['location']).path
        self.assertTrue(endpoint.startswith(PREFIX + 'redir-'), endpoint)
        self.assertEqual(self.server.m4d(HOST_ONE, endpoint)[2], b'target of the first origin')
        # the second one has no such resource, and is not the way to the target of the first one
        status, _, body = self.server.m4d(HOST_TWO, endpoint)
        self.assertEqual(status, 404)
        self.assertNotIn(b'target of the first origin', body)
        self.assertEqual(target.log[1:], [], 'the target was asked for more than the one request of the first Content Hosting Configuration')


@unittest.skipIf(RESTY is None, 'the resty command of OpenResty is not available')
class EndpointScopeOfTheMap(unittest.TestCase):
    def test_an_endpoint_leads_to_its_target_for_its_own_scope_only(self):
        out = run_lua('''
local function show(a, b, c) print(a .. "|" .. b .. "|" .. tostring(c)) end
local endpoint = d.get("/m4d/ps/", "http://t.example/x/", "session-one")
local same = d.get("/m4d/ps/", "http://t.example/x/", "session-one")
local other = d.get("/m4d/ps/", "http://t.example/x/", "session-two")
print(tostring(endpoint == same) .. "|" .. tostring(endpoint ~= other))
show(d.mapUrl("/m4d/ps/", "http://o.example/", "/" .. endpoint:sub(#"/m4d/ps/" + 1) .. "b.m4s", "session-one"))
show(d.mapUrl("/m4d/ps/", "http://o.example/", "/" .. endpoint:sub(#"/m4d/ps/" + 1) .. "b.m4s", "session-two"))
''')
        self.assertEqual(out[0], 'true|true')
        self.assertEqual(out[1], 'http://t.example/x/|/b.m4s|true')
        self.assertTrue(out[2].startswith('http://o.example/|/redir-') and out[2].endswith('/b.m4s|false'), out[2])
