# Test, through the whole AS (HTTP requests of an M3 client to the M3 server of the AS), of the procedure with which the state of a Content Publishing Configuration is polled
# at reference point M3u: the interrogation of clause 4.5.5.8, to which clause 4.5.5.7 points after a (de)activation that is accepted but not finished. What the AS answers
# while a (de)activation is still going on is tested with the answers of the handlers in test_activation_in_progress.py (the row identifier is in the name of that test too).
# License: 5G-MAG Public License (v1.0)
import unittest

from tests.unit.as_rig import RealAS, problem_of
from tests.unit.test_content_publishing import cpc_dict

PUBLISHING = '/content-publishing-configurations'


def body(number):
    '''A Content Publishing Configuration of its own (the AS is shared by the tests of the class and no two resources have the same M4u or M2u base URL)'''
    base = cpc_dict()
    return cpc_dict(contributionConfigurations=[dict(base['contributionConfigurations'][0], canonicalDomainName='up%d.example.net' % number,
                                                     baseURL='http://up%d.example.net/m4u/ps%d/' % (number, number))],
                    egestConfiguration=dict(base['egestConfiguration'], baseURL='http://as.example.net/m2u/ps%d/' % number))


class ContentPublishingStatePolling(RealAS):
    def poll(self, rid):
        return self.server.m3.get('%s/%s/active' % (PUBLISHING, rid))

    def test_4419ba466e44_the_state_of_a_content_publishing_configuration_is_polled_with_get_and_answered_200_with_a_json_boolean(self):
        # clause 4.5.5.7: "The state of the Content Publishing Configuration may then be polled using the procedure specified in clause 4.5.4.8." The procedure of that
        # clause for a Content Publishing Configuration is the one of clause 4.5.5.8: the HTTP GET method with an empty body at the URL of the resource, answered with
        # 200 and "a JSON object of type boolean with the value true for active and false for inactive" (the OpenAPI document has no other answer for the operation)
        rid = 'poll-state'
        self.assertEqual(self.server.m3.post('%s/%s' % (PUBLISHING, rid), json=body(1)).status_code, 201)
        # a configuration is active when it is created; each step is a (de)activation that is accepted and then polled (None: the poll alone)
        state = True
        for step in (None, True, False, False, True):
            with self.subTest(step=step):
                if step is not None:
                    self.assertEqual(self.server.m3.post('%s/%s/active' % (PUBLISHING, rid), json=step).status_code, 204)
                    state = step
                response = self.poll(rid)
                self.assertEqual((response.request.method, response.request.content), ('GET', b''))
                self.assertEqual(response.status_code, 200)
                self.assertTrue(response.headers['content-type'].startswith('application/json'), response.headers['content-type'])
                self.assertEqual(response.content.strip(), b'true' if state else b'false')
                self.assertIs(response.json(), state)

    def test_4419ba466e44_the_poll_gives_the_state_of_the_resource_at_the_url_and_no_state_for_a_resource_that_is_not_there(self):
        # the state that is polled is that of the resource at the URL (clause 4.5.5.8: "The target resource shall be indicated in the request URL"): two resources
        # are in different states, and a URL of no resource gets the error response of the clause instead of a state
        self.assertEqual(self.server.m3.post(PUBLISHING + '/poll-a', json=body(2)).status_code, 201)
        self.assertEqual(self.server.m3.post(PUBLISHING + '/poll-b', json=body(3)).status_code, 201)
        self.assertEqual(self.server.m3.post(PUBLISHING + '/poll-b/active', json=False).status_code, 204)
        self.assertIs(self.poll('poll-a').json(), True)
        self.assertIs(self.poll('poll-b').json(), False)
        problem_of(self, self.poll('poll-never-existed'), 404)


if __name__ == '__main__':
    unittest.main()
