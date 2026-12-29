# The decoded processing of a Content Preparation Template and the decoded caching rules of a location that serves pushed objects belong to a distribution
# configuration, and the distribution configurations of one Content Hosting Configuration are served at the same path prefix: a Lua state of a web proxy worker
# process that has decoded the text of one sibling decodes the text of the next one, whichever the identifier of the location says. The tests that run the whole
# web proxy depend on how the requests spread over its worker processes; these call the functions of the modules twice in one Lua state, so that the outcome
# does not depend on it.
# License: 5G-MAG Public License (v1.0)
import os
import shutil
import subprocess
import unittest

import rt_5gms_as

RESTY = shutil.which('resty')
PROXIES = os.path.join(os.path.dirname(os.path.abspath(rt_5gms_as.__file__)), 'proxies')


@unittest.skipIf(RESTY is None, 'the resty command of OpenResty is not available')
class SiblingsInOneLuaState(unittest.TestCase):
    def run_script(self, script):
        out = subprocess.run([RESTY, '-e', 'package.path = "%s/?.lua;" .. package.path\n' % PROXIES + script], capture_output=True, text=True, timeout=60)
        self.assertEqual(out.returncode, 0, out.stderr)
        return out.stdout.split()

    def test_a_worker_that_has_the_processing_of_one_sibling_decodes_that_of_the_next_one_with_the_same_identifier(self):
        script = '''
local contentprep = require "contentprep"
local a = [==[{"replacements": [["http://origin.example/", "https://a.example/"]]}]==]
local b = [==[{"replacements": [["http://origin.example/", "https://b.example/"]]}]==]
-- the same identifier, as the siblings of one Content Hosting Configuration have the same path prefix
local first = contentprep.cfg("session:/m4d/ps1/:processing", a)
local second = contentprep.cfg("session:/m4d/ps1/:processing", b)
print(table.concat({first.replacements[1][2], second.replacements[1][2], tostring(first == contentprep.cfg("session:/m4d/ps1/:processing", a))}, " "))
'''
        self.assertEqual(self.run_script(script), ['https://a.example/', 'https://b.example/', 'true'])

    def test_a_worker_that_has_the_caching_rules_of_one_sibling_decodes_those_of_the_next_one_with_the_same_identifier(self):
        script = '''
local pushingest = require "pushingest"
local a = [==[[{"pattern": ".*", "noCache": false, "maxAge": 300}]]==]
local b = [==[[{"pattern": ".*", "noCache": false, "maxAge": 5}]]==]
local first = pushingest.cfg("session:/m4d/ps1/:rules", a)
local second = pushingest.cfg("session:/m4d/ps1/:rules", b)
print(table.concat({tostring(first[1].maxAge), tostring(second[1].maxAge), tostring(first == pushingest.cfg("session:/m4d/ps1/:rules", a))}, " "))
'''
        self.assertEqual(self.run_script(script), ['300', '5', 'true'])
