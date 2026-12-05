"""Workflow regression tests; no CAD application or OCP installation required."""
import importlib.util
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch


SCRIPT = Path(__file__).resolve().parents[1] / "skills/stl-to-editable-part/scripts/convert_part.py"
spec = importlib.util.spec_from_file_location("workflow_under_test", SCRIPT)
workflow = importlib.util.module_from_spec(spec)
spec.loader.exec_module(workflow)


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.source = self.root / "part.stl"
        self.source.write_bytes(b"test source")
        self.work = self.root / "work"
        self.work.mkdir()
        self.args = SimpleNamespace(units="mm", holes="keep", hole_diameter_mm=None, ocp_path=None)
        self.identity = workflow.mesh_identity(self.args, self.source)

    def prepare(self, args):
        args.output.write_bytes(b"test STEP")
        report = {
            "mesh": {"source_sha256": self.identity["source_sha256"]},
            "step_sha256": workflow.hash_file(args.output),
            "hole_status": "polygonal geometry retained by request",
            "round_trip": {"bounds_mm": [[0, 1], [0, 2], [0, 3]], "volume_mm3": 6},
        }
        args.report.write_text(json.dumps(report), encoding="utf-8")
        return report

    def test_failed_mesh_stage_can_be_retried_without_removing_files(self):
        def interrupted(args):
            self.prepare(args)
            raise RuntimeError("interrupted after writing geometry")

        untouched = self.work / "user-notes.txt"
        untouched.write_text("keep", encoding="utf-8")
        with patch.object(workflow, "prepare_mesh", side_effect=interrupted):
            with self.assertRaises(RuntimeError):
                workflow.mesh_stage(self.args, self.source, self.work, self.identity)
        with patch.object(workflow, "prepare_mesh", side_effect=self.prepare) as prepare:
            step, _ = workflow.mesh_stage(self.args, self.source, self.work, self.identity)
        self.assertEqual(prepare.call_count, 1)
        self.assertEqual(step.read_bytes(), b"test STEP")
        self.assertEqual(untouched.read_text(), "keep")

    def test_committed_mesh_stage_is_reused(self):
        with patch.object(workflow, "prepare_mesh", side_effect=self.prepare):
            original, _ = workflow.mesh_stage(self.args, self.source, self.work, self.identity)
        with patch.object(workflow, "prepare_mesh", side_effect=AssertionError("unneeded rebuild")):
            reused, _ = workflow.mesh_stage(self.args, self.source, self.work, self.identity)
        self.assertEqual(original, reused)

    def test_abandoned_uncommitted_stage_does_not_block_retry(self):
        # A hard process kill bypasses TemporaryDirectory cleanup.
        abandoned = self.work / ".mesh-stage-killed-process"
        abandoned.mkdir()
        partial = abandoned / "geometry.step"
        partial.write_bytes(b"partial conversion")
        with patch.object(workflow, "prepare_mesh", side_effect=self.prepare):
            step, _ = workflow.mesh_stage(self.args, self.source, self.work, self.identity)
        self.assertEqual(step.read_bytes(), b"test STEP")
        self.assertEqual(partial.read_bytes(), b"partial conversion")

    def test_legacy_mesh_stage_remains_readable(self):
        self.prepare(SimpleNamespace(output=self.work / "geometry.step", report=self.work / "geometry.json"))
        (self.work / "mesh-request.json").write_text(json.dumps(self.identity), encoding="utf-8")
        with patch.object(workflow, "prepare_mesh", side_effect=AssertionError("legacy rebuild")):
            step, _ = workflow.mesh_stage(self.args, self.source, self.work, self.identity)
        self.assertEqual(step, self.work / "geometry.step")

    def test_existing_partial_legacy_files_are_preserved(self):
        existing = self.work / "geometry.step"
        existing.write_bytes(b"user geometry")
        with self.assertRaises(ValueError):
            workflow.mesh_stage(self.args, self.source, self.work, self.identity)
        self.assertEqual(existing.read_bytes(), b"user geometry")

    def test_nonfinite_baseline_measurements_cannot_pass_import_validation(self):
        report = {"round_trip": {"bounds_mm": [[float("nan"), float("nan")]] * 3,
                                 "volume_mm3": float("nan")}}
        with self.assertRaises(ValueError):
            workflow.verify_import("solid_count=1\nbounds_mm=0,0,0,999,999,999\nvolume_mm3=999\n",
                                   report, 0.001, 0.01)

    def test_malformed_cached_report_has_actionable_error(self):
        with patch.object(workflow, "prepare_mesh", side_effect=self.prepare):
            step, _ = workflow.mesh_stage(self.args, self.source, self.work, self.identity)
        (step.parent / "geometry.json").write_text("[]", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "report"):
            workflow.mesh_stage(self.args, self.source, self.work, self.identity)

    def test_step_modified_after_cache_commit_is_rejected(self):
        with patch.object(workflow, "prepare_mesh", side_effect=self.prepare):
            step, _ = workflow.mesh_stage(self.args, self.source, self.work, self.identity)
        step.write_bytes(b"modified STEP")
        with self.assertRaisesRegex(ValueError, "hash"):
            workflow.mesh_stage(self.args, self.source, self.work, self.identity)

    def test_modified_verified_candidate_is_rejected(self):
        candidate = self.work / "editable.SLDPRT"
        candidate.write_bytes(b"validated part")
        receipt = self.work / "verified-result.json"
        receipt.write_text(json.dumps({"version": 1, "input": self.identity,
                                       "sha256": workflow.hash_file(candidate)}), encoding="utf-8")
        self.assertEqual(workflow.verified_candidate(receipt, self.identity)[0], candidate)
        candidate.write_bytes(b"modified part")
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            workflow.verified_candidate(receipt, self.identity)

    def test_verified_receipt_for_different_source_is_rejected(self):
        receipt = self.work / "verified-result.json"
        receipt.write_text(json.dumps({"version": 1, "input": {**self.identity, "input_units": "in"}}),
                           encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "does not match"):
            workflow.verified_candidate(receipt, self.identity)


if __name__ == "__main__":
    unittest.main()
