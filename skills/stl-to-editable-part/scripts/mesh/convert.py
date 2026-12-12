"""Convert a closed STL shell to a verified AP214 STEP solid."""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import sys
from tempfile import NamedTemporaryFile, TemporaryDirectory

from faceted_step import convert as write_facets


UNIT_IN_MM = {'mm': 1.0, 'cm': 10.0, 'm': 1000.0, 'in': 25.4, 'ft': 304.8}


def publish(staged, destination, report_path, report, source):
    """Publish complete files without overwriting a concurrent writer's output.

    Each hard link is atomic and requires its staged file on the same volume.
    Ordinary failures roll back links created here; multi-file crash atomicity
    is provided only by the enclosing mesh-stage directory transaction.
    """
    payload = json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False).encode('utf-8')
    staged_report = None
    published = []
    try:
        if report_path:
            with NamedTemporaryFile(prefix='.step-report-', suffix='.tmp', dir=report_path.parent, delete=False) as stream:
                staged_report = Path(stream.name)
                stream.write(payload)
        if hashlib.sha256(source.read_bytes()).hexdigest() != report['mesh']['source_sha256']:
            raise ValueError('Source STL changed during conversion; no output was published')
        outputs = [(staged, destination)]
        if report_path:
            outputs.append((staged_report, report_path))
        for private, output in outputs:
            # Unlike POSIX rename, link never overwrites an existing target.
            os.link(private, output)
            published.append((private, output))
    except BaseException:
        for private, output in reversed(published):
            try:
                if output.samefile(private):
                    output.unlink()
            except FileNotFoundError:
                pass
        raise
    finally:
        if staged_report:
            staged_report.unlink(missing_ok=True)


def convert(args):
    if args.ocp_path:
        sys.path.insert(0, str(args.ocp_path.resolve(strict=True)))

    from OCP.IFSelect import IFSelect_RetDone
    from OCP.Interface import Interface_Static
    from OCP.ShapeUpgrade import ShapeUpgrade_UnifySameDomain
    from OCP.STEPControl import STEPControl_AsIs, STEPControl_Writer

    from round_holes import recover
    from step_core import check_measurements, measurements, read
    from mesh_regions import load_mesh, analyze
    from surface_validation import delivery_gate, deviation, load_review
    import numpy as np

    delivery = getattr(args, 'delivery', 'smooth')
    engine = getattr(args, 'hole_engine', 'walls')
    policy = getattr(args, 'round_policy', 'review')
    fit_tolerance = getattr(args, 'fit_tolerance_mm', 1e-4)
    maximum_deviation = getattr(args, 'max_deviation_mm', .05)
    skip_deviation = getattr(args, 'skip_deviation', False)
    if delivery not in ('smooth', 'faceted') or engine not in ('walls', 'paired', 'csg') or policy not in ('review', 'infer'):
        raise ValueError('Invalid delivery, hole engine or circularity policy')
    if any(not math.isfinite(v) or v <= 0 for v in (fit_tolerance, maximum_deviation)):
        raise ValueError('Fit and delivery tolerances must be positive and finite')
    if skip_deviation and delivery != 'faceted':
        raise ValueError('Smooth delivery requires bidirectional sampled deviation verification')

    source = args.input.resolve(strict=True)
    destination = args.output.resolve()
    report_path = args.report.resolve() if args.report else None
    if source.suffix.lower() != '.stl' or destination.suffix.lower() not in {'.step', '.stp'}:
        raise ValueError('Use an STL input and STEP or STP output')
    if report_path and (report_path.suffix.lower() != '.json' or report_path == destination):
        raise ValueError('The report must have a separate .json path')
    for output_path in (destination, report_path):
        if output_path and output_path.exists():
            raise FileExistsError(output_path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    if report_path:
        report_path.parent.mkdir(parents=True, exist_ok=True)

    with TemporaryDirectory(prefix='stl-to-step-', dir=destination.parent) as temporary:
        temporary = Path(temporary)
        intermediate = temporary / 'faceted.step'
        expected = write_facets(source, intermediate, UNIT_IN_MM[args.units])
        if hashlib.sha256(source.read_bytes()).hexdigest() != expected['source_sha256']:
            raise ValueError('Source STL changed during conversion; no output was published')
        mesh = load_mesh(source, UNIT_IN_MM[args.units])
        analysis = analyze(mesh, fit_tolerance)
        review = load_review(getattr(args, 'surface_review', None), analysis)
        shape = read(intermediate)
        original = measurements(shape)
        check_measurements(original, expected)

        unifier = ShapeUpgrade_UnifySameDomain(shape, True, True, False)
        unifier.SetSafeInputMode(True)
        unifier.SetLinearTolerance(1e-7)
        unifier.SetAngularTolerance(1e-6)
        unifier.Build()
        merged = unifier.Shape()
        merged_metrics = measurements(merged)
        check_measurements(merged_metrics, expected)

        final_shape = merged
        holes = []
        recovery = None
        hole_status = 'polygonal geometry retained by request'
        recovered_triangles = []
        if args.holes != 'keep':
            try:
                if policy != 'infer':
                    raise ValueError('Circularity needs design review. After review use --round-policy infer '
                                     'to permit replacing polygonal bands by cylinders')
                if engine == 'csg':
                    from csg_holes import recover as recover_csg
                    recovery = recover_csg(merged, mesh, analysis, review, args.hole_diameter_mm)
                    recovered_triangles = recovery.recovered_triangles
                elif engine == 'walls':
                    from wall_holes import recover as recover_walls
                    selected_analysis = analysis
                    if review is not None:
                        selected_analysis = dict(analysis, candidate_cylinders=[dict(c,
                            rebuildable=c['rebuildable'] and c['id'] in review['round_candidate_ids'])
                            for c in analysis['candidate_cylinders']])
                    recovery = recover_walls(merged, mesh, selected_analysis, args.hole_diameter_mm)
                    recovered_triangles = recovery.recovered_triangles
                else:
                    recovery = recover(merged, args.hole_diameter_mm, merged_metrics)
                    for candidate in analysis['candidate_cylinders']:
                        if candidate['side'] == 'internal' and any(
                            abs(candidate['radius_mm']-h['radius']) < fit_tolerance
                            and abs(sum(a*b for a, b in zip(candidate['axis_direction'], h['axis_direction']))) > 1-1e-8
                            and max(candidate['axial_range_mm'])-min(candidate['axial_range_mm']) <= h['depth_mm']+fit_tolerance
                            and np.linalg.norm(np.cross(
                                np.asarray(candidate['axis_point_mm'])-h['start_mm'],
                                h['axis_direction'])) < fit_tolerance for h in recovery.holes):
                            recovered_triangles.extend(candidate['source_triangle_indices_zero_based'])
            except ValueError as error:
                if args.holes == 'require' or args.hole_diameter_mm is not None:
                    raise
                hole_status = f'cylinder reconstruction skipped: {error}'
            else:
                final_shape = recovery.shape
                holes = recovery.reports()
                hole_status = 'verified analytic round voids' if engine == 'csg' else 'verified analytic cylinders'

        gate = delivery_gate(analysis, recovered_triangles, delivery, review)

        staged = temporary / 'verified.step'
        writer = STEPControl_Writer()
        if not Interface_Static.SetCVal_s('write.step.schema', 'AP214IS'):
            raise ValueError('Could not select STEP AP214')
        if not Interface_Static.SetCVal_s('write.step.unit', 'MM'):
            raise ValueError('Could not select millimetres for STEP output')
        if writer.Transfer(final_shape, STEPControl_AsIs) != IFSelect_RetDone:
            raise ValueError('STEP shape transfer failed')
        if writer.Write(str(staged)) != IFSelect_RetDone:
            raise ValueError('STEP file write failed')
        reread = read(staged)
        if holes:
            final_metrics = recovery.verify_world(reread)
        else:
            final_metrics = measurements(reread)
            check_measurements(final_metrics, expected)
            if final_metrics['faces'] != merged_metrics['faces']:
                raise ValueError('Merged face count changed during STEP round trip')
        distances = None
        if not skip_deviation:
            spacing = getattr(args, 'sample_spacing_mm', None)
            if spacing is None:
                spacing = float(np.linalg.norm(np.ptp(mesh.vertices, axis=0))/12)
            distances = deviation(mesh, reread, spacing, getattr(args, 'max_samples', 50000),
                                  min(maximum_deviation/4, spacing/4), maximum_deviation)
            maximum = max(distances[key]['max_mm'] for key in ('mesh_to_cad', 'cad_to_mesh'))
            if maximum > maximum_deviation:
                raise ValueError(f'Sampled surface deviation {maximum:g} mm exceeds {maximum_deviation:g} mm; no output published')
        gate.update(max_allowed_sampled_deviation_mm=maximum_deviation,
                    sampled_deviation_verified=distances is not None,
                    circularity_policy=policy, hole_engine=engine)
        report = {
            'input': str(source), 'output': str(destination),
            'input_units': args.units, 'output_units': 'mm', 'step_schema': 'AP214',
            'mesh': expected, 'faceted_solid': original, 'merged_solid': merged_metrics,
            'round_trip': final_metrics, 'hole_status': hole_status,
            'surface_analysis': analysis, 'delivery_gate': gate, 'sampled_deviation': distances,
            'feature_graph': getattr(recovery, 'feature_graph', None),
            'holes': [{key: value for key, value in hole.items() if key != 'original_rim_vertices'} for hole in holes],
            'step_sha256': hashlib.sha256(staged.read_bytes()).hexdigest(),
        }
        publish(staged, destination, report_path, report, source)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('input', type=Path)
    parser.add_argument('output', type=Path)
    parser.add_argument('--units', choices=tuple(UNIT_IN_MM), default='mm', help='units of STL coordinates')
    parser.add_argument('--holes', choices=('auto', 'require', 'keep'), default='auto')
    parser.add_argument('--delivery', choices=('smooth', 'faceted'), default='smooth',
                        help='smooth blocks unresolved transition hypotheses; faceted is explicit opt-in')
    parser.add_argument('--hole-engine', choices=('walls', 'paired', 'csg'), default='walls')
    parser.add_argument('--round-policy', choices=('review', 'infer'), default='review',
                        help='infer permits the reviewed assumption that polygonal bands represent round surfaces')
    parser.add_argument('--surface-review', type=Path, help='source-bound region interpretation manifest required for smooth delivery')
    parser.add_argument('--fit-tolerance-mm', type=float, default=1e-4)
    parser.add_argument('--max-deviation-mm', type=float, default=.05)
    parser.add_argument('--sample-spacing-mm', type=float)
    parser.add_argument('--max-samples', type=int, default=50000)
    parser.add_argument('--skip-deviation', action='store_true', help='intermediate/explicit faceted geometry only')
    parser.add_argument('--hole-diameter-mm', type=float, help='uniform cylindrical diameter assertion; omit for conical/stepped scenes')
    parser.add_argument('--ocp-path', type=Path, help='directory containing locally installed OCP dependencies')
    parser.add_argument('--report', type=Path, help='optional geometry verification JSON output')
    args = parser.parse_args()
    diameter = args.hole_diameter_mm
    if diameter is not None and (not math.isfinite(diameter) or diameter <= 0 or args.holes == 'keep'):
        parser.error('--hole-diameter-mm needs a positive finite value and hole reconstruction enabled')
    try:
        result = convert(args)
    except (OSError, ImportError, ValueError, RuntimeError) as error:
        parser.exit(1, f'STL conversion failed: {error}\n')
    print(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False))


if __name__ == '__main__':
    main()
