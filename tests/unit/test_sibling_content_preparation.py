# The Content Preparation Template of a distribution configuration describes the processing of the content of that distribution configuration only
# (the contentPreparationTemplateId of table 8.8.3.1-1 of the distribution configuration data type). The distribution configurations of one Content Hosting
# Configuration are served at the same path prefix, on host names of their own, by web proxy worker processes that serve all of them: each sibling has to
# apply its own template, whichever sibling a worker process served first. The whole AS runs (M3 provisioning, a real OpenResty, a mock origin).
# License: 5G-MAG Public License (v1.0)
import itertools
import unittest

from tests.unit.as_rig import RealAS

HOST_A = 'siga.example.net'
HOST_B = 'sigb.example.net'
TEMPLATES = '/content-preparation-templates'
HOSTING = '/content-hosting-configurations'
PROCESSING = {'Content-Type': 'application/vnd.5gmag.content-processing+json'}
MANIFEST = b'<BaseURL>http://origin.example/</BaseURL>'
# one request of each kind to every distribution, and as many rounds as it takes for a worker process that met one location to meet the other
ROUNDS = 30
_NUMBER = itertools.count(1)


def template(find, replace):
    return ('{"replacements": [{"find": "%s", "replace": "%s"}]}' % (find, replace)).encode()


class SiblingTemplates(RealAS):
    def provision_siblings(self, dist_a, dist_b):
        '''A Content Hosting Configuration with two distribution configurations at the same path of two host names, each with the rules that are given'''
        number = next(_NUMBER)
        prefix = '/m4d/s%d/' % number

        def distribution(name, host, rules):
            return dict({'distributionId': name, 'canonicalDomainName': host, 'baseURL': 'http://%s%s' % (host, prefix)}, **rules)
        body = {'name': 't', 'externalServiceId': 'com.example.t',
                'ingestConfiguration': {'mode': 'PULL', 'protocol': 'urn:3gpp:5gms:content-protocol:http-pull', 'baseURL': 'http://127.0.0.1:%d/media/' % self.origin.port},
                'distributionConfigurations': [distribution('siga', HOST_A, dist_a), distribution('sigb', HOST_B, dist_b)]}
        response = self.server.m3.post(HOSTING + '/siblings%d' % number, json=body)
        self.assertEqual(response.status_code, 201, response.text)
        self.addCleanup(lambda: self.server.m3.delete(HOSTING + '/siblings%d' % number))
        return prefix

    def create_template(self, name, body):
        response = self.server.m3.post(TEMPLATES + '/' + name, content=body, headers=PROCESSING)
        self.assertEqual(response.status_code, 201, response.text)
        self.addCleanup(lambda: self.server.m3.delete(TEMPLATES + '/' + name))

    def test_each_sibling_applies_its_own_content_preparation_template(self):
        self.origin.routes['/media/tpl.mpd'] = self.origin.answer(200, {'Content-Type': 'application/dash+xml'}, MANIFEST)
        self.create_template('sibling-a', template('http://origin.example/', 'https://a.example/'))
        self.create_template('sibling-b', template('http://origin.example/', 'https://b.example/'))
        prefix = self.provision_siblings({'contentPreparationTemplateId': 'sibling-a'}, {'contentPreparationTemplateId': 'sibling-b'})
        wrong = []
        for number in range(ROUNDS):
            for host, expected in ((HOST_A, b'<BaseURL>https://a.example/</BaseURL>'), (HOST_B, b'<BaseURL>https://b.example/</BaseURL>')):
                body = self.server.m4d(host, prefix + 'tpl.mpd')[2]
                if body != expected:
                    wrong.append((number, host, body))
        self.assertEqual(wrong, [])
