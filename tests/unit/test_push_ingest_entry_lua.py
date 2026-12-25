'''Test of the read of the Media Streamer Entry of a contribution at M4u (TS 26.512 V19.3.0 clause 5.6.1, TS 26.501 V19.4.0 clause 4.3.3)'''

import os
import shutil
import subprocess
import tempfile
import unittest

import rt_5gms_as

RESTY = shutil.which('resty') or ('/usr/local/openresty/bin/resty' if os.path.exists('/usr/local/openresty/bin/resty') else None)
PROXIES = os.path.join(os.path.dirname(os.path.abspath(rt_5gms_as.__file__)), 'proxies')

SCRIPT = '''
package.path = "%s/?.lua;" .. package.path
local m = require "pushingest"
local cfg = {prefix = "/m4u/ps1/", distributions = {{dir = "%s", rules = {}}}%s}
local kind, path = m.entry_lookup(cfg, "%s")
print(tostring(kind) .. " " .. tostring(path))
'''


@unittest.skipIf(RESTY is None, 'the resty command of OpenResty is not available')
class MediaStreamerEntry(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.objects = os.path.join(self.dir, 'objects')
        os.makedirs(os.path.join(self.objects, 'in'))

    def lookup(self, rel, entry='in/manifest.mpd'):
        extra = ', entry = "%s"' % entry if entry is not None else ''
        out = subprocess.run([RESTY, '-e', SCRIPT % (PROXIES, self.objects, extra, rel)], capture_output=True, text=True, timeout=60, cwd=self.dir)
        self.assertEqual(out.returncode, 0, out.stderr)
        kind, path = out.stdout.strip().split(' ', 1)
        return kind, path

    def test_the_base_url_is_an_endpoint_that_answers(self):
        self.assertEqual(self.lookup('')[0], 'endpoint')
        self.assertEqual(self.lookup('', entry=None)[0], 'endpoint')

    def test_the_entry_point_document_is_read_when_the_source_has_put_it_there(self):
        self.assertEqual(self.lookup('in/manifest.mpd')[0], 'missing')
        with open(os.path.join(self.objects, 'in', 'manifest.mpd'), 'w') as f:
            f.write('<MPD/>')
        self.assertEqual(self.lookup('in/manifest.mpd'), ('document', os.path.join(self.objects, 'in', 'manifest.mpd')))

    def test_another_object_is_not_a_media_streamer_entry(self):
        with open(os.path.join(self.objects, 'in', 'seg1.m4s'), 'w') as f:
            f.write('x')
        self.assertEqual(self.lookup('in/seg1.m4s')[0], 'nil')
        self.assertEqual(self.lookup('in/manifest.mpd', entry=None)[0], 'nil')
        self.assertEqual(self.lookup('in/../secret')[0], 'nil')


if __name__ == '__main__':
    unittest.main()
