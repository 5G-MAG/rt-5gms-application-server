# Two Content Hosting Configurations that serve the same distribution baseURL (the same host name and the same path) cannot both be served by the web proxy: its
# configuration cannot be written ("Conflicting locations with the same path prefix"), which the creation (and the update) answered with 500. The
# conflict is the one of a configuration with another one, and is answered with 409; the resource is not kept and the configuration that is served stays.
# License: 5G-MAG Public License (v1.0)
import asyncio
import logging
import os
import tempfile
import unittest

from rt_5gms_as.context import Context
from rt_5gms_as.exceptions import NoProblemException, ProblemException
from rt_5gms_as.openapi_5g.models.application_server_content_hosting_configuration import ApplicationServerContentHostingConfiguration as CHC
from rt_5gms_as.proxies.openresty import OpenRestyWebProxy
from rt_5gms_as.server import M3Server

from tests.unit.nginx_rig import CONFIG, HAVE_NGINX, chc_dict
from tests.unit.test_reload_failure import bare_proxy, request


class WritingProxy(OpenRestyWebProxy):
    '''The web proxy of the AS without a process: it writes its configuration for real (that is where a conflict of two locations shows) and the "daemon" is up'''
    writes = 0

    def daemonRunning(self):
        return self.writes > 0

    async def startDaemon(self):
        return True

    async def reloadAndWait(self, timeout: float = 5.0):
        return await self.writeConfiguration()

    async def writeConfiguration(self):
        self.writes += 1
        return await super().writeConfiguration()


def chc_at(prefix, host='as.example.net', **kwargs):
    return chc_dict(1, host=host, prefix=prefix, **kwargs)


@unittest.skipUnless(HAVE_NGINX, 'no openresty binary (its mime.types is needed to write the configuration)')
class ConflictingDistributions(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        for sub in ('log', 'run', 'temp'):
            os.makedirs(os.path.join(self.dir.name, sub))
        config = os.path.join(self.dir.name, 'as.conf')
        with open(config, 'w') as fh:
            fh.write(CONFIG.format(d=self.dir.name, port=8080, extra=''))
        self.ctx = Context(config)
        self.ctx.setAppLog(logging.getLogger('test'))
        self.ctx.setWebProxy(bare_proxy(WritingProxy, self.ctx))
        self.server = M3Server()
        self.server.setContext(self.ctx)

    def outcome(self, call, *args, **kwargs):
        with self.assertRaises((ProblemException, NoProblemException)) as caught:
            asyncio.run(call(*args, **kwargs))
        return caught.exception.status_code

    def create(self, name, chc):
        return self.outcome(self.server.create_content_hosting_configuration, name, CHC.model_validate(chc),
                            request=request('/content-hosting-configurations/' + name, 'application/json'))

    def replace(self, name, chc):
        return self.outcome(self.server.replace_content_hosting_configuration, name, CHC.model_validate(chc),
                            request=request('/content-hosting-configurations/' + name, 'application/json'))

    def served(self):
        '''Whether the configuration of the web proxy can be written from what is stored'''
        return asyncio.run(self.ctx.webProxy().writeConfiguration())

    def test_a_second_configuration_with_the_same_host_and_path_is_409_and_is_not_kept(self):
        self.assertEqual(self.create('c1', chc_at('/m4d/ps1/')), 201)
        self.assertEqual(self.create('c2', chc_at('/m4d/ps1/')), 409)
        self.assertFalse(self.ctx.haveContentHostingConfiguration('c2'))
        # a refused creation leaves no trace: the identifier is not "destroyed" and can be used again
        self.assertFalse(self.ctx.wasContentHostingConfigurationDestroyed('c2'))
        self.assertTrue(self.ctx.haveContentHostingConfiguration('c1'))
        self.assertTrue(self.served())

    def test_the_path_is_compared_as_the_web_proxy_matches_it(self):
        # the location is written with a leading and a trailing forward slash
        self.assertEqual(self.create('c1', chc_at('/m4d/ps1/')), 201)
        self.assertEqual(self.create('c2', chc_at('/m4d/ps1')), 409)

    def test_the_domain_name_alias_has_its_own_locations(self):
        self.assertEqual(self.create('c1', chc_at('/m4d/ps1/', dist={'domainNameAlias': 'alias.example.net'})), 201)
        self.assertEqual(self.create('c2', chc_at('/m4d/ps1/', host='other.example.net', dist={'domainNameAlias': 'alias.example.net'})), 409)
        self.assertFalse(self.ctx.haveContentHostingConfiguration('c2'))

    def test_the_same_path_on_another_host_or_another_path_on_the_same_host_does_not_conflict(self):
        self.assertEqual(self.create('c1', chc_at('/m4d/ps1/')), 201)
        self.assertEqual(self.create('c2', chc_at('/m4d/ps1/', host='other.example.net')), 201)
        self.assertEqual(self.create('c3', chc_at('/m4d/ps3/')), 201)
        self.assertTrue(self.served())

    def test_a_replacement_that_takes_the_location_of_another_configuration_is_409_and_keeps_the_state(self):
        self.assertEqual(self.create('c1', chc_at('/m4d/ps1/')), 201)
        self.assertEqual(self.create('c2', chc_at('/m4d/ps2/')), 201)
        before = self.ctx.findContentHostingConfigurationByProvisioningSession('c2')
        self.assertEqual(self.replace('c2', chc_at('/m4d/ps1/')), 409)
        self.assertEqual(self.ctx.findContentHostingConfigurationByProvisioningSession('c2'), before)
        self.assertTrue(self.served())

    def test_a_replacement_that_keeps_its_own_location_is_not_a_conflict(self):
        self.assertEqual(self.create('c1', chc_at('/m4d/ps1/')), 201)
        self.assertEqual(self.replace('c1', chc_at('/m4d/ps1/', ingest={'baseURL': 'http://127.0.0.1:2/other/'})), 200)

    def test_the_location_of_a_deactivated_configuration_is_not_free_for_another_one(self):
        # implementation choice (the specification is silent): the activation of the first one would otherwise fail at the web proxy
        self.assertEqual(self.create('c1', chc_at('/m4d/ps1/')), 201)
        self.ctx.setContentHostingConfigurationActive('c1', False)
        self.assertEqual(self.create('c2', chc_at('/m4d/ps1/')), 409)


class ContextCheck(unittest.TestCase):
    def test_the_conflict_is_an_error_of_its_own_with_the_place_of_the_value(self):
        with tempfile.TemporaryDirectory() as d:
            config = os.path.join(d, 'as.conf')
            with open(config, 'w') as fh:
                fh.write(CONFIG.format(d=d, port=8080, extra=''))
            ctx = Context(config)
            ctx.setAppLog(logging.getLogger('test'))
            ctx.addContentHostingConfiguration('c1', CHC.model_validate(chc_at('/m4d/ps1/')))
            with self.assertRaises(Context.ConflictError) as caught:
                ctx.addContentHostingConfiguration('c2', CHC.model_validate(chc_at('/m4d/ps1/')))
            self.assertIn('c1', str(caught.exception))
            self.assertFalse(ctx.haveContentHostingConfiguration('c2'))


if __name__ == '__main__':
    unittest.main()
