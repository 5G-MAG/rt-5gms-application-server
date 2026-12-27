# Tests of a purge when an entry or an object that it found is gone before it can remove it: the web proxy removes expired cache entries itself, a source of
# a push ingest can DELETE an object, and two purge requests can overlap. The purge is not a failure then (TS 26.512.0 clause 4.5.4.9).
# License: 5G-MAG Public License (v1.0)
import asyncio
import logging
import os
import tempfile
import unittest
from unittest import mock

from rt_5gms_as.context import Context
from rt_5gms_as.openapi_5g.models.application_server_content_hosting_configuration import ApplicationServerContentHostingConfiguration as CHC
from rt_5gms_as.openapi_5g.models.application_server_content_publishing_configuration import ApplicationServerContentPublishingConfiguration as CPC
from rt_5gms_as.proxies.openresty import OpenRestyWebProxy
from rt_5gms_as.utils import encode_resource_id

from tests.unit.nginx_rig import CONFIG, chc_dict
from tests.unit.test_content_publishing import cpc_dict
from tests.unit.test_push_purge import push_chc
from tests.unit.test_reload_failure import bare_proxy

real_remove = os.remove


def root(path):
    '''The directory below which the files of one purge are (the cache entries are in folders of one letter)'''
    parent = os.path.dirname(path)
    return os.path.dirname(parent) if len(os.path.basename(parent)) == 1 else parent


def removing_the_others_first(names):
    '''A remove that finds the other files already gone: the first call takes away the files of names (as another process does) and then removes its own'''
    state = {'done': False}

    def remove(path, *args, **kwargs):
        if not state['done'] and os.path.basename(path) in names:
            state['done'] = True
            for other in names:
                if other != os.path.basename(path):
                    for directory, _, files in os.walk(root(path)):
                        if other in files:
                            real_remove(os.path.join(directory, other))
        return real_remove(path, *args, **kwargs)
    return remove


class Fixture(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        config = os.path.join(self.dir.name, 'as.conf')
        with open(config, 'w') as fh:
            fh.write(CONFIG.format(d=self.dir.name, port=18080, extra=''))
        self.ctx = Context(config)
        self.ctx.setAppLog(logging.getLogger('test'))
        self.proxy = bare_proxy(OpenRestyWebProxy, self.ctx)

    def write(self, path, text='x'):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, 'w') as fh:
            fh.write(text)


class CacheEntries(Fixture):
    def entry(self, name, session, path):
        '''A file of the cache of the web proxy: its header ends with the key'''
        self.write(os.path.join(self.ctx.getConfigVar('5gms_as', 'cache_dir'), name[0], name), 'HEADER\nKEY: 12345678|%s:u=%s\nBODY' % (encode_resource_id(session), path))

    def test_a_cache_entry_that_is_gone_before_it_is_removed_does_not_fail_the_purge(self):
        for name, path in (('a1', '/seg1.m4s'), ('b2', '/seg2.m4s'), ('c3', '/seg3.m4s')):
            self.entry(name, 'c1', path)
        with mock.patch('aiofiles.os.remove', side_effect=removing_the_others_first({'a1', 'b2', 'c3'})):
            purged = asyncio.run(self.proxy.purgeUsingRegex('c1', r'\.m4s$'))
        # every entry that matched is purged, whoever removed it
        self.assertEqual(purged, 3)
        self.assertEqual([f for _, _, files in os.walk(self.ctx.getConfigVar('5gms_as', 'cache_dir')) for f in files], [])


class PushedObjects(Fixture):
    def test_a_pushed_object_that_is_gone_before_it_is_removed_does_not_fail_the_purge(self):
        self.ctx.addContentHostingConfiguration('c1', CHC.model_validate(push_chc()))
        store = os.path.join(self.ctx.ingestDir(), 'c1', 'dist-d1')
        for name in ('seg1.m4s', 'seg2.m4s', 'seg3.m4s'):
            self.write(os.path.join(store, name))
        with mock.patch('rt_5gms_as.proxies.openresty.os.remove', side_effect=removing_the_others_first({'seg1.m4s', 'seg2.m4s', 'seg3.m4s'})):
            purged = asyncio.run(self.proxy.purgeUsingRegex('c1', r'\.m4s$'))
        self.assertEqual(purged, 3)
        self.assertEqual(os.listdir(store), [])


class PublishedObjects(Fixture):
    def test_a_media_resource_that_is_gone_before_it_is_removed_does_not_fail_the_purge(self):
        self.ctx.addContentPublishingConfiguration('p1', CPC.model_validate(cpc_dict()))
        objects = os.path.join(self.ctx.publishingDir(), 'p1', 'objects')
        for name in ('seg1.m4s', 'seg2.m4s', 'seg3.m4s'):
            self.write(os.path.join(objects, name))
        with mock.patch('rt_5gms_as.proxies.openresty.os.remove', side_effect=removing_the_others_first({'seg1.m4s', 'seg2.m4s', 'seg3.m4s'})):
            purged = asyncio.run(self.proxy.purgeContentPublishing('p1', r'\.m4s$'))
        self.assertEqual(purged, 3)
        self.assertEqual(os.listdir(objects), [])


if __name__ == '__main__':
    unittest.main()
