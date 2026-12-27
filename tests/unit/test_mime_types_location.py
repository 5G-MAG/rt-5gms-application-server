# Tests of where the AS finds the mime.types file of its web proxy: next to the nginx executable it found (an OpenResty that is not installed
# under /usr/local/openresty), before the fixed locations. Deployment robustness, not a 3GPP requirement: the specification is silent.
# License: 5G-MAG Public License (v1.0)
import asyncio
import logging
import os
import tempfile
import unittest
from unittest import mock

from rt_5gms_as.context import Context
from rt_5gms_as.proxies.openresty import OpenRestyWebProxy

from tests.unit.nginx_rig import CONFIG
from tests.unit.test_reload_failure import bare_proxy

BUILD = 'nginx version: openresty/1.27.1.1\nconfigure arguments: --with-http_ssl_module --with-threads'


class MimeTypesLocation(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        # an installation prefix of its own: <prefix>/nginx/sbin/nginx and <prefix>/nginx/conf/mime.types
        self.prefix = os.path.join(os.path.realpath(self.dir.name), 'prefix', 'nginx')
        os.makedirs(os.path.join(self.prefix, 'sbin'))
        os.makedirs(os.path.join(self.prefix, 'conf'))
        self.executable = os.path.join(self.prefix, 'sbin', 'nginx')
        self.mime_types = os.path.join(self.prefix, 'conf', 'mime.types')
        open(self.executable, 'w').close()
        with open(self.mime_types, 'w') as fh:
            fh.write('types { text/html html; }\n')
        config = os.path.join(self.dir.name, 'as.conf')
        with open(config, 'w') as fh:
            fh.write(CONFIG.format(d=self.dir.name, port=18080, extra=''))
        self.ctx = Context(config)
        self.ctx.setAppLog(logging.getLogger('test'))

    def written(self, executable, real_files=()):
        '''The nginx.conf that the AS writes when the web proxy executable is _executable_ and only the files of _real_files_ (and those of the
        prefix, which exist for real) are taken as the mime.types of the fixed locations'''
        fixed = ('/usr/local/openresty/nginx/conf/mime.types', '/etc/nginx/mime.types')
        real = os.path.isfile
        proxy = bare_proxy(OpenRestyWebProxy, self.ctx)
        with mock.patch('os.path.isfile', side_effect=lambda name: (name in real_files) if name in fixed else real(name)), \
                mock.patch.object(OpenRestyWebProxy, '_nginxBuildOptions', return_value=BUILD), \
                mock.patch.object(OpenRestyWebProxy, '_OpenRestyWebProxy__nginx', executable):
            asyncio.run(proxy.writeConfiguration())
        with open(os.path.join(self.dir.name, 'nginx.conf')) as fh:
            return fh.read()

    def test_the_mime_types_file_next_to_the_executable_is_found_when_the_fixed_locations_have_none(self):
        text = self.written(self.executable)
        self.assertIn('include             %s;' % self.mime_types, text)

    def test_the_mime_types_file_next_to_the_executable_goes_before_the_fixed_locations(self):
        text = self.written(self.executable, real_files=('/etc/nginx/mime.types', '/usr/local/openresty/nginx/conf/mime.types'))
        self.assertIn('include             %s;' % self.mime_types, text)

    def test_the_fixed_locations_still_serve_an_executable_without_a_mime_types_file_next_to_it(self):
        os.remove(self.mime_types)
        text = self.written(self.executable, real_files=('/etc/nginx/mime.types',))
        self.assertIn('include             /etc/nginx/mime.types;', text)

    def test_an_executable_that_is_not_known_yet_is_looked_up_before_the_mime_types_file_is_searched(self):
        # the configuration may be written before anything asked whether the web proxy is present (the class remembers the executable it found)
        executable = self.executable

        def found(cls):
            cls._OpenRestyWebProxy__nginx = executable
            return True
        with mock.patch.object(OpenRestyWebProxy, '_OpenRestyWebProxy__nginx', None), \
                mock.patch.object(OpenRestyWebProxy, 'isPresent', classmethod(found)):
            proxy = bare_proxy(OpenRestyWebProxy, self.ctx)
            real = os.path.isfile
            with mock.patch('os.path.isfile', side_effect=lambda name: False if name in ('/usr/local/openresty/nginx/conf/mime.types', '/etc/nginx/mime.types') else real(name)), \
                    mock.patch.object(OpenRestyWebProxy, '_nginxBuildOptions', return_value=BUILD):
                asyncio.run(proxy.writeConfiguration())
        with open(os.path.join(self.dir.name, 'nginx.conf')) as fh:
            self.assertIn('include             %s;' % self.mime_types, fh.read())

    def test_no_mime_types_file_anywhere_is_an_error(self):
        os.remove(self.mime_types)
        with self.assertRaises(FileNotFoundError):
            self.written(self.executable)


if __name__ == '__main__':
    unittest.main()
