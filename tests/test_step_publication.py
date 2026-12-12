"""Verified geometry and its report must survive ordinary publication failures."""
import argparse
import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from test_mesh_validation import MESH, ascii_stl, tetrahedron
sys.path.insert(0, str(MESH))
import convert as conversion


@unittest.skipUnless(importlib.util.find_spec('OCP'), 'optional OCP dependency is not installed')
class StepPublicationTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.source = self.root / 'source.stl'
        self.output = self.root / 'result.step'
        self.report = self.root / 'reports' / 'result.json'
        self.source.write_bytes(ascii_stl(tetrahedron([(0, 0, 0), (1, 0, 0), (0, 1, 0), (0, 0, 1)])))
        self.args = argparse.Namespace(input=self.source, output=self.output, report=self.report,
            units='mm', holes='keep', hole_diameter_mm=None, ocp_path=None, delivery='faceted', hole_engine='paired', round_policy='infer', skip_deviation=True)

    def assert_retry_succeeds(self):
        self.assertFalse(self.output.exists())
        self.assertFalse(self.report.exists())
        result = conversion.convert(self.args)
        self.assertEqual(json.loads(self.report.read_text(encoding='utf-8')), result)
        self.assertEqual(result['step_sha256'], conversion.hashlib.sha256(self.output.read_bytes()).hexdigest())

    def test_report_serialization_failure_leaves_nothing_and_can_retry(self):
        def fail(*args, **kwargs):
            raise OSError('simulated report serialization failure')
        with patch.object(conversion.json, 'dump', side_effect=fail), patch.object(conversion.json, 'dumps', side_effect=fail):
            with self.assertRaises(OSError):
                conversion.convert(self.args)
        self.assert_retry_succeeds()

    def test_publication_failure_leaves_nothing_and_can_retry(self):
        with patch.object(conversion.os, 'link', side_effect=OSError('simulated disk full')):
            with self.assertRaises(OSError):
                conversion.convert(self.args)
        self.assert_retry_succeeds()

    def test_report_link_failure_rolls_back_step_and_can_retry(self):
        original_link = conversion.os.link
        def fail_report(source, destination):
            # convert() normalizes paths; TEMP may contain an 8.3 alias.
            if destination == self.report.resolve():
                raise PermissionError('simulated report publication failure')
            return original_link(source, destination)
        with patch.object(conversion.os, 'link', side_effect=fail_report):
            with self.assertRaises(PermissionError):
                conversion.convert(self.args)
        self.assert_retry_succeeds()

    def test_rollback_preserves_step_replaced_by_another_writer(self):
        original_link = conversion.os.link
        def replace_step(source, destination):
            if destination == self.report.resolve():
                self.output.unlink()
                self.output.write_bytes(b'other STEP')
                raise PermissionError('simulated report failure after concurrent replacement')
            return original_link(source, destination)
        with patch.object(conversion.os, 'link', side_effect=replace_step):
            with self.assertRaises(PermissionError):
                conversion.convert(self.args)
        self.assertEqual(self.output.read_bytes(), b'other STEP')
        self.assertFalse(self.report.exists())

    def test_concurrent_report_creation_is_preserved_without_leaving_step(self):
        original_read = conversion.Path.read_bytes
        created = False
        def concurrent_writer(path):
            nonlocal created
            data = original_read(path)
            if path.suffix == '.step' and not created:
                created = True
                self.report.parent.mkdir(parents=True, exist_ok=True)
                self.report.write_text('other writer', encoding='utf-8')
            return data
        with patch.object(conversion.Path, 'read_bytes', concurrent_writer):
            with self.assertRaises(FileExistsError):
                conversion.convert(self.args)
        self.assertFalse(self.output.exists())
        self.assertEqual(self.report.read_text(encoding='utf-8'), 'other writer')

    def test_source_modified_during_conversion_is_rejected_before_publication(self):
        original = conversion.write_facets
        def changed_source(*args):
            result = original(*args)
            self.source.write_bytes(b'changed while CAD was processing')
            return result
        with patch.object(conversion, 'write_facets', side_effect=changed_source):
            with self.assertRaisesRegex(ValueError, 'changed'):
                conversion.convert(self.args)
        self.assertFalse(self.output.exists())
        self.assertFalse(self.report.exists())


if __name__ == '__main__':
    unittest.main()
