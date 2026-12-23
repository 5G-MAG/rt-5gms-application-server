'''Behaviours of the M3 server that follow the OpenAPI files and the clauses only (strict conformance)'''
import unittest

from rt_5gms_as.app import lists_uri_too_long, M3_PATH_PREFIX


class UriTooLongTests(unittest.TestCase):
    def test_every_operation_but_the_enumerate_operations_lists_414(self):
        for path in ('/certificates/a', '/content-preparation-templates/a', '/content-hosting-configurations/a',
                     '/content-hosting-configurations/a/active', '/content-hosting-configurations/a/purge'):
            self.assertTrue(lists_uri_too_long(M3_PATH_PREFIX + path), path)

    def test_enumerate_operations_do_not(self):
        for path in ('/certificates', '/content-preparation-templates', '/content-hosting-configurations',
                     '/content-publishing-configurations', '/certificates/'):
            self.assertFalse(lists_uri_too_long(M3_PATH_PREFIX + path), path)

    def test_other_paths_are_not_operations_of_the_api(self):
        self.assertFalse(lists_uri_too_long('/oauth2/token'))
        self.assertFalse(lists_uri_too_long('/other'))


if __name__ == '__main__':
    unittest.main()
