#!/usr/bin/python3
#
# 5G-MAG Reference Tools: 5GMS Application Server
# ===============================================
#
# File: l4s.py
# License: 5G-MAG Public License (v1.0)
#
# For full license terms please see the LICENSE file distributed with this
# program. If this file is missing then the license can be retrieved from
# https://drive.google.com/file/d/1cinCiA778IErENZ3JN52VFW-1ffHpx7Z/view
#
'''
Startup check of the host for L4S at reference points M4d and M4u

TS 26.512 V19.3.0 clauses 4.6.0.1 and 4.6.0.2 require the AS to support L4S according to RFC 9330, RFC 9331 and RFC 9332 once a Dynamic Policy Instance
that enables ECN marking for L4S is active. The AS does not implement L4S: the ECN of the TCP connections and their congestion control belong to the
operating system, and the web proxy has no directive that sets the ECN field, the congestion control module or the TOS of a connection (the options
of its listen directive and of the socket options of OpenResty do not include them; to be confirmed for the version of the proxy that is in use).
What the AS can do is to read what the host says and to tell the operator honestly whether the host can serve L4S.

Implementation choice (the specification is silent): the facts are the files of /proc/sys/net/ipv4 named after the sysctl keys net.ipv4.tcp_ecn,
net.ipv4.tcp_congestion_control and net.ipv4.tcp_available_congestion_control; a host can serve L4S when ECN is not switched off (the AS answers the
connections that its clients open, for which the value 1 and the value 2 both accept ECN) and the default congestion control of the host, which is the
one that every connection of the web proxy gets, is a module of the list in the option l4s_congestion_controls (default: prague, the TCP Prague
module that follows the Prague L4S requirements of RFC 9331). A refusal to start needs the option l4s_host_check = enforce.
'''
import os

PROC_DIR = '/proc/sys/net/ipv4'


class HostCheckResult:
    '''What the host says and the problems found: facts maps the sysctl names (without net.ipv4.) to their value, None when it cannot be read'''

    def __init__(self, facts, problems):
        self.facts = facts
        self.problems = problems

    @property
    def ok(self):
        return not self.problems


def _read(proc_dir, name):
    try:
        with open(os.path.join(proc_dir, name)) as fh:
            return fh.read().strip()
    except OSError:
        return None


def check_host(proc_dir=PROC_DIR, congestion_controls=('prague',)):
    '''Reads the host in proc_dir and returns a HostCheckResult'''
    problems = []
    facts = {'tcp_ecn': None, 'tcp_congestion_control': None, 'tcp_available_congestion_control': None}

    raw_ecn = _read(proc_dir, 'tcp_ecn')
    if raw_ecn is None:
        problems.append('net.ipv4.tcp_ecn cannot be read')
    else:
        try:
            facts['tcp_ecn'] = int(raw_ecn)
        except ValueError:
            problems.append('net.ipv4.tcp_ecn has the value %r, which is not a number' % raw_ecn)
        else:
            if facts['tcp_ecn'] == 0:
                problems.append('net.ipv4.tcp_ecn is 0: ECN is off, so the connections of M4 do not get ECN marking')

    default = _read(proc_dir, 'tcp_congestion_control')
    facts['tcp_congestion_control'] = default
    if default is None:
        problems.append('net.ipv4.tcp_congestion_control cannot be read')

    raw_available = _read(proc_dir, 'tcp_available_congestion_control')
    if raw_available is None:
        problems.append('net.ipv4.tcp_available_congestion_control cannot be read')
    else:
        facts['tcp_available_congestion_control'] = raw_available.split()

    if default is not None and raw_available is not None and default not in congestion_controls:
        available = [m for m in congestion_controls if m in facts['tcp_available_congestion_control']]
        wanted = '/'.join(congestion_controls)
        if available:
            problems.append('the congestion control module %s is available but is not the default (net.ipv4.tcp_congestion_control is %s); '
                            'the web proxy cannot choose one for a connection, so the default of the host has to be %s' % (available[0], default, available[0]))
        else:
            problems.append('the scalable congestion control module (%s) is not available to the host (net.ipv4.tcp_available_congestion_control is %s); '
                            'the default is %s' % (wanted, raw_available, default))
    return HostCheckResult(facts, problems)


def startup(context, proc_dir=PROC_DIR):
    '''The check at the start of the AS: logs what the host says (TS 26.512 clause 4.6.0.1 asks the AS to support L4S), warns when the AS declares
    support (supports_l4s) that the host cannot give and, with l4s_host_check = enforce, raises Context.ConfigError for that.'''
    mode = context.l4sHostCheck()
    if mode == 'off':
        return None
    log = context.appLog()
    declared = context.supportsL4s()
    result = check_host(proc_dir, context.l4sCongestionControls())
    log.info('L4S host check: net.ipv4.tcp_ecn=%s, net.ipv4.tcp_congestion_control=%s, available=%s',
             result.facts['tcp_ecn'], result.facts['tcp_congestion_control'], ' '.join(result.facts['tcp_available_congestion_control'] or []) or None)
    if declared:
        if result.ok:
            log.info('L4S host check: the host can serve L4S, as the option supports_l4s says')
        else:
            for problem in result.problems:
                log.warning('L4S host check: supports_l4s declares L4S support, but %s', problem)
            if mode == 'enforce':
                from .context import Context
                raise Context.ConfigError('supports_l4s is true but the host cannot serve L4S (l4s_host_check = enforce): ' + '; '.join(result.problems))
    else:
        if result.ok:
            log.info('L4S host check: the host can serve L4S; set supports_l4s = true (and maf.mediaAsSupportsL4s in the 5GMSd AF) to declare it')
        else:
            for problem in result.problems:
                log.info('L4S host check: %s', problem)
    return result
