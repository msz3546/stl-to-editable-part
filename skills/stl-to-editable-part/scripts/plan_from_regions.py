"""Generate checked native extrusion plans for axis-aligned boxes and round bores.

Only a verified CSG report is accepted. Unsupported profiles, conical features and
undercuts refuse a ready plan instead of emitting an incomplete editable model.
"""
from pathlib import Path
import argparse
import hashlib
import json
import math
import sys

sys.path.insert(0, str(Path(__file__).with_name('mesh')))
import numpy as np
from step_core import read
from convert_part import check_smooth_samples


def make_plan(graph, baseline, difference_tolerance=1e-4):
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox, BRepPrimAPI_MakeCylinder
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
    from OCP.BRepGProp import BRepGProp
    from OCP.GProp import GProp_GProps
    from OCP.gp import gp_Pnt, gp_Ax2, gp_Dir
    if not math.isfinite(difference_tolerance) or difference_tolerance <= 0:
        raise ValueError('Plan simulation tolerance must be positive and finite')
    if not isinstance(graph, dict) or graph.get('base', {}).get('type') != 'convex_planar_envelope':
        raise ValueError('A verified convex-envelope feature graph is required')
    bounds = np.asarray(graph['base']['bounds_mm'], dtype=float)
    if bounds.shape != (3, 2) or not np.isfinite(bounds).all() or np.any(bounds[:, 1] <= bounds[:, 0]):
        raise ValueError('Invalid feature-graph bounds')
    planes = graph['base']['planes']
    for p in planes:
        n = np.asarray(p['normal'])
        axis = int(np.argmax(abs(n)))
        if abs(n[axis]) < 1-1e-8 or np.linalg.norm(np.delete(n, axis)) > 1e-7:
            raise ValueError('Native auto plan currently needs an axis-aligned box envelope')
    if len(planes) != 6:
        raise ValueError('Native auto plan needs six box support planes')
    if any(h['surface'] != 'cylinder' for h in graph['void_features']):
        raise ValueError('Conical/revolved SW feature plans are not implemented; STEP may still be valid')
    x0, x1 = bounds[0]
    y0, y1 = bounds[1]
    z0, z1 = bounds[2]
    features = [{'name': 'Base', 'axis': 2, 'low': float(z0), 'high': float(z1), 'cut': False,
                 'polygons': [[[float(x0), float(y0), 0.], [float(x1), float(y0), 0.],
                               [float(x1), float(y1), 0.], [float(x0), float(y1), 0.]]]}]
    body = BRepPrimAPI_MakeBox(gp_Pnt(*bounds[:, 0]), gp_Pnt(*bounds[:, 1])).Shape()
    ordered = sorted(graph['void_features'], key=lambda h: -h['radius'])
    for index, h in enumerate(ordered):
        direction = np.asarray(h['axis_direction'], dtype=float)
        if direction.shape != (3,) or abs(np.linalg.norm(direction)-1) > 1e-8 or not np.isfinite(direction).all():
            raise ValueError('Expected a finite unit hole axis')
        axis = int(np.argmax(abs(direction)))
        if abs(direction[axis]) < 1-1e-8 or np.linalg.norm(np.delete(direction, axis)) > 1e-7:
            ends = h['open_ends']
            if not any(ends):
                raise ValueError('Oblique segment must have an exterior opening')
            # Start beyond the entire blank, so the elliptical rim is cut by
            # the existing solid. The closed end stays on the measured plane.
            travel = direction if ends[0] else -direction
            origin = np.asarray(h['axis_point_mm'], dtype=float)
            center = bounds.mean(axis=1)
            span = float(np.linalg.norm(bounds[:, 1]-bounds[:, 0]))
            start = origin + travel*(float((center-origin) @ travel)-span)
            stop = np.asarray(h['end_mm'] if ends[0] else h['start_mm'])
            length = 2*span if all(ends) else float((stop-start) @ travel)
            if not np.isfinite(start).all() or not math.isfinite(length) or length <= 0 or not 0 < h['radius'] < span:
                raise ValueError('Invalid oblique cut parameters')
            features.append({'name': 'Oblique_'+str(index+1), 'kind': 'oblique_cut', 'cut': True,
                'start_mm': start.tolist(), 'normal': travel.tolist(), 'radius_mm': h['radius'],
                'length_mm': length, 'end_condition': 'through_all' if all(ends) else 'blind'})
            tool = BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(*start), gp_Dir(*travel)), h['radius'], length).Shape()
            body = BRepAlgoAPI_Cut(body, tool).Shape()
            continue
        points = np.asarray([h['start_mm'], h['end_mm']])
        low, high = float(min(points[:, axis])), float(max(points[:, axis]))
        line = np.asarray(h['axis_point_mm']).copy()
        ends = list(h['open_ends'])
        if direction[axis] < 0:
            ends.reverse()
        if all(ends):
            face, sign, mode = 'min', 1, 'through_all'
        elif any(ends):
            face, sign, mode = ('min', 1, 'blind') if ends[0] else ('max', -1, 'blind')
        else:
            # A lower counterbore segment may be cut from the same exterior
            # datum through an already larger void. Geometric simulation below
            # rejects an undercut or an inappropriate extension through material.
            peers = [p for p in ordered if abs(np.dot(p['axis_direction'], direction)) > 1-1e-8
                and np.linalg.norm(np.cross(np.asarray(p['axis_point_mm'])-line, direction)) < 1e-5
                and p['radius'] >= h['radius']-1e-6 and any(p['open_ends'])]
            if not peers:
                raise ValueError('Internal branch has no supported exterior-face native cut')
            peer = peers[0]
            face, sign, mode = ('min', 1, 'blind') if peer['open_ends'][0] else ('max', -1, 'blind')
        start = float(bounds[axis, 0 if face == 'min' else 1])
        stop = high if sign > 0 else low
        depth = abs(stop-start)
        if not math.isfinite(depth) or depth <= 0:
            raise ValueError('Invalid inferred hole depth')
        circle = line.tolist()+[float(h['radius'])]
        circle[axis] = 0.
        feature = {'name': 'Hole_'+str(index+1), 'axis': axis, 'low': min(start, stop),
            'high': max(start, stop), 'cut': True, 'circles': [circle],
            'from_face': face, 'direction': sign, 'end_condition': mode}
        features.append(feature)
        line[axis] = start
        normal = np.zeros(3)
        normal[axis] = sign
        length = depth if mode == 'blind' else float(bounds[axis, 1]-bounds[axis, 0])+1.
        tool = BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(*line), gp_Dir(*normal)), h['radius'], length).Shape()
        body = BRepAlgoAPI_Cut(body, tool).Shape()
    differences = []
    for a, b in ((body, baseline), (baseline, body)):
        operation = BRepAlgoAPI_Cut(a, b)
        operation.SetFuzzyValue(1e-6)
        operation.Build()
        if not operation.IsDone():
            raise ValueError('Native plan geometry simulation failed')
        properties = GProp_GProps()
        BRepGProp.VolumeProperties_s(operation.Shape(), properties, 1e-10, True, False)
        value = abs(properties.Mass())
        if not math.isfinite(value) or value > difference_tolerance:
            raise ValueError('Native plan would change source geometry (undercut/unsupported dependency)')
        differences.append(value)
    return {'features': features, 'source_sha256': graph['source_sha256'],
        'analysis_sha256': graph['analysis_sha256'], 'plan_route': 'box with principal or angled round cuts'}, {
        'ocp_simulation_difference_mm3': differences, 'difference_tolerance_mm3': difference_tolerance,
        'native_sw_validation': 'required; OCP simulation is not SW execution',
        'verification_boolean_fuzzy_mm': 1e-6,
        'feature_count': len(features), 'driving_intent': 'face-attached principal cuts or angled datum cuts'}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('report', type=Path)
    parser.add_argument('--baseline', type=Path, required=True)
    parser.add_argument('--plan-out', type=Path, required=True)
    parser.add_argument('--evidence-out', type=Path, required=True)
    args = parser.parse_args()
    if args.plan_out.exists() or args.evidence_out.exists():
        raise FileExistsError('Plan/evidence output already exists')
    report = json.loads(args.report.read_text(encoding='utf-8-sig'))
    if (report.get('step_sha256') != hashlib.sha256(args.baseline.read_bytes()).hexdigest()
        or report.get('delivery_gate', {}).get('mode') != 'smooth'
        or report['delivery_gate'].get('unresolved_triangle_count') != 0
        or report['delivery_gate'].get('sampled_deviation_verified') is not True):
        raise ValueError('A verified smooth baseline and matching report are required')
    try:
        check_smooth_samples(report)
        graph, analysis = report.get('feature_graph'), report.get('surface_analysis')
        if (not isinstance(graph, dict) or not isinstance(analysis, dict)
                or not graph.get('source_sha256') or not graph.get('analysis_sha256')
                or graph['source_sha256'] != report.get('mesh', {}).get('source_sha256')
                or graph['source_sha256'] != analysis.get('source_sha256')
                or graph['analysis_sha256'] != analysis.get('analysis_sha256')):
            raise ValueError('Feature graph does not match the source and analysis')
        plan, evidence = make_plan(report.get('feature_graph'), read(args.baseline))
    except ValueError as error:
        with args.evidence_out.open('x', encoding='utf-8') as stream:
            json.dump({'ready': False, 'reason': str(error)}, stream, indent=2)
        raise
    plan['baseline_sha256'] = report['step_sha256']
    with args.plan_out.open('x', encoding='utf-8') as stream:
        json.dump(plan, stream, ensure_ascii=False, indent=2, allow_nan=False)
    with args.evidence_out.open('x', encoding='utf-8') as stream:
        json.dump(dict(evidence, ready=True, baseline_sha256=report['step_sha256'],
                       plan_sha256=hashlib.sha256(args.plan_out.read_bytes()).hexdigest()), stream, indent=2)
    print(json.dumps({'plan': str(args.plan_out), 'evidence': str(args.evidence_out)}))


if __name__ == '__main__':
    main()
