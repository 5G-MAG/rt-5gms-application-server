# The access token that the Media AS gets from the authorization server of the Media AF (TS 26.510.0 clause 7.4.3, client credentials grant of RFC 6749):
# an expires_in that cannot be read as a number of seconds is not a reason to end the request with an exception that is not an AfError.
# License: 5G-MAG Public License (v1.0)
import asyncio
import unittest

import httpx

from rt_5gms_as import m3d


def af_with(token_body, requests):
    def handler(request):
        requests.append(request)
        if request.url.path == '/oauth2/token':
            return httpx.Response(200, content=token_body, headers={'Content-Type': 'application/json'})
        return httpx.Response(200, json={})
    return httpx.MockTransport(handler)


class Lifetime(unittest.TestCase):
    def get(self, token_body, clock=lambda: 1700000000.0):
        requests = []
        client = m3d.AfClient('http://af.example:7777', client_id='as1', client_secret='s', transport=af_with(token_body, requests), clock=clock)

        async def run():
            try:
                return await client.request('GET', client.api + '/x'), await client.request('GET', client.api + '/x')
            finally:
                await client.close()

        return asyncio.run(run()), [r for r in requests if r.url.path == '/oauth2/token']

    def test_an_expires_in_that_is_not_a_number_counts_as_one_that_was_not_given(self):
        # implementation choice (the specification is silent): the token is kept for the default lifetime that is used when expires_in is missing
        for value in ('null', '"abc"', '[3600]', '{}', '1e999', 'NaN', '""'):
            with self.subTest(expires_in=value):
                body = ('{"access_token": "tok", "token_type": "Bearer", "expires_in": %s}' % value).encode()
                (first, second), tokens = self.get(body)
                self.assertEqual((first.status_code, second.status_code), (200, 200))
                self.assertEqual(len(tokens), 1, 'the token is used again within its lifetime')

    def test_an_expires_in_that_is_a_number_is_read_as_before(self):
        for value, tokens_asked in (('3600', 1), ('"3600"', 1), ('3600.9', 1), ('5', 2), ('0', 2)):
            with self.subTest(expires_in=value):
                body = ('{"access_token": "tok", "expires_in": %s}' % value).encode()
                self.assertEqual(len(self.get(body)[1]), tokens_asked)


if __name__ == '__main__':
    unittest.main()
