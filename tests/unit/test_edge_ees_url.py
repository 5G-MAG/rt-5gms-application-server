# The option ees_url of the section 5gms_as.edge is the apiRoot of the EES: a value that cannot be a URL is a mistake of the configuration, which the AS reports at
# its start in one line of its log and ends with a status that is not 0, and not with the traceback of a ValueError of the URL parser.
# License: 5G-MAG Public License (v1.0)
import os
import subprocess
import sys
import tempfile
import unittest

import rt_5gms_as
from rt_5gms_as import edge
from tests.unit.nginx_rig import CONFIG, free_port
from tests.unit.test_edge_eas import FakeContext, MINIMAL, SECTION

# an address that the URL parser refuses: a bracket that is not closed and a bracketed host that is not an IP address
BAD = ('https://[::1/x', 'https://[zz]/x')


class EesUrl(unittest.TestCase):
    def test_an_ees_url_that_is_not_a_url_is_an_edge_configuration_error_that_names_the_option(self):
        for ees_url in BAD:
            with self.subTest(ees_url=ees_url):
                with self.assertRaises(edge.EdgeConfigError) as caught:
                    edge.from_context(FakeContext({**MINIMAL, (SECTION, 'ees_url'): ees_url}))
                self.assertIn('ees_url', str(caught.exception))
                self.assertNotIn(ees_url, str(caught.exception))

    def test_the_as_does_not_start_with_an_ees_url_that_is_not_a_url_and_says_why_in_one_line(self):
        for ees_url in BAD:
            with self.subTest(ees_url=ees_url):
                with tempfile.TemporaryDirectory(dir=os.environ.get('TMPDIR')) as path:
                    for sub in ('log', 'run', 'temp'):
                        os.makedirs(os.path.join(path, sub))
                    config = os.path.join(path, 'as.conf')
                    extra = '[5gms_as.edge]\n' + ''.join('%s = %s\n' % (name, value) for (section, name), value in MINIMAL.items() if name != 'ees_url') + 'ees_url = %s\n' % ees_url
                    with open(config, 'w') as fh:
                        fh.write(CONFIG.format(d=path, port=free_port(), extra='').replace('m3_port = 7777', 'm3_port = %d' % free_port()) + extra)
                    env = dict(os.environ, PYTHONPATH=os.path.dirname(os.path.dirname(os.path.abspath(rt_5gms_as.__file__))))
                    done = subprocess.run([sys.executable, '-m', 'rt_5gms_as.app', '-c', config], capture_output=True, text=True, timeout=60, env=env)
                    output = done.stdout + done.stderr
                    self.assertNotEqual(done.returncode, 0, output)
                    self.assertNotIn('Traceback', output)
                    complaints = [line for line in output.splitlines() if 'ees_url' in line]
                    self.assertEqual(len(complaints), 1, output)
                    self.assertNotIn(ees_url, complaints[0])


if __name__ == '__main__':
    unittest.main()
