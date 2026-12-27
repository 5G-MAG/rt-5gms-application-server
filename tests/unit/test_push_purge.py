# Tests of the purge of the objects that DASH-IF push ingest put in the store of a Content Hosting Configuration (TS 26.510 V19.2.0 clause 5.2.8.6, TS 26.512
# V19.3.0 clause 4.5.4.9). The web proxy is not started here: the objects are the files below the directory of the distribution configuration, which is
# where the ingest endpoint puts them and where the M4d location serves them from; the tests that need a private nginx are in test_push_ingest.py.
# License: 5G-MAG Public License (v1.0)
import asyncio
import logging
import os
import tempfile
import unittest

import regex

from rt_5gms_as.context import Context
from rt_5gms_as.openapi_5g.models.application_server_content_hosting_configuration import ApplicationServerContentHostingConfiguration as CHC
from rt_5gms_as.proxies.openresty import OpenRestyWebProxy
from rt_5gms_as.proxy_factory import WebProxyRegexTimeout
from rt_5gms_as.utils import encode_resource_id

from tests.unit.nginx_rig import CONFIG, chc_dict
from tests.unit.test_reload_failure import bare_proxy

IF1 = 'http://dashif.org/ingest/v1.2/interface-1'
OBJECTS = ('asset/seg1.m4s', 'asset/seg2.m4s', 'live.mpd')


def push_chc(prefix='/m4d/ps1/', distribution_id='d1', ingest_path='/live1/'):
    '''A Content Hosting Configuration with push-based ingest: one distribution configuration at the M4d path prefix'''
    return chc_dict(1, prefix=prefix, dist={'distributionId': distribution_id},
                    ingest={'mode': 'PUSH', 'protocol': IF1, 'baseURL': 'http://ingest.example.net' + ingest_path})


class PurgeOfPushedObjects(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.ctx = self.context()
        self.ctx.addContentHostingConfiguration('c1', CHC.model_validate(push_chc()))
        self.push('c1', 'd1', OBJECTS)
        self.proxy = bare_proxy(OpenRestyWebProxy, self.ctx)

    def context(self, extra=''):
        config = os.path.join(self.dir.name, 'as.conf')
        with open(config, 'w') as fh:
            fh.write(CONFIG.format(d=self.dir.name, port=18080, extra=extra))
        ctx = Context(config)
        ctx.setAppLog(logging.getLogger('test'))
        return ctx

    def store(self, configuration, distribution):
        return os.path.join(self.ctx.ingestDir(), encode_resource_id(configuration), 'dist-' + encode_resource_id(distribution))

    def push(self, configuration, distribution, names):
        '''What the ingest endpoint does with an object: the file below the directory of the distribution configuration'''
        for name in names:
            path = os.path.join(self.store(configuration, distribution), name)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, 'w') as fh:
                fh.write(name)

    def left(self, configuration='c1', distribution='d1'):
        store = self.store(configuration, distribution)
        return sorted(os.path.relpath(os.path.join(d, f), store) for d, _, files in os.walk(store) for f in files)

    def purge(self, pattern, configuration='c1'):
        return asyncio.run(self.proxy.purgeUsingRegex(configuration, pattern))

    def test_the_pushed_objects_whose_url_matches_are_purged_c8314e340d6f(self):
        # a request at M4d for a purged object is then answered with 404, because the file that the location serves is gone
        self.assertEqual(self.purge(r'\.m4s$'), 2)
        self.assertEqual(self.left(), ['live.mpd'])

    def test_the_expression_is_searched_for_in_the_path_of_the_m4d_request_url_c8314e340d6f(self):
        self.assertEqual(self.purge('^/m4d/ps1/asset/seg1'), 1)
        self.assertEqual(self.purge('^/asset/seg2'), 0)
        self.assertEqual(self.purge('nothing'), 0)
        self.assertEqual(self.left(), ['asset/seg2.m4s', 'live.mpd'])

    def test_an_expression_that_matches_every_url_purges_every_pushed_object_c8314e340d6f(self):
        self.assertEqual(self.purge('.*'), 3)
        self.assertEqual(self.left(), [])

    def test_an_object_that_is_pushed_again_after_the_purge_is_there_again_c8314e340d6f(self):
        self.assertEqual(self.purge(r'\.mpd$'), 1)
        self.assertEqual(self.left(), ['asset/seg1.m4s', 'asset/seg2.m4s'])
        self.push('c1', 'd1', ['live.mpd'])
        self.assertEqual(self.left(), ['asset/seg1.m4s', 'asset/seg2.m4s', 'live.mpd'])

    def test_the_objects_of_another_content_hosting_configuration_are_left_alone_c8314e340d6f(self):
        self.ctx.addContentHostingConfiguration('c2', CHC.model_validate(push_chc(prefix='/m4d/ps2/', ingest_path='/live2/')))
        self.push('c2', 'd1', OBJECTS)
        self.assertEqual(self.purge('.*'), 3)
        self.assertEqual(self.left('c2'), sorted(OBJECTS))

    def test_each_distribution_configuration_is_matched_at_its_own_m4d_path_c8314e340d6f(self):
        chc = push_chc(prefix='/m4d/ps3/')
        chc['distributionConfigurations'].append(dict(chc['distributionConfigurations'][0], distributionId='d2', baseURL='http://as.example.net/m4d/other/'))
        self.ctx.addContentHostingConfiguration('c3', CHC.model_validate(chc))
        self.push('c3', 'd1', OBJECTS)
        self.push('c3', 'd2', OBJECTS)
        self.assertEqual(self.purge('^/m4d/other/', 'c3'), 3)
        self.assertEqual(self.left('c3', 'd1'), sorted(OBJECTS))
        self.assertEqual(self.left('c3', 'd2'), [])

    def test_an_expression_that_does_not_compile_raises_the_error_that_is_400_and_purges_nothing_c8314e340d6f(self):
        with self.assertRaises(regex.error):
            self.purge('(')
        self.assertEqual(len(self.left()), 3)

    def test_an_expression_that_takes_too_long_is_refused_and_purges_nothing_c8314e340d6f(self):
        self.ctx = self.context('purge_regex_timeout = 0.3')
        self.ctx.addContentHostingConfiguration('c1', CHC.model_validate(push_chc()))
        self.push('c1', 'd1', ['a' * 60 + 'b'])
        self.proxy = bare_proxy(OpenRestyWebProxy, self.ctx)
        with self.assertRaises(WebProxyRegexTimeout):
            self.purge(r'^(/m4d/ps1/)?(a|aa)+$')
        self.assertEqual(len(self.left()), 4)

    def test_a_configuration_that_ingests_by_pull_has_no_pushed_objects_to_purge_c8314e340d6f(self):
        self.ctx.addContentHostingConfiguration('c4', CHC.model_validate(chc_dict(1, prefix='/m4d/ps4/')))
        self.push('c4', 'd1', OBJECTS)
        self.assertEqual(self.purge('.*', 'c4'), 0)
        self.assertEqual(self.left('c4'), sorted(OBJECTS))


if __name__ == '__main__':
    unittest.main()
