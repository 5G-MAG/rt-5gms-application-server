# Tests, through the whole AS (HTTP requests of an M3 client to the M3 server of the AS, HTTP requests of a Media Player at M4d to its OpenResty, a mock origin), of the
# path rewrite rules of a distribution configuration of a pull-based ingest: TS 26.510 V19.2.0 table 8.8.3.1-1 (pathRewriteRules, requestPathPattern, mappedPath) and
# TS 26.512 V19.3.0 clause 8.2. Each test carries the identifiers of the requirement rows that it proves.
# License: 5G-MAG Public License (v1.0)
import unittest

from tests.unit.as_rig import RealAS, problem_of

HOSTING = '/content-hosting-configurations'


def rule(pattern, mapped):
    return {'requestPathPattern': pattern, 'mappedPath': mapped}


class PathRewriteRules(RealAS):
    def fetched(self, svc, path, origin_path, query=''):
        '''The request at M4d for the path is answered with what the origin has at origin_path (the origin answers with its own path as the body)'''
        self.origin.routes[origin_path] = self.origin.answer(200, {'Content-Type': 'application/octet-stream'}, origin_path.encode())
        self.origin.log.clear()
        status, _, body = self.m4d(svc, path + query)
        self.assertEqual((status, body), (200, origin_path.encode()), 'the origin got %s' % [entry[1] for entry in self.origin.log])
        self.assertEqual([entry[1] for entry in self.origin.log], [origin_path + query])

    def test_b3f9ddd64eb9_the_rules_are_an_ordered_list_of_at_least_one_and_only_the_first_matching_rule_applies(self):
        # table 8.8.3.1-1: "If multiple rules match a particular resource’s path, only the first matching rule, in order of appearance in this array, shall be applied."
        # and "If present, the array shall have at least one member."
        rules = [rule('^/skip/$', '/nowhere/'), rule('^/v/$', '/one/'), rule('^/v/$', '/two/'), rule('^/one/$', '/three/')]
        svc = self.provision(dist={'pathRewriteRules': rules})
        # the first of the two rules that match is the one that applies, and the mapped path is not matched again against the rules that follow
        self.fetched(svc, 'v/seg.m4s', '/media/one/seg.m4s')
        # in the other order the other rule is the first match
        svc = self.provision(dist={'pathRewriteRules': [rules[2], rules[1]]})
        self.fetched(svc, 'v/seg.m4s', '/media/two/seg.m4s')
        # a path that no rule matches is requested as it is
        self.fetched(svc, 'w/seg.m4s', '/media/w/seg.m4s')
        # the array of a distribution configuration that has one is not empty
        empty = self.provision(expect=400, dist={'pathRewriteRules': []})
        problem_of(self, empty.response, 400)
        self.assertEqual(self.server.m3.get(HOSTING + '/' + empty.id + '/active').status_code, 404)
        # and the property may be left out
        self.fetched(self.provision(), 'v/seg.m4s', '/media/v/seg.m4s')

    def test_a8ac06a01caa_the_mapped_path_replaces_the_portion_of_the_path_that_the_pattern_matches_and_the_leaf_is_kept(self):
        # table 8.8.3.1-1: "A replacement for the portion of the Media AS request path that matches requestPathPattern."
        # the portion that the pattern matches is replaced, the path segments before and after it and the leaf (with the query) are kept
        svc = self.provision(dist={'pathRewriteRules': [rule('/old/', '/new/')]})
        self.fetched(svc, 'a/old/b/seg.m4s', '/media/a/new/b/seg.m4s', '?x=1&y=two')
        # a pattern with a caret starts at the baseURL of the distribution
        svc = self.provision(dist={'pathRewriteRules': [rule('^/a/old/', '/z/')]})
        self.fetched(svc, 'a/old/b/seg.m4s', '/media/z/b/seg.m4s')
        self.fetched(svc, 'x/a/old/b/seg.m4s', '/media/x/a/old/b/seg.m4s')
        # a reference to a group of the pattern is replaced by what the group matched
        svc = self.provision(dist={'pathRewriteRules': [rule('^/v([0-9])/([a-z]+)/', '/video/$2/v$1/')]})
        self.fetched(svc, 'v2/abc/seg.m4s', '/media/video/abc/v2/seg.m4s')
        svc = self.provision(dist={'pathRewriteRules': [rule('/v([0-9])/([a-z]+)/', '/video/$2/v$1/')]})
        self.fetched(svc, 'p/v2/abc/seg.m4s', '/media/p/video/abc/v2/seg.m4s')

    def test_dbb2ef8970fd_the_pattern_is_compared_with_the_path_up_to_and_including_the_final_slash_and_the_leaf_is_excluded(self):
        # table 8.8.3.1-1: "A regular expression [36] against which the path part of each Media AS request URL, including the leading “/”, and up to and including the
        # final “/”, shall be compared. (Any leaf path element following the final “/” shall be excluded from this comparison.)"
        svc = self.provision(dist={'pathRewriteRules': [rule('^/a/b/$', '/x/')]})
        with self.subTest('the compared text is /a/b/ and $ ends it, so the pattern matches'):
            self.fetched(svc, 'a/b/seg.m4s', '/media/x/seg.m4s')
        with self.subTest('a longer directory does not match'):
            self.fetched(svc, 'a/b/c/seg.m4s', '/media/a/b/c/seg.m4s')
        with self.subTest('the query is no part of the path'):
            self.fetched(svc, 'a/b/other.bin', '/media/x/other.bin', '?q=1')
        # the leaf is excluded: a pattern that has to match the leaf, or a part of it, matches nothing, and the request is made as it came
        for pattern in (r'^/a/b/seg\.m4s$', '^/a/b/seg', 'b/seg.m4s', 'seg'):
            with self.subTest(pattern):
                svc = self.provision(dist={'pathRewriteRules': [rule(pattern, '/x/')]})
                self.fetched(svc, 'a/b/seg.m4s', '/media/a/b/seg.m4s')
        # a pattern that reaches to the end of the compared text is replaced by the mapped path and the leaf follows it
        for pattern in ('^/a/.*', '^/a/.*/$', '/b/.*', '^/a/(.*)$'):
            with self.subTest(pattern):
                svc = self.provision(dist={'pathRewriteRules': [rule(pattern, '/x/')]})
                self.fetched(svc, 'a/b/seg.m4s', '/media/x/seg.m4s' if pattern != '/b/.*' else '/media/a/x/seg.m4s')
        # the compared text ends with the final slash: a pattern that ends before it does not match with $
        svc = self.provision(dist={'pathRewriteRules': [rule('^/a/b$', '/x/')]})
        self.fetched(svc, 'a/b/seg.m4s', '/media/a/b/seg.m4s')
        # a value that is not a regular expression is refused
        bad = self.provision(expect=400, dist={'pathRewriteRules': [rule('(', '/x/')]})
        problem_of(self, bad.response, 400)
        self.assertEqual(self.server.m3.get(HOSTING + '/' + bad.id + '/active').status_code, 404)


if __name__ == '__main__':
    unittest.main()
