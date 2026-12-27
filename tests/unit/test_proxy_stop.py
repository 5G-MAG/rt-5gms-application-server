# The stop of the web proxy process (WebProxyInterface.stopDaemon and _wait): a process that does not leave after SIGTERM is killed after a time that the
# operator can set, and a wait with a time limit that runs out answers False and does not fail. The processes are real ones (the Python interpreter as a
# stand-in for the web proxy, one of them ignoring SIGTERM).
# License: 5G-MAG Public License (v1.0)
import asyncio
import logging
import signal
import sys
import time
import unittest

from rt_5gms_as.proxy_factory import WebProxyInterface

OBEYS = [sys.executable, '-c', 'import time; print("up", flush=True); time.sleep(300)']
IGNORES = [sys.executable, '-c', 'import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); print("up", flush=True); time.sleep(300)']
EXITS = [sys.executable, '-c', 'print("done")']


class Context(object):
    def __init__(self, stop_timeout=None):
        self.stop_timeout = stop_timeout

    def getConfigVar(self, section, name, default=None):
        return self.stop_timeout if name == 'web_proxy_stop_timeout' and self.stop_timeout is not None else default

    def appLog(self):
        return logging.getLogger('test')


class Stop(unittest.TestCase):
    def run_proxy(self, cmd, scenario, stop_timeout=None):
        '''Start the process, run the scenario (a coroutine function of the proxy) with a limit that makes a hang a failure, and make sure that nothing is left running'''
        async def main():
            proxy = WebProxyInterface(Context(stop_timeout))
            await proxy._startDaemon(cmd)
            proc = proxy._WebProxyInterface__daemon['proc']
            try:
                if cmd is not EXITS:
                    # the process has set up its handling of SIGTERM when it says that it is up
                    self.assertEqual(await asyncio.wait_for(proc.stdout.readline(), 20), b'up\n')
                return await asyncio.wait_for(scenario(proxy, proc), 20)
            finally:
                if proc.returncode is None:
                    proc.kill()
                    await proc.wait()
        return asyncio.run(main())

    def test_a_wait_with_a_limit_that_runs_out_is_false_and_the_process_is_still_there(self):
        async def scenario(proxy, proc):
            self.assertIs(await proxy._wait(0.3), False)
            self.assertTrue(proxy.daemonRunning())
            self.assertIsNone(proc.returncode)
            # the streams can be read again at the next wait: the process ends, the wait is True and the output is there
            proc.kill()
            self.assertIs(await proxy._wait(), True)
            self.assertFalse(proxy.daemonRunning())
            self.assertEqual(proxy.daemonReturnCode(), -signal.SIGKILL)
        self.run_proxy(OBEYS, scenario)

    def test_a_wait_for_a_process_that_ends_in_time_is_true_with_its_output(self):
        async def scenario(proxy, proc):
            self.assertIs(await proxy._wait(10), True)
            self.assertEqual(proxy.daemonStdout(), 'done\n')
            self.assertEqual(proxy.daemonReturnCode(), 0)
            self.assertFalse(proxy.daemonRunning())
        self.run_proxy(EXITS, scenario)

    def test_a_process_that_obeys_sigterm_is_stopped_by_it(self):
        async def scenario(proxy, proc):
            self.assertIs(await proxy.stopDaemon(), True)
            self.assertFalse(proxy.daemonRunning())
            self.assertEqual(proxy.daemonReturnCode(), -signal.SIGTERM)
        self.run_proxy(OBEYS, scenario, stop_timeout='30')

    def test_a_process_that_ignores_sigterm_is_killed_after_the_time_of_the_option(self):
        async def scenario(proxy, proc):
            started = time.monotonic()
            self.assertIs(await proxy.stopDaemon(), True)
            self.assertGreaterEqual(time.monotonic() - started, 0.5)
            self.assertFalse(proxy.daemonRunning())
            self.assertEqual(proxy.daemonReturnCode(), -signal.SIGKILL)
        self.run_proxy(IGNORES, scenario, stop_timeout='0.6')

    def test_the_time_is_10_seconds_by_default(self):
        waited = []

        async def scenario(proxy, proc):
            original = proxy._wait

            async def wait(timeout=None):
                waited.append(timeout)
                return await original(0.2 if timeout is not None else None)
            proxy._wait = wait
            await proxy.stopDaemon()
        self.run_proxy(IGNORES, scenario)
        self.assertEqual(waited, [10.0, None])


if __name__ == '__main__':
    unittest.main()
