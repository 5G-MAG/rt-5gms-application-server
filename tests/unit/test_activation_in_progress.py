# Tests of the (de)activation of a Content Publishing Configuration and of a Content Hosting Configuration that the web proxy has not finished applying:
# the answer is 202 with an empty body and the state that is polled is the one in use until the change is through (TS 26.512 V19.3.0 clauses 4.5.5.7,
# 4.5.5.8, 4.5.4.7 and 4.5.4.8). The web proxy is a fake that answers the outcome of the reload; the observation of the worker processes of nginx is
# tested in the class ReloadInProgressOutcome.
# License: 5G-MAG Public License (v1.0)
import asyncio
import logging
import os
import tempfile
import types
import unittest

from rt_5gms_as.app import M3_PATH_PREFIX
from rt_5gms_as.context import Context
from rt_5gms_as.exceptions import NoProblemException, ProblemException
from rt_5gms_as.proxies.openresty import OpenRestyWebProxy
from rt_5gms_as.proxy_factory import ReloadInProgress
from rt_5gms_as.server import M3Server

from tests.unit.test_content_publishing import PublishingProxy, cpc
from tests.unit.test_context import CONFIG, chc
from tests.unit.test_reload_failure import ReloadAndWait

KINDS = {
    'publishing': dict(path='/content-publishing-configurations/p1/active', create='addContentPublishingConfiguration', make=cpc,
                       modify='modify_content_publishing_configuration_state', interrogate='interrogate_content_publishing_configuration_state',
                       destroy='destroy_content_publishing_configuration', active='isContentPublishingConfigurationActive'),
    'hosting': dict(path='/content-hosting-configurations/p1/active', create='addContentHostingConfiguration', make=chc,
                    modify='modify_content_hosting_configuration_state', interrogate='interrogate_content_hosting_configuration_state',
                    destroy='destroy_content_hosting_configuration', active='isContentHostingConfigurationActive'),
}


def request(path, payload=None):
    async def body():
        return b''

    async def json():
        return payload
    return types.SimpleNamespace(url=types.SimpleNamespace(path=M3_PATH_PREFIX + path), headers={'content-type': 'application/json'}, body=body, json=json)


class Progress(object):
    '''The outcome of a reload that is still going on: what a web proxy answers when its new workers run and the old ones still serve their connections'''
    def __init__(self):
        self.finished = asyncio.Event()
        self.waited = []

    async def settle(self, timeout):
        self.waited.append(timeout)
        try:
            await asyncio.wait_for(self.finished.wait(), timeout)
        except asyncio.TimeoutError:
            return False
        return True

    def outcome(self):
        return ReloadInProgress(self.settle)


class Fixture(unittest.TestCase):
    EXTRA_CONFIG = ''

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        config = os.path.join(self.dir.name, 'as.conf')
        with open(config, 'w') as fh:
            fh.write(CONFIG.format(d=self.dir.name) + self.EXTRA_CONFIG)
        self.ctx = Context(config)
        self.ctx.setAppLog(logging.getLogger('test'))
        self.server = M3Server()
        self.server.setContext(self.ctx)

    def add(self, kind):
        k = KINDS[kind]
        getattr(self.ctx, k['create'])('p1', k['make']())
        return k

    def modify(self, k, desired):
        '''The status code and the answer of the (de)activation'''
        try:
            asyncio.run(getattr(self.server, k['modify'])('p1', desired, request=request(k['path'], desired)))
        except (ProblemException, NoProblemException) as answer:
            return answer.status_code, answer
        raise AssertionError('the handler answers by exception')

    def scenario(self, k, steps):
        '''Run the coroutine function _steps_(modify, state) in one event loop, so that what the handlers start goes on between the calls'''
        async def modify(desired):
            try:
                await getattr(self.server, k['modify'])('p1', desired, request=request(k['path'], desired))
            except (ProblemException, NoProblemException) as answer:
                return answer.status_code, answer
            raise AssertionError('the handler answers by exception')

        async def state():
            return await getattr(self.server, k['interrogate'])('p1', request=request(k['path']))
        return asyncio.run(steps(modify, state))


class ActivationInProgress(Fixture):
    def test_an_activation_that_the_web_proxy_is_still_applying_is_202_with_an_empty_body_71e534dd0f4b_e608f2d64f09(self):
        # clauses 4.5.5.7 and 4.5.4.7: "the HTTP 202 (Accepted) response shall be returned by the 5GMSu AS with an empty response body"
        for kind in KINDS:
            with self.subTest(kind=kind):
                k = self.add(kind)
                progress = Progress()
                self.ctx.setWebProxy(PublishingProxy([progress.outcome()]))

                async def steps(modify, state):
                    return await modify(False)
                status, answer = self.scenario(k, steps)
                self.assertEqual(status, 202)
                self.assertEqual(answer.body, '')
                # the web proxy has the configuration with the new state, it is not rolled back and reloaded again
                self.assertFalse(getattr(self.ctx, k['active'])('p1'))
                self.assertEqual(self.ctx.webProxy().reloads, 1)

    def test_the_state_that_is_polled_is_the_one_in_use_until_the_change_is_through_71e534dd0f4b_e608f2d64f09_881f8423148c_4419ba466e44(self):
        # clauses 4.5.5.7 and 4.5.4.7: "The state ... may then be polled using the procedure specified in clause 4.5.4.8"
        for kind in KINDS:
            with self.subTest(kind=kind):
                k = self.add(kind)
                progress = Progress()
                self.ctx.setWebProxy(PublishingProxy([progress.outcome()]))

                async def steps(modify, state):
                    first = await state()
                    await modify(False)
                    during = await state()
                    progress.finished.set()
                    await asyncio.sleep(0)
                    await asyncio.sleep(0)
                    return first, during, await state()
                first, during, after = self.scenario(k, steps)
                self.assertIs(first, True)
                self.assertIs(during, True)
                self.assertIs(after, False)

    def test_the_same_request_while_the_change_is_going_on_is_202_again_71e534dd0f4b(self):
        # not yet in the desired state in use: 204 is for a state that already is the desired one
        k = self.add('publishing')
        progress = Progress()
        self.ctx.setWebProxy(PublishingProxy([progress.outcome()]))

        async def steps(modify, state):
            return [(await modify(False))[0], (await modify(False))[0], await state()]
        self.assertEqual(self.scenario(k, steps), [202, 202, True])
        self.assertEqual(self.ctx.webProxy().reloads, 1)

    def test_a_request_for_the_state_in_use_is_204_when_nothing_is_going_on_71e534dd0f4b(self):
        k = self.add('publishing')
        self.ctx.setWebProxy(PublishingProxy([True]))

        async def steps(modify, state):
            return (await modify(True))[0]
        self.assertEqual(self.scenario(k, steps), 204)
        self.assertEqual(self.ctx.webProxy().reloads, 0)

    def test_the_default_time_is_a_minute_71e534dd0f4b(self):
        k = self.add('publishing')
        progress = Progress()
        self.ctx.setWebProxy(PublishingProxy([progress.outcome()]))

        async def steps(modify, state):
            await modify(False)
            await asyncio.sleep(0)
            await asyncio.sleep(0)
        self.scenario(k, steps)
        self.assertEqual(progress.waited, [60.0])

    def test_a_destroyed_configuration_has_no_change_going_on_71e534dd0f4b(self):
        for kind in KINDS:
            with self.subTest(kind=kind):
                k = self.add(kind)
                progress = Progress()
                self.ctx.setWebProxy(PublishingProxy([progress.outcome(), True]))

                async def steps(modify, state):
                    await modify(False)
                    try:
                        await getattr(self.server, k['destroy'])('p1', request=request(k['path']))
                    except NoProblemException as done:
                        status = done.status_code
                    try:
                        await state()
                    except ProblemException as gone:
                        return status, gone.status_code
                self.assertEqual(self.scenario(k, steps), (204, 410))

    def test_a_reload_that_failed_is_not_a_change_going_on_71e534dd0f4b(self):
        # the state is kept as it was: 500 and the reload that puts the previous state back
        for result in (None, False):
            with self.subTest(result=result):
                k = self.add('publishing')
                self.ctx.setWebProxy(PublishingProxy([result]))

                async def steps(modify, state):
                    return (await modify(False))[0], await state()
                self.assertEqual(self.scenario(k, steps), (500, True))
                self.ctx.deleteContentPublishingConfiguration('p1')


class SettleTimeout(Fixture):
    EXTRA_CONFIG = 'activation_settle_timeout = 0.05\n'

    def test_the_polling_ends_at_the_time_the_configuration_names_71e534dd0f4b(self):
        # old connections can keep an old worker process for ever: after activation_settle_timeout the new state is the one reported
        k = self.add('publishing')
        progress = Progress()
        self.ctx.setWebProxy(PublishingProxy([progress.outcome()]))

        async def steps(modify, state):
            await modify(False)
            during = await state()
            await asyncio.sleep(0.2)
            return during, await state()
        self.assertEqual(self.scenario(k, steps), (True, False))
        self.assertEqual(progress.waited, [0.05])


class ReloadInProgressOutcome(unittest.TestCase):
    '''What reloadAndWait of nginx answers when the new workers run and the old ones are still there'''
    run_proxy = ReloadAndWait.run_proxy
    Proxy = ReloadAndWait.Proxy

    def test_new_workers_beside_old_ones_are_a_reload_in_progress_71e534dd0f4b(self):
        outcome = self.run_proxy(self.Proxy.make([{1, 2}, {1, 2, 3, 4}]))
        self.assertIsInstance(outcome, ReloadInProgress)
        self.assertFalse(outcome)

    def test_no_new_worker_is_no_reload_in_progress_71e534dd0f4b(self):
        # nginx keeps its old workers when it cannot use the new configuration
        self.assertIs(self.run_proxy(self.Proxy.make([{1, 2}])), False)

    def test_the_wait_ends_when_the_old_workers_have_gone_71e534dd0f4b(self):
        proxy = self.Proxy.make([{1, 2}, {1, 2, 3, 4}])
        outcome = self.run_proxy(proxy)
        self.assertIsInstance(outcome, ReloadInProgress)
        proxy.workers = [{3, 4}]
        self.assertTrue(asyncio.run(outcome.settled(1.0)))

    def test_the_wait_ends_at_its_time_when_an_old_worker_stays_71e534dd0f4b(self):
        outcome = self.run_proxy(self.Proxy.make([{1, 2}, {1, 2, 3, 4}]))
        self.assertFalse(asyncio.run(outcome.settled(0.1)))


if __name__ == '__main__':
    unittest.main()
