# The option core_url of the section 5gms_as.capif is the apiRoot of the CAPIF core function: a value that cannot be a URL is a mistake of the configuration,
# which the AS reports at its start in one line of its log and ends with a status that is not 0, and not with the traceback of an exception of the HTTP library.
# License: 5G-MAG Public License (v1.0)
import os
import subprocess
import sys
import unittest

import rt_5gms_as
from rt_5gms_as import capif
from tests.unit.capif_support import Directory, HAVE_OPENSSL, Key, capif_options
from tests.unit.nginx_rig import CONFIG, free_port
from tests.unit.test_oauth import FakeContext

BAD = ('http://[::1/capif', 'https://ccf.example:abc/capif', 'http://[zz]/capif', 'http://ccf.example/\x7fcapif')


@unittest.skipUnless(HAVE_OPENSSL, 'needs the openssl program to make keys')
class CoreUrl(unittest.TestCase):
    def setUp(self):
        self.directory = Directory()
        self.path = self.directory.__enter__()
        self.addCleanup(self.directory.__exit__)
        self.key = Key(self.path, 'core')

    def options(self, core_url):
        return capif_options(self.path, self.key.public_path, core_url=core_url)

    def test_a_core_url_that_is_not_a_url_is_a_configuration_error(self):
        for core_url in BAD:
            with self.subTest(core_url=core_url):
                with self.assertRaises(capif.CapifConfigError) as caught:
                    capif.CapifConfig.from_context(FakeContext({'5gms_as.capif': self.options(core_url)}))
                self.assertIn('core_url', str(caught.exception))

    def test_the_as_does_not_start_with_a_core_url_that_is_not_a_url_and_says_why_in_one_line(self):
        for core_url in BAD[:2]:
            with self.subTest(core_url=core_url):
                for sub in ('log', 'run', 'temp'):
                    os.makedirs(os.path.join(self.path, sub), exist_ok=True)
                config = os.path.join(self.path, 'as.conf')
                extra = '[5gms_as.capif]\n' + ''.join('%s = %s\n' % item for item in self.options(core_url).items())
                with open(config, 'w') as fh:
                    fh.write(CONFIG.format(d=self.path, port=free_port(), extra='').replace('m3_port = 7777', 'm3_port = %d' % free_port()) + extra)
                env = dict(os.environ, PYTHONPATH=os.path.dirname(os.path.dirname(os.path.abspath(rt_5gms_as.__file__))))
                done = subprocess.run([sys.executable, '-m', 'rt_5gms_as.app', '-c', config], capture_output=True, text=True, timeout=60, env=env)
                output = done.stdout + done.stderr
                self.assertNotEqual(done.returncode, 0, output)
                self.assertNotIn('Traceback', output)
                complaints = [line for line in output.splitlines() if 'core_url' in line]
                self.assertEqual(len(complaints), 1, output)
                self.assertNotIn(core_url, complaints[0])


if __name__ == '__main__':
    unittest.main()
