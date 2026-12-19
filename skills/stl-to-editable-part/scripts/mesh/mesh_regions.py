"""Mesh-native cylinder hypotheses and boundary evidence (not design intent).

The detector preserves triangle provenance and works in arbitrary local axes.
The wall engine rebuilds complete cylindrical bands with two planar loops;
reviewed partial cylinders and coaxial cones can use a separate CSG engine.
Other smooth-looking transitions remain unresolved; detection is not a surface
reconstruction or a proof that a regular polygon was intended to be a circle.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
import argparse
import hashlib
import json
import math
from pathlib import Path

import numpy as np
from faceted_step import parse_triangles, check_vertex_links


def basis(axis):
    axis = np.asarray(axis, dtype=float)
    axis = axis / np.linalg.norm(axis)
    u = np.eye(3)[np.argmin(abs(axis))].copy()
    u -= axis * (u @ axis)
    u /= np.linalg.norm(u)
    return u, np.cross(axis, u)


@dataclass
class Mesh:
    vertices: np.ndarray
    triangles: np.ndarray
    normals: np.ndarray
    areas: np.ndarray
    neighbors: list
    edges: dict
    source_sha256: str

    @property
    def corners(self):
        return self.vertices[self.triangles]


def load_mesh(path, scale=1.):
    if not math.isfinite(scale) or scale <= 0:
        raise ValueError('Scale must be positive and finite')
    data = Path(path).read_bytes()
    count = int.from_bytes(data[80:84], "little")
    if count and len(data) == 84+50*count:
        # Decode the binary records directly, without millions of Python tuples.
        dtype = np.dtype([("normal", "<f4", 3), ("vertices", "<f4", (3,3)), ("attr", "<u2")])
        raw = np.frombuffer(data, dtype=dtype, count=count, offset=84)["vertices"].astype(float)
        raw *= scale
    else:
        raw = np.asarray(list(parse_triangles(data)), dtype=float) * scale
    if raw.size == 0 or not np.isfinite(raw).all():
        raise ValueError('Empty or nonfinite mesh')
    np.round(raw, 8, out=raw)
    # Diagnose bad facets in source order before allocating adjacency and sorting.
    bad_count, examples = 0, []
    for start in range(0, len(raw), 65536):
        chunk = raw[start:start+65536]
        vectors = np.cross(chunk[:, 1]-chunk[:, 0], chunk[:, 2]-chunk[:, 0])
        bad = np.flatnonzero(np.linalg.norm(vectors, axis=1) <= 1e-14)
        bad_count += len(bad)
        examples.extend((bad[:10-len(examples)]+start).tolist())
    if bad_count:
        raise ValueError(f"Degenerate triangle after numerical-noise weld: {bad_count} total, "
                         f"first zero-based triangle IDs {examples}")
    vertices, ids = np.unique(raw.reshape(-1, 3), axis=0, return_inverse=True)
    del raw, chunk, vectors
    triangles = ids.reshape(-1, 3)
    corners = vertices[triangles]
    local = corners - vertices[0]
    volume = np.einsum('ij,ij->i', local[:, 0], np.cross(local[:, 1], local[:, 2])).sum()/6
    if not np.isfinite(volume) or abs(volume) < 1e-18:
        raise ValueError('Mesh has zero or nonfinite signed volume')
    if volume < 0:
        triangles = triangles[:, [0, 2, 1]]
        corners = vertices[triangles]
    cross = np.cross(corners[:, 1]-corners[:, 0], corners[:, 2]-corners[:, 0])
    lengths = np.linalg.norm(cross, axis=1)
    if np.any(lengths <= 1e-14):
        raise ValueError('Degenerate triangle after numerical-noise weld')
    edges = defaultdict(list)
    for index, tri in enumerate(triangles):
        for a, b in zip(tri, np.roll(tri, -1)):
            edges[tuple(sorted((int(a), int(b))))].append((index, int(a), int(b)))
    if any(len(owners) != 2 or owners[0][1:] != owners[1][1:][::-1] for owners in edges.values()):
        raise ValueError('Mesh must be closed, manifold and consistently oriented')
    check_vertex_links(triangles)
    neighbors = [set() for _ in triangles]
    for owners in edges.values():
        a, b = owners[0][0], owners[1][0]
        neighbors[a].add(b)
        neighbors[b].add(a)
    if len(next(components(set(range(len(triangles))), neighbors))) != len(triangles):
        raise ValueError('One connected shell is required; split independent shells first')
    return Mesh(vertices, triangles, cross/lengths[:, None], lengths/2, neighbors,
                dict(edges), hashlib.sha256(data).hexdigest())


def components(selected, adjacency):
    selected = set(selected)
    while selected:
        first = selected.pop()
        found, pending = {first}, [first]
        while pending:
            extra = adjacency[pending.pop()] & selected
            selected.difference_update(extra)
            found.update(extra)
            pending.extend(extra)
        yield found


def circle(points):
    center = points.mean(axis=0)
    p = points-center
    coeff, _, rank, _ = np.linalg.lstsq(np.column_stack((2*p, np.ones(len(p)))),
                                        np.einsum('ij,ij->i', p, p), rcond=None)
    square = coeff[-1] + coeff[:2] @ coeff[:2]
    if rank != 3 or square <= 0 or not np.isfinite(square):
        return None
    return center+coeff[:2], math.sqrt(square)


def refine_cylinder(points, axis):
    """Geometric least squares over a whole patch, not its noisy seed planes."""
    axis = np.asarray(axis).copy()
    origin = points.mean(axis=0)
    u, v = basis(axis)
    fitted = circle(np.column_stack(((points-origin) @ u, (points-origin) @ v)))
    if fitted is None:
        return None
    center2, radius = fitted
    center = origin+u*center2[0]+v*center2[1]
    for _ in range(8):
        u, v = basis(axis)
        q = points-center
        t = q @ axis
        radial = q-t[:, None]*axis
        lengths = np.linalg.norm(radial, axis=1)
        if min(lengths) <= 0:
            return None
        normals = radial/lengths[:, None]
        nu, nv = normals @ u, normals @ v
        jacobian = np.column_stack((-nu, -nv, -t*nu, -t*nv, -np.ones(len(points))))
        step, _, rank, _ = np.linalg.lstsq(jacobian, radius-lengths, rcond=None)
        if rank < 5 or not np.isfinite(step).all() or np.linalg.norm(step[2:4]) > .2:
            return None
        center += u*step[0]+v*step[1]
        axis += u*step[2]+v*step[3]
        axis /= np.linalg.norm(axis)
        center += axis*((origin-center) @ axis)
        radius += step[4]
        if radius <= 0:
            return None
        if max(abs(step)) < 1e-10:
            break
    if axis[np.argmax(abs(axis))] < 0:
        axis = -axis
    return axis, center, float(radius)


def boundary_loops(mesh, region, tolerance):
    links = defaultdict(set)
    for (a, b), owners in mesh.edges.items():
        if sum(owner[0] in region for owner in owners) == 1:
            links[a].add(b)
            links[b].add(a)
    if not links or any(len(n) != 2 for n in links.values()):
        return [], 'Boundary is open, branched or intersecting'
    unseen, loops = set(links), []
    while unseen:
        first = min(unseen)
        chain, previous, current = [first], None, first
        while True:
            following = min(links[current] - ({previous} if previous is not None else set()))
            if following == first:
                break
            if following in chain:
                return [], 'Boundary cycle is ambiguous'
            chain.append(following)
            previous, current = current, following
        unseen.difference_update(chain)
        p = mesh.vertices[chain]
        origin = p.mean(axis=0)
        _, singular, vh = np.linalg.svd(p-origin, full_matrices=False)
        normal = vh[-1]
        residual = float(max(abs((p-origin) @ normal)))
        if len(chain) < 12 or len(singular) < 3 or singular[1] < tolerance or residual > tolerance:
            return [], 'Boundary needs >=12 samples and a reliable planar support'
        loops.append({'vertex_indices': list(map(int, chain)), 'origin_mm': origin.tolist(),
                      'normal': normal.tolist(), 'max_planarity_error_mm': residual})
    return loops, None


def analyze(mesh, tolerance=1e-4):
    if not math.isfinite(tolerance) or tolerance <= 0:
        raise ValueError('Fit tolerance must be positive and finite')
    origin = mesh.vertices.mean(axis=0)
    local = mesh.vertices-origin
    seeds, transitions = {}, set()
    smooth_neighbors = [set() for _ in mesh.triangles]
    for (a, b), owners in sorted(mesh.edges.items()):
        left, right = owners[0][0], owners[1][0]
        cross = np.cross(mesh.normals[left], mesh.normals[right])
        turn = np.linalg.norm(cross)
        dot = mesh.normals[left] @ mesh.normals[right]
        if dot > 1-1e-10:
            smooth_neighbors[left].add(right)
            smooth_neighbors[right].add(left)
        if dot < math.cos(math.radians(35)) or turn < 1e-7:
            continue
        transitions.update((left, right))
        axis = cross/turn
        if axis[np.argmax(abs(axis))] < 0:
            axis = -axis
        u, v = basis(axis)
        uv = np.column_stack((local @ u, local @ v))
        points = uv[np.unique(mesh.triangles[[left, right]])]
        result = circle(points)
        if result is None:
            continue
        center, radius = result
        if radius <= 10*tolerance or radius > 10*np.ptp(local, axis=0).max():
            continue
        key = tuple(np.r_[np.round(axis, 5), np.round(center/(10*tolerance)),
                          round(radius/(10*tolerance))])
        if key not in seeds:
            seeds[key] = (axis, u, v, center, radius, set())
        seeds[key][-1].update((left, right))
    # Include the rest of every planar facet attached to a small turning edge.
    pending = list(transitions)
    while pending:
        extra = smooth_neighbors[pending.pop()] - transitions
        transitions.update(extra)
        pending.extend(extra)
    candidates, accepted = [], []
    for axis, u, v, center, radius, support in sorted(seeds.values(), key=lambda x: -len(x[-1])):
        uv = np.column_stack((local @ u, local @ v))
        errors = abs(np.linalg.norm(uv-center, axis=1)-radius)
        radial = mesh.corners.mean(axis=1)-origin-(u*center[0]+v*center[1])
        radial -= (radial @ axis)[:, None]*axis
        dot = np.einsum('ij,ij->i', radial, mesh.normals)
        selected = np.flatnonzero(np.all(errors[mesh.triangles] <= 3*tolerance, axis=1)
            & (abs(mesh.normals @ axis) < .01)
            & (abs(dot) > .94*np.linalg.norm(radial, axis=1)))
        for region in components(selected, mesh.neighbors):
            u, v = basis(axis)
            uv = np.column_stack((local @ u, local @ v))
            if len(region & support) < 2 or any(region <= old for old in accepted):
                continue
            # A local seed is ill-conditioned on fine facets. Refit its connected
            # support before growing it to the full band, using original vertices.
            for _ in range(4):
                ids = np.unique(mesh.triangles[sorted(region)])
                refined = circle(uv[ids])
                if refined is None:
                    break
                fitted, r = refined
                error = abs(np.linalg.norm(uv-fitted, axis=1)-r)
                grown = np.flatnonzero(np.all(error[mesh.triangles] <= 2*tolerance, axis=1)
                                       & (abs(mesh.normals @ axis) < .01))
                pieces = [p for p in components(grown, mesh.neighbors) if p & region]
                if len(pieces) != 1 or pieces[0] == region:
                    break
                region = pieces[0]
            ids = np.unique(mesh.triangles[sorted(region)])
            refined = refine_cylinder(mesh.vertices[ids], axis)
            if refined is None:
                continue
            fitted_axis, fitted_location, _ = refined
            u, v = basis(fitted_axis)
            uv = np.column_stack((local @ u, local @ v))
            result = circle(uv[ids])
            if result is None:
                continue
            fitted, r = result
            residual = float(max(abs(np.linalg.norm(uv[ids]-fitted, axis=1)-r)))
            angles = np.sort(np.arctan2(*(uv[ids]-fitted)[:, ::-1].T))
            gap = float(max(np.diff(np.r_[angles, angles[0]+2*math.pi])))
            if residual > tolerance or len(region) < 6:
                continue
            loops, reason = boundary_loops(mesh, region, tolerance)
            if len(loops) != 2:
                reason = reason or 'A cylindrical band must have exactly two boundary loops'
            if gap > math.pi/3:
                reason = 'Incomplete circumference; partial rounds need separate reconstruction'
            location = fitted_location
            axial = (mesh.vertices[ids]-location) @ fitted_axis
            inward = float(np.average(dot[sorted(region)], weights=mesh.areas[sorted(region)])) < 0
            if not inward:
                reason = 'External cylindrical band; hole recovery does not rebuild outer rounds'
            record = {'id': len(candidates), 'surface': 'cylinder_hypothesis',
                'axis_direction': fitted_axis.tolist(), 'axis_point_mm': location.tolist(),
                'radius_mm': float(r), 'axial_range_mm': [float(min(axial)), float(max(axial))],
                'max_vertex_residual_mm': residual, 'maximum_angular_gap_deg': math.degrees(gap),
                'side': 'internal' if inward else 'external', 'boundary_loops': loops,
                'source_triangle_indices_zero_based': sorted(map(int, region)),
                'rebuildable': reason is None, 'reason': reason,
                'interpretation': 'Circularity is inferred, not recovered design history'}
            candidates.append(record)
            accepted.append(region)
    # Prefer larger supports; keep disjoint provenance instead of overlapping claims.
    keep, owned = [], set()
    for record in sorted(candidates, key=lambda x: -len(x['source_triangle_indices_zero_based'])):
        ids = set(record['source_triangle_indices_zero_based'])
        if ids & owned:
            continue
        owned.update(ids)
        record['id'] = len(keep)
        keep.append(record)
    planar_regions = []
    for region in components(set(range(len(mesh.triangles))), smooth_neighbors):
        ids = np.unique(mesh.triangles[sorted(region)])
        points = mesh.vertices[ids]
        origin = points.mean(axis=0)
        normal = mesh.normals[min(region)]
        residual = float(max(abs((points-origin) @ normal)))
        planar_regions.append({'id': len(planar_regions), 'normal': normal.tolist(),
            'origin_mm': origin.tolist(), 'max_planarity_error_mm': residual,
            'area_mm2': float(sum(mesh.areas[sorted(region)])),
            'source_triangle_indices_zero_based': sorted(map(int, region))})
    from cone_regions import detect_cones
    cones = detect_cones(mesh, keep, tolerance)
    report = {'schema_version': 2, 'source_sha256': mesh.source_sha256,
        'algorithm_sha256': hashlib.sha256(Path(__file__).read_bytes()+Path(__file__).with_name('cone_regions.py').read_bytes()+np.__version__.encode()).hexdigest(),
        'triangle_count': len(mesh.triangles), 'fit_tolerance_mm': tolerance,
        'candidate_cylinders': keep, 'candidate_cones': cones, 'planar_regions': planar_regions,
        'smooth_transition_triangle_indices_zero_based': sorted(map(int, transitions)),
        'limitations': ['35-degree transition heuristic is not proof of design intent',
                       'Cones need a coaxial cylindrical seed; sphere/torus/freeform detection is not implemented',
                       'Wall engine needs full planar loops; intersecting patches need the reviewed CSG route']}
    report['analysis_sha256'] = hashlib.sha256(json.dumps(report, sort_keys=True,
        separators=(',', ':'), allow_nan=False).encode()).hexdigest()
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('input', type=Path)
    parser.add_argument('--units', choices=('mm', 'cm', 'm', 'in', 'ft'), default='mm')
    parser.add_argument('--fit-tolerance-mm', type=float, default=1e-4)
    parser.add_argument('--report', type=Path, required=True)
    parser.add_argument('--review-template', type=Path,
                        help='write an empty review manifest; populate only after inspecting region evidence')
    args = parser.parse_args()
    scale = dict(mm=1., cm=10., m=1000., **{'in': 25.4, 'ft': 304.8})[args.units]
    result = analyze(load_mesh(args.input, scale), args.fit_tolerance_mm)
    with args.report.open('x', encoding='utf-8') as stream:
        json.dump(result, stream, ensure_ascii=False, indent=2, allow_nan=False)
    if args.review_template:
        with args.review_template.open('x', encoding='utf-8') as stream:
            json.dump({'schema_version': 1, 'source_sha256': result['source_sha256'],
                       'analysis_sha256': result['analysis_sha256'],
                       'true_planar_region_ids': [], 'round_candidate_ids': [], 'cone_candidate_ids': [],
                       'planar_evidence': {}}, stream, indent=2)
    print(json.dumps({'report': str(args.report), 'candidates': len(result['candidate_cylinders'])}))


if __name__ == '__main__':
    main()
