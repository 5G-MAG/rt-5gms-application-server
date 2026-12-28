# A top-level alternation in the requestPathPattern of a path rewrite rule (TS 26.510 table 8.8.3.1-1: a regular expression compared with the request path): each
# alternative is applied as the Media Application Provider wrote it. The rule that the AS writes for nginx put the head of the path in front of the whole pattern and
# the end of the path behind it, so that the vertical bar split the rule itself: only one of the alternatives was rewritten into the path for the origin.
# License: 5G-MAG Public License (v1.0)
import unittest

from rt_5gms_as.utils import top_level_alternatives
from tests.unit.as_rig import RealAS
from tests.unit import test_push_rewrite_rules as push


def rewrite(pattern, mapped):
    return {'pathRewriteRules': [{'requestPathPattern': pattern, 'mappedPath': mapped}]}


class Alternation(RealAS):
    def origin_got(self, svc, path):
        '''The path that the origin gets for the request at M4d (the origin answers every path)'''
        self.origin.routes.clear()
        self.origin.log.clear()
        self.m4d(svc, path)
        return [entry[1] for entry in self.origin.log]

    def got(self, pattern, mapped, *requests):
        svc = self.provision(dist=rewrite(pattern, mapped))
        return [self.origin_got(svc, request) for request in requests]

    def test_every_alternative_of_a_pattern_without_a_caret_is_applied(self):
        self.assertEqual(self.got('a/|b/', 'x/', 'a/seg.m4s', 'b/seg.m4s', 'c/seg.m4s', 'q/b/a/seg.m4s'),
                         [['/media/x/seg.m4s'], ['/media/x/seg.m4s'], ['/media/c/seg.m4s'], ['/media/q/x/a/seg.m4s']])

    def test_every_alternative_of_a_pattern_that_starts_with_a_caret_is_applied_at_the_start_of_the_path(self):
        self.assertEqual(self.got('^/a/|^/b/', '/x/', 'a/seg.m4s', 'b/seg.m4s', 'c/b/seg.m4s'), [['/media/x/seg.m4s'], ['/media/x/seg.m4s'], ['/media/c/b/seg.m4s']])

    def test_an_alternative_with_a_caret_next_to_one_without_is_applied_at_the_start_and_the_other_anywhere(self):
        self.assertEqual(self.got('^/a/|/b/', '/x/', 'a/seg.m4s', 'b/seg.m4s', 'c/b/seg.m4s', 'c/a/seg.m4s'),
                         [['/media/x/seg.m4s'], ['/media/x/seg.m4s'], ['/media/c/x/seg.m4s'], ['/media/c/a/seg.m4s']])

    def test_an_alternative_that_ends_in_the_end_anchor_ends_the_comparison_at_the_final_slash(self):
        self.assertEqual(self.got('^/a/$|^/b/', '/x/', 'a/seg.m4s', 'a/c/seg.m4s', 'b/c/seg.m4s'), [['/media/x/seg.m4s'], ['/media/a/c/seg.m4s'], ['/media/x/c/seg.m4s']])

    def test_the_references_to_the_groups_are_those_of_the_pattern_as_written_whatever_the_alternative_that_matched(self):
        self.assertEqual(self.got('v(1)/|w(2)/', 'x$1$2/', 'v1/seg.m4s', 'w2/seg.m4s'), [['/media/x1/seg.m4s'], ['/media/x2/seg.m4s']])
        self.assertEqual(self.got('^/v(1)/|^/w(2)/', '/x$1$2/', 'v1/seg.m4s', 'w2/seg.m4s'), [['/media/x1/seg.m4s'], ['/media/x2/seg.m4s']])

    def test_a_back_reference_names_the_group_of_the_pattern_as_written_in_every_alternative(self):
        self.assertEqual(self.got(r'(a)\1/|(b)\2/', 'x/', 'aa/seg.m4s', 'bb/seg.m4s', 'ab/seg.m4s'), [['/media/x/seg.m4s'], ['/media/x/seg.m4s'], ['/media/ab/seg.m4s']])

    def test_a_vertical_bar_in_a_group_in_a_class_or_escaped_is_not_an_alternative_of_the_pattern(self):
        for pattern, request, expected in (('(a|b)/', 'b/seg.m4s', '/media/x/seg.m4s'), ('[|]/', 'a%7C/seg.m4s', '/media/ax/seg.m4s'), (r'a\|b/', 'a%7Cb/seg.m4s', '/media/x/seg.m4s')):
            with self.subTest(pattern=pattern):
                self.assertEqual(self.got(pattern, 'x/', request), [[expected]])

    def test_an_alternation_in_a_group_does_not_end_the_alternatives_of_the_top_level(self):
        self.assertEqual(self.got('(?:a|b)c/|d/', 'x/', 'bc/seg.m4s', 'd/seg.m4s', 'ac/seg.m4s', 'c/seg.m4s'),
                         [['/media/x/seg.m4s'], ['/media/x/seg.m4s'], ['/media/x/seg.m4s'], ['/media/c/seg.m4s']])


class Alternatives(unittest.TestCase):
    def test_the_alternatives_are_the_parts_between_the_vertical_bars_that_are_not_in_a_group_a_class_or_escaped(self):
        for pattern, expected in (('a', ['a']), ('a/|b/', ['a/', 'b/']), ('|a|', ['', 'a', '']), ('(a|b)/|c', ['(a|b)/', 'c']), ('(?:a|(b|c))|d', ['(?:a|(b|c))', 'd']),
                                  (r'a\|b|c', [r'a\|b', 'c']), (r'a\\|b', [r'a\\', 'b']), ('[|]|a', ['[|]', 'a']), ('[^|]|a', ['[^|]', 'a']), ('[]|]|a', ['[]|]', 'a']),
                                  ('[[:alpha:]|]|a', ['[[:alpha:]|]', 'a']), ('(?#a|b)c|d', ['(?#a|b)c', 'd']), ('a(?i)|b', ['a(?i)', 'b'])):
            with self.subTest(pattern=pattern):
                self.assertEqual(top_level_alternatives(pattern), expected)


@unittest.skipIf(push.RESTY is None, 'the resty command of OpenResty is not available')
class AlternationOfPush(unittest.TestCase):
    # the rules of a distribution that is fed by push-based ingest are the same rules, applied by the Lua of the ingest endpoint
    map = push.MapPath.map

    def test_every_alternative_is_applied_to_the_path_of_an_object_that_is_pushed(self):
        for pattern, mapped, expected in (('a/|b/', 'x/', ['x/seg.cmfv', 'x/seg.cmfv', 'c/seg.cmfv']), ('^/a/|^/b/', '/x/', ['x/seg.cmfv', 'x/seg.cmfv', 'c/seg.cmfv'])):
            with self.subTest(pattern=pattern):
                rules = push.rules_of('/live1/', (pattern, mapped))
                self.assertEqual(push.MapPath.map(self, rules, '/live1/a/seg.cmfv', '/live1/b/seg.cmfv', '/live1/c/seg.cmfv'), expected)


if __name__ == '__main__':
    unittest.main()
