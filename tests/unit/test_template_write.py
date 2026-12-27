# A Content Preparation Template is kept in two files (the media type and the body): a write that fails between them (a disk that is full, a rename that
# fails) leaves the template as it was before, whole, and a creation that fails leaves no template and no file.
# License: 5G-MAG Public License (v1.0)
import os
import tempfile
import unittest
from unittest import mock

from rt_5gms_as.templates import TemplateStore
from rt_5gms_as.utils import encode_resource_id

from tests.unit.test_certificate_write_failure import disk_full

OLD = (b'<old/>' * 3, 'text/plain')
NEW = (b'<new template with a body that is longer than the size limit of a failing write/>' * 2, 'application/xml')


class TemplateWrite(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.store = TemplateStore(self.dir.name)

    def files(self):
        return {sub: sorted(os.listdir(os.path.join(self.dir.name, sub))) for sub in ('body', 'type')}

    def test_a_replacement_whose_body_cannot_be_written_leaves_the_old_template_whole(self):
        self.store.put('t1', *OLD)
        # the media type is short enough to be written, the body is not: the old code had replaced the media type by then
        with disk_full():
            with self.assertRaises(OSError):
                self.store.put('t1', *NEW)
        self.assertEqual(self.store.get('t1'), OLD)
        self.assertEqual(TemplateStore(self.dir.name).get('t1'), OLD)
        self.assertEqual(self.files(), {'body': [encode_resource_id('t1')], 'type': [encode_resource_id('t1')]})

    def test_a_creation_whose_body_cannot_be_written_leaves_no_template_and_no_file(self):
        with disk_full():
            with self.assertRaises(OSError):
                self.store.put('t1', *NEW)
        self.assertFalse(self.store.have('t1'))
        self.assertEqual(self.store.ids(), [])
        self.assertEqual(self.files(), {'body': [], 'type': []})
        # the identifier can be used afterwards
        self.assertTrue(self.store.put('t1', *NEW))
        self.assertEqual(self.store.get('t1'), NEW)

    def test_a_rename_that_fails_after_the_other_one_was_done_leaves_the_old_template_whole(self):
        self.store.put('t1', *OLD)
        real = os.replace
        calls = []

        def replace(source, target):
            calls.append(os.path.basename(target))
            if len(calls) == 2:
                raise OSError(5, 'Input/output error')
            return real(source, target)
        with mock.patch('rt_5gms_as.templates.os.replace', replace):
            with self.assertRaises(OSError):
                self.store.put('t1', *NEW)
        self.assertEqual(self.store.get('t1'), OLD)
        self.assertEqual(self.files(), {'body': [encode_resource_id('t1')], 'type': [encode_resource_id('t1')]})

    def test_a_rename_that_fails_for_a_creation_leaves_no_template_and_no_file(self):
        real = os.replace
        calls = []

        def replace(source, target):
            calls.append(target)
            if len(calls) == 2:
                raise OSError(5, 'Input/output error')
            return real(source, target)
        with mock.patch('rt_5gms_as.templates.os.replace', replace):
            with self.assertRaises(OSError):
                self.store.put('t1', *NEW)
        self.assertFalse(self.store.have('t1'))
        self.assertEqual(self.files(), {'body': [], 'type': []})

    def test_a_template_that_is_written_is_whole_and_leaves_no_other_file(self):
        self.assertTrue(self.store.put('t1', *OLD))
        self.assertTrue(self.store.put('t1', *NEW))
        self.assertFalse(self.store.put('t1', *NEW))
        self.assertEqual(self.store.get('t1'), NEW)
        self.assertEqual(self.files(), {'body': [encode_resource_id('t1')], 'type': [encode_resource_id('t1')]})


if __name__ == '__main__':
    unittest.main()
