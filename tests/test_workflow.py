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

    def candidate_record(self, count=100, total=None):
        candidate = self.work / "editable.SLDPRT"
        candidate.write_bytes(b"validated part")
        total = total if total is not None else count
        log = self.work / "02-rebuild-validate.log"
        trigger = "required" if total > 100 else "not_triggered"
        log.write_text(f"dimension_sketch_count={count} id=Hole%20A\n"
                       f"dimension_count={total} dimension_density_threshold=100 "
                       f"dimension_necessity_review={trigger} scope=model sketches=1\n", encoding="utf-8")
        return candidate, {"version": 2, "input": self.identity, "sha256": workflow.hash_file(candidate),
                           "audit_sha256": workflow.hash_file(log)}

    def test_modified_verified_candidate_is_rejected(self):
        candidate, record = self.candidate_record()
        receipt = workflow.save_receipt(self.work, record)
        self.assertEqual(workflow.verified_candidate(receipt, self.identity)[0], candidate)
        candidate.write_bytes(b"modified part")
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            workflow.verified_candidate(receipt, self.identity)

    def test_native_step_and_evidence_are_required_for_new_export_receipts(self):
        _, record = self.candidate_record()
        step, _, data = self.verified_geometry()
        export = self.work / "native-export.step"
        export.write_bytes(step.read_bytes())
        log = self.work / "02-rebuild-validate.log"
        log.write_bytes(b"native_export=native-export.step\n"+log.read_bytes())
        record.update(audit_sha256=workflow.hash_file(log), geometry_step_sha256="baseline")
        with self.assertRaisesRegex(ValueError, "export evidence"):
            workflow.save_receipt(self.work, record)
        report = self.work / "native-export.json"
        data.update(step_sha256=workflow.hash_file(export), baseline_sha256="baseline",
                    part_sha256=record["sha256"], source_sha256=self.identity["source_sha256"])
        report.write_text(json.dumps(data))
        record["native_export_sha256"] = workflow.hash_file(report)
        receipt = workflow.save_receipt(self.work, record)
        workflow.verified_candidate(receipt, self.identity)
        export.write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "Native export"):
            workflow.verified_candidate(receipt, self.identity)
        report.write_text("{}")
        with self.assertRaisesRegex(ValueError, "export evidence"):
            workflow.verified_candidate(receipt, self.identity)

    def test_dense_part_waits_for_bound_review_then_resumes_without_cad(self):
        candidate, record = self.candidate_record(count=101, total=104)
        with self.assertRaisesRegex(ValueError, "necessity review"):
            workflow.save_receipt(self.work, record)
        self.assertFalse((self.work / "verified-result.json").exists())
        pending = self.work / "pending-review.json"
        with self.assertRaises(ValueError):
            workflow.verified_candidate(pending, self.identity)
        template = self.work / "dimension-review.json"
        review = workflow.read_json(template)
        self.assertEqual(review["counts"], {"sketch:Hole A": 101, "model": 104})
        review.update(decision="retain", reason="Measured nonrepeating boundaries",
                      alternatives_checked=["Uniform pitch exceeded the fit tolerance"])
        for bad in ({"counts": {"model": 104}}, {"part_sha256": "stale"}, {"reason": " "},
                    {"alternatives_checked": []}, {"decision": "reduce"}):
            template.write_text(json.dumps({**review, **bad}), encoding="utf-8")
            with self.assertRaises(ValueError):
                workflow.verified_candidate(pending, self.identity, resume=True)
            self.assertFalse((self.work / "verified-result.json").exists())
        template.write_text(json.dumps(review), encoding="utf-8")
        with patch.object(workflow, "sw", side_effect=AssertionError("unnecessary CAD invocation")):
            workflow.verified_candidate(pending, self.identity, resume=True)
            saved, result = workflow.verified_candidate(self.work / "verified-result.json", self.identity)
        self.assertEqual(saved, candidate)
        self.assertTrue(result["dimension_density_review"]["review_completed"])

    def test_feature_dimensions_trigger_model_review_at_101(self):
        _, record = self.candidate_record(count=85, total=101)
        with self.assertRaisesRegex(ValueError, "necessity review"):
            workflow.save_receipt(self.work, record)
        self.assertEqual(record["dimension_density_review"]["exceeded_scopes"], {"model": 101})

    def test_legacy_or_tampered_audit_does_not_pass(self):
        _, record = self.candidate_record(99)
        path = workflow.save_receipt(self.work, record)
        (self.work / "02-rebuild-validate.log").write_text("changed", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "audit log"):
            workflow.verified_candidate(path, self.identity)
        path.write_text(json.dumps({**record, "version": 1}), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "Legacy"):
            workflow.verified_candidate(path, self.identity)

    def test_incomplete_counts_cannot_pass(self):
        self.candidate_record()
        log = (self.work / "02-rebuild-validate.log").read_text(encoding="utf-8")
        for bad in ("", log + log, log.replace("sketches=1", "sketches=2"),
                    log.replace("not_triggered", "required"), log.replace("sketch_count=100", "sketch_count=101")):
            with self.assertRaises(ValueError):
                workflow.dimension_counts(bad)

    def test_verified_receipt_for_different_source_is_rejected(self):
        receipt = self.work / "verified-result.json"
        receipt.write_text(json.dumps({"version": 1, "input": {**self.identity, "input_units": "in"}}),
                           encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "does not match"):
            workflow.verified_candidate(receipt, self.identity)

    def verified_geometry(self):
        step, path = self.root/'smooth.step', self.root/'smooth.json'
        report = self.prepare(SimpleNamespace(output=step, report=path))
        report.update(input_units='mm', delivery_gate={'mode':'smooth', 'unresolved_triangle_count':0,
                                                      'sampled_deviation_verified':True})
        report['round_trip'].update(valid=True, solids=1, shells=1, faces=6)
        report['delivery_gate']['max_allowed_sampled_deviation_mm'] = .05
        report['sampled_deviation'] = {
            'triangle_interiors_and_edge_midpoints_sampled': True,
            'cad_samples_evaluated_on_exact_surfaces': True,
            'cad_face_interior_sample_counts': [3] * 6,
            'mesh_to_cad': {'max_mm': .02, 'sample_count': 25},
            'cad_to_mesh': {'max_mm': .01, 'sample_count': 33},
        }
        path.write_text(json.dumps(report), encoding='utf-8')
        self.args.verified_geometry_step, self.args.verified_geometry_report = step, path
        return step, path, report

    def test_verified_smooth_baseline_bypasses_faceted_preparation(self):
        step, _, _ = self.verified_geometry()
        with patch.object(workflow, 'prepare_mesh', side_effect=AssertionError('must reuse smooth baseline')):
            selected, report = workflow.mesh_stage(self.args, self.source, self.work, self.identity)
        self.assertEqual(selected, step.resolve())
        self.assertEqual(report['delivery_gate']['mode'], 'smooth')

    def test_verified_baseline_byte_change_is_rejected(self):
        step, _, _ = self.verified_geometry()
        step.write_bytes(b'changed geometry')
        with self.assertRaises(ValueError):
            workflow.mesh_stage(self.args, self.source, self.work, self.identity)

    def test_verified_baseline_with_missing_deviation_is_rejected(self):
        _, path, report = self.verified_geometry()
        report['delivery_gate']['sampled_deviation_verified'] = False
        path.write_text(json.dumps(report), encoding='utf-8')
        with self.assertRaises(ValueError):
            workflow.mesh_stage(self.args, self.source, self.work, self.identity)

    def test_verified_baseline_wrong_units_is_rejected(self):
        _, path, report = self.verified_geometry()
        report['input_units'] = 'in'
        path.write_text(json.dumps(report), encoding='utf-8')
        with self.assertRaises(ValueError):
            workflow.mesh_stage(self.args, self.source, self.work, self.identity)

    def test_boolean_flag_does_not_replace_two_way_sampling_evidence(self):
        for invalid in ({"cad_to_mesh": None}, {"mesh_to_cad": {"max_mm": .06, "sample_count": 50}},
                        {"cad_to_mesh": {"max_mm": float("nan"), "sample_count": 50}},
                        {"cad_face_interior_sample_counts": [1, 1, 1, 1, 1, 0]}):
            _, path, report = self.verified_geometry()
            report["sampled_deviation"].update(invalid)
            path.write_text(json.dumps(report), encoding="utf-8")
            with self.assertRaises(ValueError):
                workflow.mesh_stage(self.args, self.source, self.work, self.identity)


if __name__ == "__main__":
    unittest.main()
