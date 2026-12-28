# A back-reference of a requestPathPattern of a path rewrite rule (TS 26.510 table 8.8.3.1-1, a regular expression of ECMA-262): \1 names the first group of the
# pattern as the Media Application Provider wrote it, whether the pattern starts with ^ or not (the rule that the AS writes for the web proxy has a group of its
# own in front of the groups of a pattern that does not start with ^).
# License: 5G-MAG Public License (v1.0)
import unittest

from tests.unit.as_rig import RealAS
from tests.unit import test_push_rewrite_rules as push


def rule(pattern, mapped):
    return {'requestPathPattern': pattern, 'mappedPath': mapped}


class BackReference(RealAS):
    def served(self, pattern, mapped, request, origin_path):
        '''The status of a request at M4d for a distribution with the one rule, and the paths that the origin got'''
        self.origin.routes[origin_path] = self.origin.answer(200, {'Content-Type': 'application/octet-stream'}, origin_path.encode())
        svc = self.provision(dist={'pathRewriteRules': [rule(pattern, mapped)]})
        self.origin.log.clear()
        status = self.m4d(svc, request)[0]
        return status, [entry[1] for entry in self.origin.log]

    def test_a_back_reference_of_a_pattern_without_a_caret_names_the_group_of_the_pattern(self):
        # (ab)\1 is abab; with the head group of the AS in front it named that group and matched nothing
        self.assertEqual(self.served(r'(ab)\1/', 'x/', 'abab/seg.m4s', '/media/x/seg.m4s'), (200, ['/media/x/seg.m4s']))
        self.assertEqual(self.served(r'(ab)\1/', 'x/', 'abac/seg.m4s', '/media/abac/seg.m4s'), (200, ['/media/abac/seg.m4s']))

    def test_the_second_back_reference_and_a_reference_in_the_mapped_path_name_the_groups_of_the_pattern_as_written(self):
        self.assertEqual(self.served(r'([a-z]+)-([0-9]+)-\2-\1/', 'y/$2/$1/', 'v/abc-42-42-abc/seg.m4s', '/media/v/y/42/abc/seg.m4s'),
                         (200, ['/media/v/y/42/abc/seg.m4s']))
        # a group that was not the one named does not match
        self.assertEqual(self.served(r'([a-z]+)-([0-9]+)-\2-\1/', 'y/$2/$1/', 'v/abc-42-42-abd/seg.m4s', '/media/v/abc-42-42-abd/seg.m4s'),
                         (200, ['/media/v/abc-42-42-abd/seg.m4s']))

    def test_a_back_reference_of_a_pattern_with_a_caret_is_as_before(self):
        self.assertEqual(self.served(r'^/([a-z]+)-([0-9]+)-\2-\1/', '/y/$2/$1/', 'abc-42-42-abc/seg.m4s', '/media/y/42/abc/seg.m4s'), (200, ['/media/y/42/abc/seg.m4s']))

    def test_a_back_reference_of_a_pattern_with_ten_groups_names_the_tenth_group(self):
        ten = ''.join('(%s)' % letter for letter in 'abcdefghij')
        # the tenth group is numbered 11 in the rule: \10 of the pattern is still the tenth group
        self.assertEqual(self.served(r'%s\10/' % ten, 'z/', 'abcdefghijj/seg.m4s', '/media/z/seg.m4s'), (200, ['/media/z/seg.m4s']))
        self.assertEqual(self.served(r'(a)\1(b)\2/', 'z/', 'aabb/seg.m4s', '/media/z/seg.m4s'), (200, ['/media/z/seg.m4s']))

    def test_a_character_class_with_an_escaped_bracket_does_not_hide_the_back_reference_that_follows_it(self):
        self.assertEqual(self.served(r'([\]a])\1/', 'z/', ']]/seg.m4s', '/media/z/seg.m4s'), (200, ['/media/z/seg.m4s']))


@unittest.skipIf(push.RESTY is None, 'the resty command of OpenResty is not available')
class BackReferenceOfPush(unittest.TestCase):
    # the rules of a distribution that is fed by push-based ingest are the same rules, applied by the Lua of the ingest endpoint
    map = push.MapPath.map

    def test_a_back_reference_of_a_pattern_without_a_caret_names_the_group_of_the_pattern_in_the_path_of_a_pushed_object(self):
        rules = push.rules_of('/live1/', (r'(ab)\1/', 'x/'), (r'([a-z]+)-([0-9]+)-\2-\1/', 'y/$2/$1/'))
        self.assertEqual(self.map(rules, '/live1/abab/seg.cmfv', '/live1/abac/seg.cmfv', '/live1/v/abc-42-42-abc/seg.cmfv'),
                         ['x/seg.cmfv', 'abac/seg.cmfv', 'v/y/42/abc/seg.cmfv'])


if __name__ == '__main__':
    unittest.main()
