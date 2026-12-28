# The whole 5GMS Application Server as a child process (the entry point rt_5gms_as.app, with its M3 server and its own OpenResty), for the
# tests that drive M3 with HTTP requests and M4d with HTTP requests of a client. Ports are chosen by the system on 127.0.0.1, the files are
# in a temporary folder, nothing of a running AS or nginx is touched. It needs an OpenResty binary (see nginx_rig.py).
# License: 5G-MAG Public License (v1.0)
import http.client
import itertools
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest

import httpx

import rt_5gms_as
from tests.unit.nginx_rig import HAVE_NGINX, OPENRESTY, Origin, chc_dict, free_port

M3 = '/3gpp-mas-configuration/v1'
CONFIG = '''[DEFAULT]
log_dir = {d}/log
run_dir = {d}/run
[5gms_as]
cache_dir = {d}/as/cache
docroot = {d}/as/docroots
certificates_cache = {d}/as/certificates
m3_listen = 127.0.0.1
m3_port = {m3}
http_port = {http}
{extra}
[5gms_as.nginx]
config_file = {d}/nginx.conf
root_temp = {d}/temp
resolvers = 127.0.0.1
'''


class ApplicationServer(object):
    '''python -m rt_5gms_as.app -c <configuration>: M3 on self.m3_port, M4d on self.http_port, M3 requests with self.m3 (an httpx client)'''
    def __init__(self, extra_config='', extra_sections=''):
        self.dir = tempfile.mkdtemp(prefix='as-test-')
        self.http_port = free_port()
        self.m3_port = free_port()
        config = os.path.join(self.dir, 'as.conf')
        with open(config, 'w') as fh:
            fh.write(CONFIG.format(d=self.dir, m3=self.m3_port, http=self.http_port, extra=extra_config) + extra_sections)
        for sub in ('log', 'run', 'temp'):
            os.makedirs(os.path.join(self.dir, sub))
        env = dict(os.environ)
        env['PATH'] = os.path.dirname(OPENRESTY) + os.pathsep + env.get('PATH', '')
        src = os.path.dirname(os.path.dirname(os.path.abspath(rt_5gms_as.__file__)))
        env['PYTHONPATH'] = src + os.pathsep + env.get('PYTHONPATH', '')
        self.log = open(os.path.join(self.dir, 'as.log'), 'wb')
        self.process = subprocess.Popen([sys.executable, '-m', 'rt_5gms_as.app', '-c', config], stdout=self.log, stderr=subprocess.STDOUT, env=env)
        # the M3 server closes a connection that was idle for its keep-alive time (5 s by default); a client that uses such a connection at the same instant gets
        # 'Server disconnected without sending a response', so the client lets an idle connection go much sooner
        self.m3 = httpx.Client(base_url='http://127.0.0.1:%d%s' % (self.m3_port, M3), timeout=20, limits=httpx.Limits(keepalive_expiry=1.0))
        deadline = time.time() + 30
        while time.time() < deadline:
            if self.process.poll() is not None:
                raise RuntimeError('the AS exited:\n' + self.output())
            try:
                socket.create_connection(('127.0.0.1', self.http_port), timeout=0.2).close()
                socket.create_connection(('127.0.0.1', self.m3_port), timeout=0.2).close()
                return
            except OSError:
                time.sleep(0.05)
        raise RuntimeError('the AS did not listen:\n' + self.output())

    def output(self):
        self.log.flush()
        with open(os.path.join(self.dir, 'as.log'), 'rb') as fh:
            return fh.read().decode(errors='replace')

    def m4d(self, host, path, method='GET', headers=None, source=None):
        '''(status, header fields in lower case, body) of a request at M4d, from the source address if given (any address of 127.0.0.0/8)'''
        conn = http.client.HTTPConnection('127.0.0.1', self.http_port, timeout=10, source_address=(source, 0) if source else None)
        conn.request(method, path, headers=dict({'Host': host}, **(headers or {})))
        response = conn.getresponse()
        body = response.read()
        conn.close()
        return response.status, {k.lower(): v for k, v in response.getheaders()}, body

    def stop(self):
        self.m3.close()
        self.process.terminate()
        try:
            self.process.wait(10)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait()
        self.log.close()
        shutil.rmtree(self.dir, ignore_errors=True)


_NUMBER = itertools.count(1)


class Provisioned(object):
    '''A Content Hosting Configuration that was provisioned at M3: resource identifier, the host name and path prefix of its M4d service location'''
    def __init__(self, rid, host, prefix, body, response):
        self.id, self.host, self.prefix, self.body, self.response = rid, host, prefix, body, response

    def url(self, path):
        return 'http://%s%s%s' % (self.host, self.prefix, path)


def problem_of(case, response, status):
    '''The answer is a ProblemDetails document (TS 29.571 clause 5.2.4.1, as clause 7.1.7 of TS 26.510 asks) of the status'''
    case.assertEqual(response.status_code, status, response.text)
    case.assertTrue(response.headers['content-type'].startswith('application/problem+json'), response.headers['content-type'])
    document = response.json()
    case.assertEqual(document['status'], status)
    case.assertTrue(document['title'])
    return document


@unittest.skipUnless(HAVE_NGINX, 'no openresty binary')
class RealAS(unittest.TestCase):
    '''One AS (child process) and one mock origin for the class; each test provisions its own Content Hosting Configuration at a path of its own'''
    extra_config = ''
    extra_sections = ''

    @classmethod
    def setUpClass(cls):
        cls.origin = Origin()
        cls.origin.routes = {'/media/seg.m4s': cls.origin.answer(200, {'Content-Type': 'video/mp4'}, b'segment'),
                             '/media/other.bin': cls.origin.answer(200, {'Content-Type': 'application/octet-stream'}, b'other')}
        try:
            cls.server = ApplicationServer(cls.extra_config, cls.extra_sections)
        except Exception:
            cls.origin.stop()
            raise

    @classmethod
    def tearDownClass(cls):
        cls.server.stop()
        cls.origin.stop()

    def setUp(self):
        self.origin.log.clear()

    def provision(self, expect=201, host='as.example.net', rid=None, below='', external_service_id=None, **kwargs):
        '''POST of a Content Hosting Configuration (chc_dict of the rig with the keyword arguments) at a prefix of its own (with the path segments below, if given); the answer has to be the status expect'''
        number = next(_NUMBER)
        rid = rid or 'chc%d' % number
        prefix = '/m4d/p%d/%s' % (number, below)
        body = chc_dict(self.origin.port, host=host, prefix=prefix, **kwargs)
        if external_service_id is not None:
            body['externalServiceId'] = external_service_id
        response = self.server.m3.post('/content-hosting-configurations/' + rid, json=body)
        self.assertEqual(response.status_code, expect, response.text)
        provisioned = Provisioned(rid, host, prefix, body, response)
        if expect == 201:
            self.addCleanup(lambda: self.server.m3.delete('/content-hosting-configurations/' + rid))
        return provisioned

    def m4d(self, provisioned, path, **kwargs):
        return self.server.m4d(provisioned.host, provisioned.prefix + path, **kwargs)
