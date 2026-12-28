# A host name of a Content Hosting Configuration with an empty label ("a..b"): the web proxy refuses it as a server name ("invalid server name or wildcard") and
# the creation of the configuration fails with 500 (the reload of the web proxy fails). It is not a host name, and is answered with 400 (Context.ValueError).
# License: 5G-MAG Public License (v1.0)
import os
import tempfile
import unittest

from rt_5gms_as.context import Context
from rt_5gms_as.openapi_5g.models.application_server_content_hosting_configuration import ApplicationServerContentHostingConfiguration as CHC
from tests.unit.nginx_rig import HAVE_NGINX, Origin, Proxy, chc_dict
from tests.unit.test_context import CONFIG, new_context


class Names(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        config = os.path.join(self.dir.name, 'as.conf')
        with open(config, 'w') as fh:
            fh.write(CONFIG.format(d=self.dir.name))
        self.ctx = new_context(config)

    def refused(self, where, **kwargs):
        with self.assertRaises(Context.ValueError) as caught:
            self.ctx.addContentHostingConfiguration('c1', CHC.model_validate(chc_dict(1, **kwargs)))
        self.assertEqual(caught.exception.args[1], where)
        self.assertFalse(self.ctx.haveContentHostingConfiguration('c1'))

    def test_a_canonical_domain_name_with_an_empty_label_is_refused(self):
        for name in ('a..b', 'a..b.example', '*.a..b'):
            with self.subTest(name=name):
                self.refused('distributionConfigurations[0].canonicalDomainName', host=name)

    def test_a_domain_name_alias_with_an_empty_label_is_refused(self):
        for name in ('a..b', '*.a..b'):
            with self.subTest(name=name):
                self.refused('distributionConfigurations[0].domainNameAlias', dist={'domainNameAlias': name})

    def test_the_host_of_the_ingest_baseurl_with_an_empty_label_is_refused(self):
        self.refused('ingestConfiguration.baseURL', ingest={'baseURL': 'http://a..b:80/media/'})

    def test_host_names_of_plain_labels_are_still_accepted(self):
        for index, name in enumerate(('a.b', 'as.example.net', '*.example.net', 'a-b.c', 'localhost')):
            with self.subTest(name=name):
                self.ctx.addContentHostingConfiguration('c%d' % index, CHC.model_validate(chc_dict(1, host=name)))


@unittest.skipUnless(HAVE_NGINX, 'no openresty binary')
class Served(unittest.TestCase):
    def test_a_host_name_of_plain_labels_is_served(self):
        origin = Origin()
        self.addCleanup(origin.stop)
        origin.routes = {'/media/seg.m4s': origin.answer(200, {}, b'segment')}
        proxy = Proxy({'c1': chc_dict(origin.port, host='as.example.net')})
        self.addCleanup(proxy.stop)
        self.assertEqual(proxy.get('as.example.net', '/m4d/ps1/seg.m4s')[0], 200)


if __name__ == '__main__':
    unittest.main()
