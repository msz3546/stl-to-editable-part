"""Build and verify an editable SolidWorks part from an STL working copy."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
from types import SimpleNamespace
from uuid import uuid4
from urllib.parse import unquote


SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS))
from sw_dimension_density import review_dimension_counts, DIMENSION_REVIEW_THRESHOLD
sys.path.insert(0, str(SCRIPTS / "mesh"))
from convert import UNIT_IN_MM, convert as prepare_mesh

SW_SCRIPT = SCRIPTS / "solidworks" / "solidworks-part.ps1"
NATIVE_ROUTE = "SolidWorks native feature reconstruction"


def hash_file(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def mesh_identity(args, source):
    return {
        "source_sha256": hash_file(source),
        "input_units": args.units,
        "holes": args.holes,
        "hole_diameter_mm": args.hole_diameter_mm,
    }


def check_smooth_samples(report):
    """Recheck both sampled directions and face coverage before reusing a smooth STEP."""
    gate = report.get("delivery_gate")
    samples = report.get("sampled_deviation")
    trip = report.get("round_trip")
    if not all(isinstance(obj, dict) for obj in (gate, samples, trip)):
        raise ValueError("Missing sampled deviation evidence")
    limit = gate.get("max_allowed_sampled_deviation_mm")
    counts = samples.get("cad_face_interior_sample_counts")
    if (type(limit) not in (int, float) or not math.isfinite(limit) or limit <= 0
            or samples.get("triangle_interiors_and_edge_midpoints_sampled") is not True
            or samples.get("cad_samples_evaluated_on_exact_surfaces") is not True
            or not isinstance(counts, list) or not counts or len(counts) != trip.get("faces")
            or any(type(n) is not int or n < 1 for n in counts)):
        raise ValueError("Invalid sampling threshold or incomplete CAD face coverage")
    for key in ("mesh_to_cad", "cad_to_mesh"):
        data = samples.get(key)
        if not isinstance(data, dict):
            raise ValueError(f"Missing samples for {key}")
        maximum, size = data.get("max_mm"), data.get("sample_count")
        if (type(maximum) not in (int, float) or not math.isfinite(maximum) or not 0 <= maximum <= limit
                or type(size) is not int or size < 1 or (key == "cad_to_mesh" and size < sum(counts))):
            raise ValueError(f"Invalid sampling result or excess deviation for {key}")


def mesh_stage(args, source, work, identity):
    external_step = getattr(args, 'verified_geometry_step', None)
    external_report = getattr(args, 'verified_geometry_report', None)
    if external_step or external_report:
        if not (external_step and external_report):
            raise ValueError('Supply both verified geometry STEP and report')
        step = external_step.resolve(strict=True)
        report = read_json(external_report.resolve(strict=True))
        if not isinstance(report, dict) or not isinstance(report.get('delivery_gate'), dict) or not isinstance(report.get('round_trip'), dict):
            raise ValueError('Invalid verified geometry report')
        gate = report.get('delivery_gate', {})
        round_trip = report.get('round_trip', {})
        if (report.get('mesh', {}).get('source_sha256') != identity['source_sha256']
            or report.get('input_units') != args.units
            or report.get('step_sha256') != hash_file(step)
            or gate.get('mode') != 'smooth' or gate.get('unresolved_triangle_count') != 0
            or gate.get('sampled_deviation_verified') is not True
            or round_trip.get('valid') is not True or round_trip.get('solids') != 1 or round_trip.get('shells') != 1):
            raise ValueError('Verified geometry does not match source, units, STEP bytes or smooth-delivery evidence')
        check_smooth_samples(report)
        baseline_measurements(report)
        return step, report
    # Read pre-transactional caches in place, without deleting or replacing them.
    names = ("geometry.step", "geometry.json", "mesh-request.json")
    legacy = any((work / name).exists() for name in names)
    cache = work if legacy else work / "mesh-stage"
    step, report_path, request_path = (cache / name for name in names)
    if legacy or cache.exists():
        if not all(path.is_file() for path in (step, report_path, request_path)):
            raise ValueError("Incomplete mesh stage. Use a new work directory.")
        if read_json(request_path) != identity:
            raise ValueError("Existing mesh stage has a different source or geometry options. Use a new work directory.")
        report = read_json(report_path)
        if (not isinstance(report, dict) or not isinstance(report.get("mesh"), dict)
                or not isinstance(report.get("hole_status"), str)):
            raise ValueError("Invalid mesh stage report. Use a new work directory.")
        if report.get("step_sha256") != hash_file(step) or report["mesh"].get("source_sha256") != identity["source_sha256"]:
            raise ValueError("Mesh stage geometry or report no longer matches its recorded hash.")
        baseline_measurements(report)
        return step, report

    print("Preparing closed geometry from STL", flush=True)
    # Commit all three files with one directory rename. A failed conversion or a
    # killed process leaves only an uncommitted temporary directory; a retry can
    # start normally and never has to remove potentially user-owned work files.
    with tempfile.TemporaryDirectory(prefix=".mesh-stage-", dir=work) as temporary:
        staged = Path(temporary)
        report = prepare_mesh(SimpleNamespace(
            input=source, output=staged / names[0], units=args.units, holes=args.holes,
            hole_diameter_mm=args.hole_diameter_mm, ocp_path=args.ocp_path, report=staged / names[1],
            delivery='faceted', hole_engine='paired', round_policy='infer', skip_deviation=True,
        ))
        if report["mesh"]["source_sha256"] != identity["source_sha256"]:
            raise ValueError("The source STL changed while preparing the mesh. Use a new work directory.")
        report["output"] = str(step)
        (staged / names[1]).write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        with (staged / names[2]).open("x", encoding="utf-8") as stream:
            json.dump(identity, stream, indent=2)
        staged.rename(cache)
    return step, report


def powershell():
    system = Path(os.environ.get("SystemRoot", r"C:\Windows"))
    executable = system / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    if os.name != "nt" or not executable.is_file():
        raise OSError("Native SLDPRT creation requires Windows PowerShell 5.1 and SolidWorks.")
    return executable


def sw(args, job, mode, log_name, **parameters):
    command = [str(powershell()), "-NoProfile", "-STA", "-ExecutionPolicy", "Bypass",
               "-File", str(SW_SCRIPT), "-Mode", mode]
    if args.sw_root:
        parameters["SwRoot"] = args.sw_root.resolve(strict=True)
    for key, value in parameters.items():
        if value is not None:
            command += ["-" + key, str(value)]
    log = job / (log_name + ".log")
    print(f"SolidWorks {mode} ({log.name})", flush=True)
    with log.open("xb") as stream:
        try:
            result = subprocess.run(command, stdout=stream, stderr=subprocess.STDOUT, timeout=args.sw_timeout)
        except subprocess.TimeoutExpired as error:
            raise RuntimeError(f"SolidWorks {mode} timed out. Inspect the desktop for a dialog. Log: {log}") from error
    if result.returncode:
        raise RuntimeError(f"SolidWorks {mode} exited with {result.returncode}. Log: {log}")
    return log.read_text(encoding="utf-8", errors="replace")


def baseline_measurements(report):
    try:
        expected = report["round_trip"]
        bounds = expected["bounds_mm"]
        volume = expected["volume_mm3"]
        valid_number = lambda v: type(v) in (int, float) and math.isfinite(v)
        if (len(bounds) != 3 or not valid_number(volume) or volume <= 0
                or any(len(axis) != 2 or not all(valid_number(v) for v in axis)
                       or axis[0] >= axis[1] for axis in bounds)):
            raise ValueError("Invalid measurements")
    except (KeyError, TypeError, ValueError, OverflowError) as error:
        raise ValueError("Invalid baseline measurements in the geometry report.") from error
    return [axis[end] for end in (0, 1) for axis in bounds], volume


def verify_import(log, report, bounds_tolerance, volume_tolerance):
    solids = re.findall(r"^solid_count=(\d+)\s*$", log, re.M)
    bounds = re.findall(r"^bounds_mm=([^\r\n]+)", log, re.M)
    volume = re.findall(r"^volume_mm3=([^\r\n]+)", log, re.M)
    if not solids or solids[-1] != "1" or not bounds or not volume:
        raise ValueError("SolidWorks did not report a measurable imported solid.")
    xyz_bounds, expected_volume = baseline_measurements(report)
    native_bounds = list(map(float, bounds[-1].split(",")))
    native_volume = float(volume[-1])
    if len(native_bounds) != 6 or not all(math.isfinite(v) for v in [*native_bounds, native_volume]):
        raise ValueError("Invalid measurements for SolidWorks import.")
    if max(abs(a - b) for a, b in zip(native_bounds, xyz_bounds)) > bounds_tolerance:
        raise ValueError("SolidWorks import bounds differ from the working STEP.")
    if abs(native_volume - expected_volume) > volume_tolerance:
        raise ValueError("SolidWorks import volume differs from the working STEP.")


def stage_part(path, job, name):
    original = path.resolve(strict=True)
    if not original.is_file() or original.suffix.lower() != ".sldprt":
        raise ValueError(f"Expected a native SLDPRT file: {original}")
    staged = job / (name + ".SLDPRT")
    shutil.copyfile(original, staged)
    return staged


def check_plan_source(plan, report):
    if (not isinstance(plan, dict) or not isinstance(plan.get("features"), list)
            or not plan["features"] or not all(isinstance(f, dict) for f in plan["features"])):
        raise ValueError("Expected a feature plan")
    if "source_sha256" in plan and plan["source_sha256"] != report["mesh"]["source_sha256"]:
        raise ValueError("Plan was inferred from a different source")
    if "baseline_sha256" in plan and plan["baseline_sha256"] != report.get("step_sha256"):
        raise ValueError("Plan and STEP baseline do not match")
    if "analysis_sha256" in plan and plan["analysis_sha256"] != report.get("surface_analysis", {}).get("analysis_sha256"):
        raise ValueError("Plan was inferred from a different region analysis")
    kinds = [f.get("kind") for f in plan["features"] if f.get("kind")]
    if kinds:
        if (not plan.get("source_sha256") or not plan.get("baseline_sha256")
                or report.get("delivery_gate", {}).get("mode") != "smooth"):
            raise ValueError("Special features need a source-bound smooth baseline")
        if "oblique_cut" in kinds and not plan.get("analysis_sha256"):
            raise ValueError("Oblique cuts need a matching region analysis")
        for kind, family in (("open_shell", "rounded_shell"), ("box_fillet", "rounded_box"),
                             ("spline_loft", "spline_loft")):
            if kind in kinds and (report.get("family") != family or plan.get("plan_route") != family):
                raise ValueError("Plan and fitted shape family do not match")
        check_smooth_samples(report)


def check_native_export(job, source, report, plan, ocp_path=None):
    """Sample the actual reopened SW export with the same budget as the source fit."""
    if ocp_path:
        sys.path.insert(0, str(ocp_path.resolve(strict=True)))
    from plan_envelope import (deviation, load_mesh, measurements, read,
                               verify_round_surfaces, verify_tangencies)
    from rounded_shell import verify_shell
    path = job / "native-export.step"
    digest = hash_file(path)
    mesh = load_mesh(source, UNIT_IN_MM[report["input_units"]])
    if mesh.source_sha256 != report["mesh"]["source_sha256"]:
        raise ValueError("Source changed before native export verification")
    shape = read(path)
    trip = measurements(shape)
    if not trip["valid"] or trip["solids"] != 1 or trip["shells"] != 1:
        raise ValueError("Reopened native export must have one valid solid and one shell")
    family = report.get("family")
    evidence = report.get("fit_evidence", {})
    continuity = None
    if family == "rounded_shell":
        continuity = verify_shell(shape, evidence, report["fit_tolerance_mm"], verify_tangencies)
    elif family == "rounded_box":
        continuity = verify_round_surfaces(shape, evidence["radius_mm"], report["fit_tolerance_mm"])
    elif family == "spline_loft" and trip["faces"] != 6:
        raise ValueError("Unexpected surface count on the reopened loft")
    policy = report["sampled_deviation"]
    limit = report["delivery_gate"]["max_allowed_sampled_deviation_mm"]
    samples = deviation(mesh, shape, policy["sample_spacing_mm"], policy["max_samples_per_direction"],
                        policy["cad_tessellation_deflection_mm"], limit)
    measured = dict(round_trip=trip, sampled_deviation=samples, continuity=continuity,
                    delivery_gate=dict(max_allowed_sampled_deviation_mm=limit),
                    source_sha256=mesh.source_sha256, step_sha256=digest,
                    baseline_sha256=plan["baseline_sha256"], part_sha256=hash_file(job / "editable.SLDPRT"))
    check_smooth_samples(measured)
    if hash_file(path) != digest:
        raise ValueError("Native STEP changed during verification")
    with (job / "native-export.json").open("x", encoding="utf-8") as stream:
        json.dump(measured, stream, indent=2, allow_nan=False)
    return measured


def check_export_evidence(job, record, log):
    marker = "native_export=native-export.step" in log.splitlines()
    if not marker and "native_export_sha256" not in record:
        return  # Ordinary extrusion or an older receipt without an export claim.
    path = job / "native-export.json"
    if not marker or not path.is_file() or hash_file(path) != record.get("native_export_sha256"):
        raise ValueError("Native export evidence is missing or changed")
    data = read_json(path)
    step = job / "native-export.step"
    if (not step.is_file() or data.get("step_sha256") != hash_file(step)
            or data.get("part_sha256") != record.get("sha256")
            or data.get("baseline_sha256") != record.get("geometry_step_sha256")
            or data.get("source_sha256") != record["input"]["source_sha256"]):
        raise ValueError("Native export does not match this part, source or baseline")
    check_smooth_samples(data)


def build_part(args, source, work, step, report):
    job = work / f"native-{uuid4().hex}"
    job.mkdir()
    print(f"Native working directory: {job}", flush=True)
    baseline = job / "baseline.SLDPRT"
    staged_plan = job / 'plan.json'
    shutil.copyfile(args.plan.resolve(strict=True), staged_plan)
    plan = read_json(staged_plan)
    check_plan_source(plan, report)
    if args.imported_part:
        seed = stage_part(args.imported_part, job, "imported")
    else:
        seed = job / "import_source.step"
        shutil.copyfile(step, seed)
        if hash_file(seed) != report['step_sha256']:
            raise ValueError('Geometry baseline changed while copying into the native job')
    try:
        audit = sw(args, job, "Prepare", "01-import", Source=seed, Destination=baseline)
    except RuntimeError as error:
        if args.imported_part:
            raise
        raise RuntimeError(
            f"{error}\nIf STEP import failed, open {step} in desktop SolidWorks, "
            "save a working SLDPRT, then rerun with --imported-part."
        ) from error
    verify_import(audit, report, args.bounds_tolerance_mm, args.volume_tolerance_mm3)

    defined = job / "editable.SLDPRT"
    validate = {
        "Baseline": baseline,
        "VolumeToleranceMm3": args.volume_tolerance_mm3, "BoundsToleranceMm": args.bounds_tolerance_mm,
        "EditDimension": args.edit_dimension or "__auto__",
    }
    if not args.no_preview:
        validate["Preview"] = job / "review.bmp"
    sw(args, job, "RebuildValidate", "02-rebuild-validate", Source=staged_plan,
       Destination=defined, Template=args.template.resolve(strict=True) if args.template else None, **validate)
    if any(f.get("kind") for f in plan["features"]):
        check_native_export(job, source, report, plan, args.ocp_path)
    if hash_file(source) != report["mesh"]["source_sha256"]:
        raise ValueError("The source STL changed during conversion. Rerun with a new work directory.")
    return defined, job


def dimension_counts(log):
    """Read the final audit only. Reject truncated output and inconsistent totals."""
    rows = re.findall(r"^dimension_sketch_count=(\d+) id=(\S+)\r?$", log, re.M)
    totals = re.findall(r"^dimension_count=(\d+) dimension_density_threshold=(\d+) "
                        r"dimension_necessity_review=(required|not_triggered) scope=model sketches=(\d+)\r?$", log, re.M)
    if len(totals) != 1 or not rows:
        raise ValueError("Missing or duplicate final dimension inventory")
    total, limit, trigger, sketches = totals[0]
    counts = {"model": int(total)}
    for count, encoded in rows:
        name = unquote(encoded, errors="strict")
        key = "sketch:" + name
        if not name.strip() or key in counts or not 0 < int(count) <= counts["model"]:
            raise ValueError("Invalid sketch dimension inventory")
        counts[key] = int(count)
    if (len(rows) != int(sketches) or int(limit) != DIMENSION_REVIEW_THRESHOLD
            or (trigger == "required") != (counts["model"] > DIMENSION_REVIEW_THRESHOLD)):
        raise ValueError("Incomplete or inconsistent dimension inventory")
    return counts


def check_dimension_evidence(job, record, review=None):
    log = job / "02-rebuild-validate.log"
    if not log.is_file() or hash_file(log) != record.get("audit_sha256"):
        raise ValueError("Final audit log is missing or changed. Revalidate this part.")
    contents = log.read_text(encoding="utf-8", errors="replace")
    check_export_evidence(job, record, contents)
    counts = dimension_counts(contents)
    if review is not None and (not isinstance(review, dict) or review.get("part_sha256") != record["sha256"]):
        raise ValueError("Dimension review does not match this part")
    return review_dimension_counts(counts, review=review)


def save_receipt(job, record, review=None):
    audit = check_dimension_evidence(job, record, review)
    record["dimension_density_review"] = audit
    if audit["status"] != "pass":
        pending = job / "pending-review.json"
        if review is None:
            with pending.open("x", encoding="utf-8") as stream:
                json.dump(record, stream, ensure_ascii=False, indent=2)
            template = {"part_sha256": record["sha256"], "counts": audit["counts"],
                        "decision": "", "reason": "", "alternatives_checked": []}
            with (job / "dimension-review.json").open("x", encoding="utf-8") as stream:
                json.dump(template, stream, ensure_ascii=False, indent=2)
        raise ValueError(f"Dimension necessity review required for {audit['exceeded_scopes']}. "
                         f"Complete dimension-review.json and use --resume-review {pending}")
    receipt = job / "verified-result.json"
    with receipt.open("x", encoding="utf-8") as stream:
        json.dump(record, stream, ensure_ascii=False, indent=2)
    return receipt


def verified_candidate(receipt, identity, *, resume=False):
    record = read_json(receipt)
    if not isinstance(record, dict) or record.get("input") != identity:
        raise ValueError("The verified result does not match this STL, units or hole settings.")
    if record.get("version") != 2:
        raise ValueError("Legacy receipt lacks a final dimension inventory. Revalidate the saved plan.")
    candidate = receipt.parent / "editable.SLDPRT"
    digest = record.get("sha256")
    if not isinstance(digest, str) or not candidate.is_file() or hash_file(candidate) != digest:
        raise ValueError("The previously verified SLDPRT is missing or its SHA-256 has changed.")
    if resume:
        if receipt.name != "pending-review.json":
            raise ValueError("Resume requires pending-review.json")
        save_receipt(receipt.parent, record, read_json(receipt.parent / "dimension-review.json"))
    else:
        audit = record.get("dimension_density_review")
        if not isinstance(audit, dict) or audit.get("status") != "pass" or (
                check_dimension_evidence(receipt.parent, record, audit.get("review")) != audit):
            raise ValueError("Missing or inconsistent dimension review. Revalidate this part.")
    return candidate, record


def publish_part(candidate, output, expected_hash, source, expected_source_hash):
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(prefix=".part-", suffix=".tmp", dir=output.parent, delete=False) as stream:
        staged = Path(stream.name)
    try:
        shutil.copyfile(candidate, staged)
        if hash_file(staged) != expected_hash:
            raise OSError("Final copy did not match the validated candidate.")
        if hash_file(source) != expected_source_hash:
            raise ValueError("The source STL changed before the final copy.")
        # On Windows rename fails if the output already exists, including a concurrent publish.
        staged.rename(output)
    finally:
        staged.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path)
    parser.add_argument("output", type=Path, nargs="?")
    parser.add_argument("--work-dir", type=Path)
    parser.add_argument("--units", choices=tuple(UNIT_IN_MM), default="mm")
    parser.add_argument("--holes", choices=("auto", "require", "keep"), default="auto")
    parser.add_argument("--hole-diameter-mm", type=float)
    parser.add_argument("--ocp-path", type=Path)
    parser.add_argument("--sw-root", type=Path)
    parser.add_argument("--template", type=Path)
    parser.add_argument("--imported-part", type=Path)
    parser.add_argument("--verified-geometry-step", type=Path)
    parser.add_argument("--verified-geometry-report", type=Path)
    route = parser.add_mutually_exclusive_group(required=True)
    route.add_argument("--plan", type=Path)
    route.add_argument("--fit-envelope", choices=("auto", "rounded_shell", "rounded_box", "spline_loft"),
                       help="fit one complete supported shape and rebuild its native features")
    route.add_argument("--prepare-only", action="store_true", help="prepare the STEP and geometry report for a native plan")
    route.add_argument("--reuse-verified", type=Path, metavar="VERIFIED-RESULT.JSON")
    route.add_argument("--resume-review", type=Path, metavar="PENDING-REVIEW.JSON")
    parser.add_argument("--edit-dimension")
    parser.add_argument("--volume-tolerance-mm3", type=float, default=0.01)
    parser.add_argument("--bounds-tolerance-mm", type=float, default=0.001)
    parser.add_argument("--sw-timeout", type=int, default=180, help="timeout per SolidWorks stage, in seconds")
    parser.add_argument("--no-preview", action="store_true")
    args = parser.parse_args()
    if bool(args.verified_geometry_step) != bool(args.verified_geometry_report):
        parser.error('Supply both --verified-geometry-step and --verified-geometry-report.')
    if args.verified_geometry_step and (not args.plan or args.holes != 'auto' or args.hole_diameter_mm is not None):
        parser.error('Verified geometry is for --plan builds and defines its own hole reconstruction recipe.')
    reuse = args.reuse_verified or args.resume_review
    if args.fit_envelope and (args.holes != 'auto' or args.hole_diameter_mm is not None or args.imported_part):
        parser.error("Envelope fitting requires an unmodified mesh and no import or hole overrides.")
    if not reuse and not args.work_dir:
        parser.error("Supply --work-dir to prepare geometry or build a new part.")
    if not args.prepare_only and not args.output:
        parser.error("Supply an SLDPRT output for a native build or reuse.")
    if args.prepare_only and (args.output or args.imported_part or args.template or args.edit_dimension):
        parser.error("--prepare-only needs an STL and a work directory. Supply build options with --plan.")
    if reuse and (
        args.imported_part or args.template or args.edit_dimension
        or args.volume_tolerance_mm3 != 0.01 or args.bounds_tolerance_mm != 0.001
    ):
        parser.error("Build or validation overrides require a new build.")
    if args.hole_diameter_mm is not None and (
        not math.isfinite(args.hole_diameter_mm) or args.hole_diameter_mm <= 0 or args.holes == "keep"
    ):
        parser.error("--hole-diameter-mm requires a positive finite value with hole reconstruction enabled.")
    if args.sw_timeout <= 0 or any(not math.isfinite(v) or v < 0 for v in (args.volume_tolerance_mm3, args.bounds_tolerance_mm)):
        parser.error("Provide a positive timeout and finite, nonnegative tolerances.")
    try:
        source = args.input.resolve(strict=True)
        output = args.output.resolve() if args.output else None
        if not source.is_file() or source.suffix.lower() != ".stl" or (output and output.suffix.lower() != ".sldprt"):
            raise ValueError("Use an STL input and an SLDPRT output for build or reuse.")
        if output and output.exists():
            raise FileExistsError(f"Output already exists: {output}")
        if os.name != "nt":
            raise OSError("This SolidWorks workflow requires Windows.")
        identity = mesh_identity(args, source)
        if reuse:
            receipt = reuse.resolve(strict=True)
            candidate, record = verified_candidate(receipt, identity, resume=bool(args.resume_review))
            if args.resume_review:
                receipt = receipt.parent / "verified-result.json"
        else:
            if not args.prepare_only:
                powershell()
            work = args.work_dir.resolve()
            work.mkdir(parents=True, exist_ok=True)
            if args.fit_envelope:
                if args.ocp_path:
                    sys.path.insert(0, str(args.ocp_path.resolve(strict=True)))
                from plan_envelope import prepare
                fitted = work / ("fit-"+uuid4().hex)
                report = prepare(source, fitted, args.fit_envelope, units=args.units)
                print(f"Measured {report['family']} in {fitted}", flush=True)
                args.plan = fitted / "plan.json"
                args.verified_geometry_step = fitted / "result.step"
                args.verified_geometry_report = fitted / "result.json"
            step, report = mesh_stage(args, source, work, identity)
            if args.prepare_only:
                print(json.dumps({"step": str(step), "geometry_report": str(step.with_suffix(".json")),
                                  "input_units": args.units, "hole_status": report["hole_status"]},
                                 ensure_ascii=False, indent=2))
                return
            candidate, job = build_part(args, source, work, step, report)
            record = {"version": 2, "input": identity, "route": NATIVE_ROUTE,
                      "audit_sha256": hash_file(job / "02-rebuild-validate.log"),
                      "hole_status": report["hole_status"], "sha256": hash_file(candidate),
                      "geometry_step_sha256": report.get('step_sha256'),
                      "plan_sha256": hash_file(job/'plan.json')}
            if (job / "native-export.json").is_file():
                record["native_export_sha256"] = hash_file(job / "native-export.json")
            receipt = save_receipt(job, record)
        publish_part(candidate, output, record["sha256"], source, identity["source_sha256"])
        print(json.dumps({"output": str(output), "route": record.get("route"),
                          "work_dir": str(receipt.parent), "input_units": args.units,
                          "hole_status": record.get("hole_status"), "sha256": record["sha256"],
                          "dimension_counts": record["dimension_density_review"]["counts"],
                          "native_export_report": str(receipt.parent / "native-export.json")
                          if record.get("native_export_sha256") else None,
                          "verified_result": str(receipt), "reused": bool(reuse)},
                         ensure_ascii=False, indent=2))
    except (OSError, ImportError, ValueError, RuntimeError) as error:
        parser.exit(1, f"STL to editable SolidWorks part stopped: {error}\n")


if __name__ == "__main__":
    main()
