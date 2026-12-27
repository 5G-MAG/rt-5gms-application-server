# The path rewrite rules of a distribution that is fed by push-based ingest (TS 26.510 table 8.8.3.1-1, pathRewriteRules): the Lua of the ingest endpoint
# applies the rules that the AS writes for nginx. A rule whose pattern does not start with ^ has a named group of the AS in front of the pattern, which the
# substitution of the Lua module (ngx.re.sub) cannot write ("named captures not supported yet"), so it was never applied and the object was stored under the
# path that the source gave it.
# License: 5G-MAG Public License (v1.0)
import json
import os
import shutil
import subprocess
import tempfile
import time
import unittest

import rt_5gms_as
from rt_5gms_as.proxies.openresty import OpenRestyLocationConfig
from tests.unit.nginx_rig import HAVE_NGINX, Proxy
from tests.unit.test_ingest_base_query import FakeContext
from tests.unit.test_push_ingest import IF1, IF2, INGEST, M4D, push_chc

RESTY = shutil.which('resty') or ('/usr/local/openresty/bin/resty' if os.path.exists('/usr/local/openresty/bin/resty') else None)
PROXIES = os.path.join(os.path.dirname(os.path.abspath(rt_5gms_as.__file__)), 'proxies')

SCRIPT = '''
package.path = "%s/?.lua;" .. package.path
local cjson = require "cjson"
local m = require "pushingest"
local job = cjson.decode(io.read("*a"))
local out = {}
for i, case in ipairs(job.cases) do
    local mapped = m.map_path(job.rules, case, job.prefix)
    out[i] = mapped == nil and cjson.null or mapped
end
print(cjson.encode(out))
'''


def rules_of(prefix, *rules):
    '''The rules as the AS writes them for the ingest endpoint of a distribution whose ingest baseURL has the path prefix'''
    locn = OpenRestyLocationConfig(FakeContext(), prefix, '', 'ps')
    for rule in rules:
        assert locn.addRewriteRule(*rule)
    return [list(rule) for rule in locn.rewrite_rules]


@unittest.skipIf(RESTY is None, 'the resty command of OpenResty is not available')
class MapPath(unittest.TestCase):
    def map(self, rules, *uris, prefix='/live1/'):
        with tempfile.TemporaryDirectory(dir=os.environ.get('TMPDIR')) as cwd:
            out = subprocess.run([RESTY, '-e', SCRIPT % PROXIES, ], input=json.dumps({'rules': rules, 'cases': list(uris), 'prefix': prefix}),
                                 capture_output=True, text=True, timeout=60, cwd=cwd)
        self.assertEqual(out.returncode, 0, out.stderr)
        return json.loads(out.stdout.strip().splitlines()[-1])

    def test_a_pattern_that_does_not_start_with_a_caret_is_applied_to_the_path_after_the_ingest_base_url(self):
        rules = rules_of('/live1/', ('v1/', 'video/'))
        self.assertEqual(self.map(rules, '/live1/v1/seg.cmfv', '/live1/asset/v1/seg.cmfv', '/live1/v2/seg.cmfv'),
                         ['video/seg.cmfv', 'asset/video/seg.cmfv', 'v2/seg.cmfv'])

    def test_the_leaf_is_excluded_from_the_comparison_so_that_it_is_given_back_after_a_wildcard_and_never_matched(self):
        # table 8.8.3.1-1 of TS 26.510: the pattern is compared with the path up to and including the final slash ("Any leaf path element following the final / shall be
        # excluded from this comparison")
        self.assertEqual(self.map(rules_of('/live1/', ('^/a/.*', '/x/')), '/live1/a/b/seg.cmfv'), ['x/seg.cmfv'])
        self.assertEqual(self.map(rules_of('/live1/', ('/b/.*', '/x/')), '/live1/a/b/seg.cmfv'), ['a/x/seg.cmfv'])
        for pattern in (r'^/a/b/seg\.cmfv$', '^/a/b/seg', 'b/seg.cmfv', 'seg'):
            with self.subTest(pattern):
                self.assertEqual(self.map(rules_of('/live1/', (pattern, '/x/')), '/live1/a/b/seg.cmfv'), ['a/b/seg.cmfv'])

    def test_a_reference_to_a_group_names_the_group_of_the_pattern_as_it_is_written(self):
        rules = rules_of('/live1/', ('v1/([a-z]+)/([0-9]+)/', 'video/$2/$1/'))
        self.assertEqual(self.map(rules, '/live1/v1/abc/42/seg.cmfv'), ['video/42/abc/seg.cmfv'])
        # the same with a pattern that starts with ^, whose rule has no group of the AS in front
        rules = rules_of('/live1/', ('^/v1/([a-z]+)/([0-9]+)/', '/video/$2/$1/'))
        self.assertEqual(self.map(rules, '/live1/v1/abc/42/seg.cmfv'), ['video/42/abc/seg.cmfv'])

    def test_a_pattern_with_many_groups_is_applied_whatever_the_number_of_its_groups(self):
        # the groups that the AS adds to the rule have no number above nine (nginx reads $10 as $1 followed by a zero)
        for count in (6, 7, 8, 9, 12):
            groups = '(a)' * count
            rules = rules_of('/live1/', ('v1/' + groups + '/', 'x/$1/'), ('^/w1/' + groups + '/', '/y/$1/'), ('^/z1/' + groups + '/$', '/z/$1/'))
            with self.subTest(count=count):
                self.assertEqual(self.map(rules, '/live1/v1/' + 'a' * count + '/d/seg.cmfv', '/live1/w1/' + 'a' * count + '/d/seg.cmfv', '/live1/z1/' + 'a' * count + '/'),
                                 ['x/a/d/seg.cmfv', 'y/a/d/seg.cmfv', 'z/a/'])

    def test_the_query_and_the_leaf_are_kept_and_the_first_rule_that_matches_applies(self):
        rules = rules_of('/live1/', ('a/', 'first/'), ('v1/', 'second/'), ('v1/', 'third/'))
        self.assertEqual(self.map(rules, '/live1/v1/seg.cmfv', '/live1/a/v1/seg.cmfv', '/live1/x/seg.cmfv'), ['second/seg.cmfv', 'first/v1/seg.cmfv', 'x/seg.cmfv'])

    def test_a_group_of_the_pattern_that_did_not_take_part_in_the_match_is_empty(self):
        rules = rules_of('/live1/', ('v1/(a)?(b)/', 'x/$1/$2/'))
        self.assertEqual(self.map(rules, '/live1/v1/b/seg.cmfv', '/live1/v1/ab/seg.cmfv'), ['x//b/seg.cmfv', 'x/a/b/seg.cmfv'])

    def test_a_dollar_sign_written_twice_is_one_dollar_sign(self):
        # the rule of the egest of a Content Publishing Configuration escapes the dollar signs of a path as $$
        rules = [['^/live1/a\\$b/seg$', '/live1/c$$d/seg']]
        self.assertEqual(self.map(rules, '/live1/a$b/seg'), ['c$d/seg'])


@unittest.skipUnless(HAVE_NGINX, 'no openresty binary')
class Pushed(unittest.TestCase):
    def start(self, chc):
        self.proxy = Proxy({'c1': chc})
        self.addCleanup(self.proxy.stop)

    def push(self, path, body=b'segment', method='PUT'):
        return self.proxy.send(method, INGEST, '/live1/' + path, body)

    def distributed(self, path):
        return self.proxy.get(M4D, '/m4d/ps1/' + path)

    def test_an_object_is_distributed_at_the_path_that_a_rule_without_a_caret_maps_it_to(self):
        for protocol in (IF1, IF2):
            with self.subTest(protocol=protocol):
                self.start(push_chc(protocol, dist={'pathRewriteRules': [{'requestPathPattern': 'v1/', 'mappedPath': 'video/'}]}))
                self.assertEqual(self.push('asset/v1/seg1.cmfv', b'one')[0], 200)
                self.assertEqual(self.distributed('asset/video/seg1.cmfv')[2], b'one')
                self.assertEqual(self.distributed('asset/v1/seg1.cmfv')[0], 404)
                self.proxy.stop()

    def test_a_reference_to_a_group_is_replaced_by_the_group_of_the_pattern(self):
        self.start(push_chc(IF2, dist={'pathRewriteRules': [{'requestPathPattern': 'v1/([a-z]+)/([0-9]+)/', 'mappedPath': 'video/$2/$1/'}]}))
        self.assertEqual(self.push('v1/abc/42/seg1.cmfv', b'one')[0], 200)
        self.assertEqual(self.distributed('video/42/abc/seg1.cmfv')[2], b'one')
        self.assertEqual(self.distributed('v1/abc/42/seg1.cmfv')[0], 404)

    def test_a_rule_without_a_caret_and_a_rule_with_one_do_the_same(self):
        for pattern, mapped in (('v1/', 'video/'), ('^/v1/', '/video/')):
            with self.subTest(pattern=pattern):
                self.start(push_chc(IF2, dist={'pathRewriteRules': [{'requestPathPattern': pattern, 'mappedPath': mapped}]}))
                self.assertEqual(self.push('v1/seg1.cmfv', b'one')[0], 200)
                self.assertEqual(self.distributed('video/seg1.cmfv')[2], b'one')
                self.proxy.stop()

    def test_the_object_that_is_sent_on_to_the_downstream_as_has_the_path_that_the_rule_without_a_caret_gives(self):
        down = Proxy({'d1': push_chc(IF1, base='http://127.0.0.1/down/')})
        self.addCleanup(down.stop)
        chc = push_chc(IF1)
        chc['distributionConfigurations'].append(
            {'distributionId': 'to-down', 'mode': 'PUSH', 'baseURL': 'http://127.0.0.1:%d/down/' % down.port,
             'pathRewriteRules': [{'requestPathPattern': 'v1/', 'mappedPath': 'video/'}]})
        self.start(chc)
        self.assertEqual(self.push('v1/seg1.cmfv', b'upstream-object')[0], 200)
        deadline = time.time() + 10
        got = (404, {}, b'')
        while time.time() < deadline and got[0] != 200:
            got = down.get(M4D, '/m4d/ps1/video/seg1.cmfv')
            time.sleep(0.1)
        self.assertEqual(got[2], b'upstream-object')
        self.assertEqual(down.get(M4D, '/m4d/ps1/v1/seg1.cmfv')[0], 404)


if __name__ == '__main__':
    unittest.main()
