# Unit tests of the startup check of the host of the AS for L4S at reference points M4d and M4u (TS 26.512 V19.3.0 clauses 4.6.0.1 and 4.6.0.2: the AS "is
# required to support L4S according to RFC 9330 [67], RFC 9331 [68] and RFC 9332 [69]"). The AS does not implement L4S: the ECN of TCP and the congestion
# control are the Linux kernel's. What the AS can do is read what the host says (net.ipv4.tcp_ecn and the congestion control module) and say honestly
# whether the host can serve L4S; implementation choice (the specification is silent): the files of /proc/sys/net/ipv4 are the source, the module
# that counts as scalable congestion control is prague (a list in the option l4s_congestion_controls), the check is not able to refuse a start unless
# the option l4s_host_check says enforce.
# License: 5G-MAG Public License (v1.0)
import logging
import os
import tempfile
import unittest

from rt_5gms_as import l4s
from rt_5gms_as.context import Context

from tests.unit.test_context import CONFIG


class ProcDir:
    '''A stand-in for /proc/sys/net/ipv4'''
    def __init__(self, test, **values):
        self.dir = tempfile.TemporaryDirectory()
        test.addCleanup(self.dir.cleanup)
        for name, value in values.items():
            if value is not None:
                with open(os.path.join(self.dir.name, name), 'w') as fh:
                    fh.write(value + '\n')

    @property
    def path(self):
        return self.dir.name


GOOD = dict(tcp_ecn='1', tcp_congestion_control='prague', tcp_available_congestion_control='reno cubic prague')


class HostCheck(unittest.TestCase):
    def test_case_c9a6bf2f186e_a_host_with_ecn_and_the_prague_congestion_control_can_serve_l4s_at_m4d(self):
        result = l4s.check_host(ProcDir(self, **GOOD).path)
        self.assertTrue(result.ok, result.problems)
        self.assertEqual([], result.problems)
        self.assertEqual({'tcp_ecn': 1, 'tcp_congestion_control': 'prague'}, {k: result.facts[k] for k in ('tcp_ecn', 'tcp_congestion_control')})

    def test_ecn_that_is_only_accepted_when_the_client_asks_for_it_is_enough_for_a_server(self):
        # the AS answers connections that the clients open: value 2 accepts ECN when the client asks for it (the default of Linux)
        result = l4s.check_host(ProcDir(self, **dict(GOOD, tcp_ecn='2')).path)
        self.assertTrue(result.ok, result.problems)

    def test_ecn_switched_off_is_a_problem(self):
        result = l4s.check_host(ProcDir(self, **dict(GOOD, tcp_ecn='0')).path)
        self.assertFalse(result.ok)
        self.assertTrue(any('net.ipv4.tcp_ecn' in p for p in result.problems), result.problems)

    def test_a_default_congestion_control_that_is_not_scalable_is_a_problem_even_when_prague_is_there(self):
        # nginx cannot choose the congestion control of a connection, so the default of the host is the one that serves M4
        result = l4s.check_host(ProcDir(self, **dict(GOOD, tcp_congestion_control='cubic')).path)
        self.assertFalse(result.ok)
        self.assertTrue(any('not the default' in p for p in result.problems), result.problems)

    def test_a_host_without_the_prague_module_is_a_problem(self):
        result = l4s.check_host(ProcDir(self, **dict(GOOD, tcp_congestion_control='cubic', tcp_available_congestion_control='reno cubic')).path)
        self.assertFalse(result.ok)
        self.assertTrue(any('not available' in p for p in result.problems), result.problems)

    def test_the_congestion_controls_that_count_are_a_list(self):
        values = dict(GOOD, tcp_congestion_control='bbr3', tcp_available_congestion_control='reno bbr3')
        self.assertFalse(l4s.check_host(ProcDir(self, **values).path).ok)
        self.assertTrue(l4s.check_host(ProcDir(self, **values).path, ('prague', 'bbr3')).ok)

    def test_a_host_that_does_not_tell_is_a_problem_that_says_so(self):
        result = l4s.check_host(ProcDir(self).path)
        self.assertFalse(result.ok)
        self.assertEqual(3, len(result.problems), result.problems)
        self.assertTrue(all('cannot be read' in p for p in result.problems), result.problems)
        self.assertIsNone(result.facts['tcp_ecn'])

    def test_a_value_that_is_not_a_number_is_a_problem(self):
        result = l4s.check_host(ProcDir(self, **dict(GOOD, tcp_ecn='yes')).path)
        self.assertFalse(result.ok)


class Options(unittest.TestCase):
    def context(self, extra=''):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        config = os.path.join(d.name, 'as.conf')
        with open(config, 'w') as fh:
            fh.write(CONFIG.format(d=d.name) + extra)
        ctx = Context(config)
        ctx.setAppLog(logging.getLogger('test'))
        return ctx

    def test_by_default_the_host_is_checked_and_the_result_logged(self):
        self.assertEqual('log', self.context().l4sHostCheck())
        self.assertEqual(('prague',), self.context().l4sCongestionControls())

    def test_the_mode_is_log_enforce_or_off(self):
        for value in ('log', 'enforce', 'off'):
            self.assertEqual(value, self.context('l4s_host_check = %s\n' % value).l4sHostCheck())

    def test_another_mode_is_an_error(self):
        with self.assertRaises(Context.ConfigError):
            self.context('l4s_host_check = sometimes\n').l4sHostCheck()

    def test_the_congestion_controls_are_a_list_separated_by_commas(self):
        self.assertEqual(('prague', 'bbr3'), self.context('l4s_congestion_controls = prague, bbr3\n').l4sCongestionControls())

    def test_an_empty_list_is_an_error(self):
        with self.assertRaises(Context.ConfigError):
            self.context('l4s_congestion_controls = \n').l4sCongestionControls()


class Startup(unittest.TestCase):
    def context(self, extra=''):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        config = os.path.join(d.name, 'as.conf')
        with open(config, 'w') as fh:
            fh.write(CONFIG.format(d=d.name) + extra)
        ctx = Context(config)
        self.log = logging.getLogger('test_l4s_startup_%s' % id(ctx))
        self.log.propagate = False
        self.records = []
        handler = logging.Handler()
        handler.emit = self.records.append
        self.log.addHandler(handler)
        self.log.setLevel(logging.DEBUG)
        ctx.setAppLog(self.log)
        return ctx

    def levels(self):
        return [r.levelno for r in self.records]

    def test_a_host_that_cannot_serve_l4s_is_a_warning_when_the_as_declares_support(self):
        ctx = self.context('supports_l4s = true\n')
        l4s.startup(ctx, ProcDir(self, **dict(GOOD, tcp_ecn='0')).path)
        self.assertIn(logging.WARNING, self.levels())
        self.assertTrue(any('net.ipv4.tcp_ecn' in r.getMessage() for r in self.records))

    def test_a_host_that_can_serve_l4s_is_logged_without_a_warning(self):
        ctx = self.context('supports_l4s = true\n')
        l4s.startup(ctx, ProcDir(self, **GOOD).path)
        self.assertNotIn(logging.WARNING, self.levels())
        self.assertNotIn(logging.ERROR, self.levels())

    def test_case_83e8e7b4c366_enforce_refuses_the_start_of_an_as_that_declares_support_the_host_cannot_give_at_m4u(self):
        ctx = self.context('supports_l4s = true\nl4s_host_check = enforce\n')
        with self.assertRaises(Context.ConfigError):
            l4s.startup(ctx, ProcDir(self, **dict(GOOD, tcp_ecn='0')).path)

    def test_enforce_does_not_refuse_an_as_that_makes_no_declaration(self):
        ctx = self.context('l4s_host_check = enforce\n')
        l4s.startup(ctx, ProcDir(self, **dict(GOOD, tcp_ecn='0')).path)
        # the facts are still logged, as information
        self.assertNotIn(logging.ERROR, self.levels())
        self.assertTrue(any('net.ipv4.tcp_ecn' in r.getMessage() for r in self.records))

    def test_off_reads_nothing(self):
        ctx = self.context('supports_l4s = true\nl4s_host_check = off\n')
        l4s.startup(ctx, '/nonexistent/proc')
        self.assertEqual([], self.records)

    def test_a_host_that_can_serve_l4s_without_the_declaration_is_told_to_the_operator(self):
        ctx = self.context()
        l4s.startup(ctx, ProcDir(self, **GOOD).path)
        self.assertTrue(any('supports_l4s' in r.getMessage() for r in self.records), [r.getMessage() for r in self.records])


if __name__ == '__main__':
    unittest.main()
