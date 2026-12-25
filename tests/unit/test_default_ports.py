# Test of the listening port of the M3 interface (case 5d821ba487b1 of the 5GMS AS audit: the default listening port number).
# License: 5G-MAG Public License (v1.0)
import logging
import os
import tempfile
import unittest
from unittest import mock

from rt_5gms_as.context import Context

BASE = '''[DEFAULT]
log_dir = {d}/log
run_dir = {d}/run
[5gms_as]
cache_dir = {d}/as/cache
docroot = {d}/as/docroots
certificates_cache = {d}/as/certificates
{extra}
'''


class M3Port(unittest.TestCase):
    '''implementation choice (the specification is silent): the default listening port number of HTTP, 80, is the port of M3 when the option m3_port is
    not set, unless the web proxy listens on it at reference point M4 or the AS cannot bind it, in which case the previous default 7777 stands'''

    def context(self, extra=''):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        config = os.path.join(directory.name, 'as.conf')
        with open(config, 'w') as fh:
            fh.write(BASE.format(d=directory.name, extra=extra))
        ctx = Context(config)
        ctx.setAppLog(logging.getLogger('test'))
        return ctx

    def test_5d821ba487b1_an_unset_m3_port_is_the_default_port_of_http_when_the_web_proxy_does_not_use_it(self):
        ctx = self.context('m3_listen = 127.0.0.1\nhttp_port = 8080')
        with mock.patch.object(Context, 'canBind', return_value=True) as can_bind:
            self.assertEqual(ctx.m3Port(), 80)
        can_bind.assert_called_once_with('127.0.0.1', 80)

    def test_5d821ba487b1_the_port_of_the_web_proxy_is_not_taken_for_m3(self):
        # the web proxy listens on http_port (default 80) of every address: a second listener on it would fail
        ctx = self.context('m3_listen = 127.0.0.1')
        with mock.patch.object(Context, 'canBind', return_value=True):
            self.assertEqual(ctx.m3Port(), 7777)

    def test_5d821ba487b1_a_port_that_cannot_be_bound_leaves_the_previous_default(self):
        ctx = self.context('m3_listen = 127.0.0.1\nhttp_port = 8080')
        with mock.patch.object(Context, 'canBind', return_value=False):
            self.assertEqual(ctx.m3Port(), 7777)

    def test_5d821ba487b1_a_configured_m3_port_is_taken_as_it_is(self):
        ctx = self.context('m3_listen = 127.0.0.1\nhttp_port = 8080\nm3_port = 7010')
        with mock.patch.object(Context, 'canBind', return_value=True) as can_bind:
            self.assertEqual(ctx.m3Port(), 7010)
        can_bind.assert_not_called()

    def test_5d821ba487b1_can_bind_tells_a_port_that_is_taken(self):
        import socket
        with socket.socket() as holder:
            holder.bind(('127.0.0.1', 0))
            holder.listen(1)
            port = holder.getsockname()[1]
            self.assertFalse(Context.canBind('127.0.0.1', port))
        self.assertTrue(Context.canBind('127.0.0.1', port))


if __name__ == '__main__':
    unittest.main()
