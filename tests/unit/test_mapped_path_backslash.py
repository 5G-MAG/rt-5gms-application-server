# A backslash of the mappedPath of a path rewrite rule is a character of the replacement (TS 26.510 table 8.8.3.1-1: the replacement for the matched portion of the
# request path), and the path that the origin gets has it as it is written. nginx reads the replacement of a rewrite directive as a string in quotation marks, in which
# a pair of backslashes is one backslash and a backslash with t, r, n or a quotation mark in front of it is the character of that escape: the origin got one backslash
# for two, a tab, a line end or a quotation mark for them.
# License: 5G-MAG Public License (v1.0)
import unittest

from tests.unit.as_rig import RealAS
from tests.unit import test_push_rewrite_rules as push

# (mappedPath, the path that the origin gets for a request of v/seg.m4s; a backslash of the request target is %5C)
CASES = (('/c\\d/', '/media/c%5Cd/seg.m4s'), ('/c\\\\d/', '/media/c%5C%5Cd/seg.m4s'), ('/c\\td/', '/media/c%5Ctd/seg.m4s'), ('/c\\n/', '/media/c%5Cn/seg.m4s'),
         ('/c\\r/', '/media/c%5Cr/seg.m4s'), ("/c\\'/", "/media/c%5C'/seg.m4s"), ('/c/\\', '/media/c/%5Cseg.m4s'), ('/c\\\\/', '/media/c%5C%5C/seg.m4s'))


class MappedPathBackslash(RealAS):
    def test_a_backslash_of_the_mapped_path_reaches_the_origin_as_it_is_written(self):
        for mapped, expected in CASES:
            with self.subTest(mapped=mapped):
                svc = self.provision(dist={'pathRewriteRules': [{'requestPathPattern': '^/v/', 'mappedPath': mapped}]})
                self.origin.log.clear()
                self.m4d(svc, 'v/seg.m4s')
                self.assertEqual([entry[1] for entry in self.origin.log], [expected])


@unittest.skipIf(push.RESTY is None, 'the resty command of OpenResty is not available')
class MappedPathBackslashOfPush(unittest.TestCase):
    # the ingest endpoint of a distribution that is fed by push-based ingest applies the same rules, and takes the replacement as it is written
    def test_a_backslash_of_the_mapped_path_is_a_character_of_the_path_of_an_object_that_is_pushed(self):
        rules = push.rules_of('/live1/', ('^/v/', '/c\\\\d\\t/'))
        self.assertEqual(push.MapPath.map(self, rules, '/live1/v/seg.cmfv'), ['c\\\\d\\t/seg.cmfv'])


if __name__ == '__main__':
    unittest.main()
