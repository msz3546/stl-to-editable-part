"""Bidirectional sampled boundary distances; never a certified Hausdorff bound."""
from __future__ import annotations
import json
import math
from pathlib import Path
import numpy as np


def barycentric_samples(corners, spacing, remaining):
    longest = max(np.linalg.norm(corners[i]-corners[(i+1) % 3]) for i in range(3))
    n = max(1, int(math.ceil(longest/spacing)))
    required = (n+1)*(n+2)//2+4
    if required > remaining:
        raise ValueError('Surface sampling budget exceeded; no verification was completed. '
                         'Increase --max-samples or explicitly choose a coarser --sample-spacing-mm')
    weights = [[i/n, j/n, 1-(i+j)/n] for i in range(n+1) for j in range(n+1-i)]
    weights += [[1/3]*3, [.5, .5, 0], [.5, 0, .5], [0, .5, .5]]
    return np.asarray(weights)


def point_triangle_distances(point, triangles):
    a, b, c = triangles[:, 0], triangles[:, 1], triangles[:, 2]
    ab, ac, ap = b-a, c-a, point-a
    normal = np.cross(ab, ac)
    square = np.einsum('ij,ij->i', normal, normal)
    if np.any(square <= 0):
        raise ValueError('Degenerate triangle in distance reference')
    height = np.einsum('ij,ij->i', ap, normal)
    projected = point-height[:, None]*normal/square[:, None]
    v = projected-a
    u = np.einsum('ij,ij->i', np.cross(v, ac), normal)/square
    w = np.einsum('ij,ij->i', np.cross(ab, v), normal)/square
    inside = (u >= 0) & (w >= 0) & (u+w <= 1)
    distance = np.full(len(triangles), np.inf)
    distance[inside] = height[inside]**2/square[inside]
    for start, end in ((a, b), (b, c), (c, a)):
        edge = end-start
        parameter = np.clip(np.einsum('ij,ij->i', point-start, edge)/np.einsum('ij,ij->i', edge, edge), 0, 1)
        delta = point-start-parameter[:, None]*edge
        distance = np.minimum(distance, np.einsum('ij,ij->i', delta, delta))
    return np.sqrt(np.maximum(distance, 0))


class MeshDistance:
    def __init__(self, corners):
        self.triangles = np.asarray(corners)
        self.nodes = []
        def build(ids):
            p = self.triangles[ids]
            lo, hi = p.min(axis=(0, 1)), p.max(axis=(0, 1))
            index = len(self.nodes)
            self.nodes.append(None)
            if len(ids) <= 24:
                self.nodes[index] = lo, hi, None, None, ids
            else:
                axis = np.argmax(hi-lo)
                ordered = ids[np.argsort(p.mean(axis=1)[:, axis])]
                middle = len(ids)//2
                left, right = build(ordered[:middle]), build(ordered[middle:])
                self.nodes[index] = lo, hi, left, right, None
            return index
        build(np.arange(len(self.triangles)))

    def distance(self, point):
        return float(self.distances(np.asarray(point)[None, :])[0])

    def distances(self, points):
        """Traverse the triangle tree in bounded batches, pruning each query independently."""
        points = np.asarray(points, dtype=float)
        best = np.full(len(points), np.inf)

        def visit(index, rows):
            lo, hi, left, right, ids = self.nodes[index]
            p = points[rows]
            bound = np.linalg.norm(np.maximum(np.maximum(lo-p, p-hi), 0.), axis=1)
            rows = rows[bound <= best[rows]]
            if not len(rows):
                return
            if ids is not None:
                # One query/triangle pair per row of the existing distance kernel.
                triangles = np.tile(self.triangles[ids], (len(rows), 1, 1))
                d = point_triangle_distances(np.repeat(points[rows], len(ids), axis=0), triangles)
                best[rows] = np.minimum(best[rows], d.reshape(len(rows), len(ids)).min(axis=1))
                return
            # A nearby child first gives a useful bound for the other child.
            center = points[rows].mean(axis=0)
            def cost(child):
                a, b = self.nodes[child][:2]
                return np.linalg.norm(np.maximum(np.maximum(a-center, center-b), 0.))
            for child in sorted((left, right), key=cost):
                visit(child, rows)

        for start in range(0, len(points), 512):
            visit(0, np.arange(start, min(start+512, len(points))))
        return best


def statistics(distances, points):
    d = np.asarray(distances)
    if not len(d) or not np.isfinite(d).all():
        raise ValueError('Distance verification produced empty or nonfinite results')
    worst = int(np.argmax(d))
    return {'sample_count': len(d), 'max_mm': float(max(d)), 'p95_mm': float(np.percentile(d, 95)),
            'rms_mm': float(np.sqrt(np.mean(d*d))), 'worst_sample_mm': points[worst].tolist()}


def deviation(mesh, shape, spacing, max_samples=50000, tessellation_mm=.01, max_allowed_mm=None):
    if any(not math.isfinite(v) or v <= 0 for v in (spacing, tessellation_mm)):
        raise ValueError('Sampling spacing and tessellation deflection must be positive and finite')
    if type(max_samples) is not int or max_samples < 10:
        raise ValueError('Sampling budget must be an integer >=10')
    from OCP.BRep import BRep_Tool
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeVertex
    from OCP.BRepExtrema import BRepExtrema_DistShapeShape
    from OCP.BRepMesh import BRepMesh_IncrementalMesh
    from OCP.BRepClass import BRepClass_FaceClassifier
    from OCP.TopAbs import TopAbs_FACE, TopAbs_SHELL, TopAbs_IN, TopAbs_ON
    from OCP.TopLoc import TopLoc_Location
    from OCP.TopoDS import TopoDS
    from OCP.gp import gp_Pnt, gp_Pnt2d
    from step_core import subshapes
    points = []
    for corners in mesh.corners:
        weights = barycentric_samples(corners, spacing, max_samples-len(points))
        points.extend(weights @ corners)
    source_points = np.asarray(points)
    shells = subshapes(shape, TopAbs_SHELL)
    if len(shells) != 1:
        raise ValueError('Deviation requires one closed boundary shell')
    # Shared vertices and midpoints are frequent. Reuse only exactly equal
    # coordinates and restore their original weights for all reported statistics.
    unique_source, source_ids = np.unique(source_points, axis=0, return_inverse=True)
    forward = np.empty(len(unique_source))
    query = BRepExtrema_DistShapeShape()
    query.LoadS2(shells[0])
    for i, point in enumerate(unique_source):
        query.LoadS1(BRepBuilderAPI_MakeVertex(gp_Pnt(*point)).Vertex())
        query.Perform()
        if not query.IsDone() or query.NbSolution() < 1:
            raise ValueError('Mesh-to-CAD boundary distance failed')
        forward[i] = query.Value()
    forward = forward[source_ids.reshape(-1)]
    if max_allowed_mm is not None and max(forward) > max_allowed_mm:
        raise ValueError(f'Sampled surface deviation {max(forward):g} mm exceeds {max_allowed_mm:g} mm; no output published')
    mesher = BRepMesh_IncrementalMesh(shape, tessellation_mm, False, .15, False)
    if not mesher.IsDone():
        raise ValueError('CAD tessellation failed during sampling')
    target_points = []
    interior_counts = []
    for face_index, item in enumerate(subshapes(shape, TopAbs_FACE)):
        interior = 0
        face = TopoDS.Face_s(item)
        location = TopLoc_Location()
        triangles = BRep_Tool.Triangulation_s(face, location)
        if triangles is None or not triangles.HasUVNodes():
            raise ValueError('CAD face has no UV triangulation for exact-surface sampling')
        surface = BRepAdaptor_Surface(face)
        for i in range(1, triangles.NbTriangles()+1):
            ids = triangles.Triangle(i).Get()
            corners = np.asarray([triangles.Node(j).Transformed(location.Transformation()).Coord() for j in ids])
            uv = np.asarray([triangles.UVNode(j).Coord() for j in ids])
            weights = barycentric_samples(corners, spacing, max_samples-len(target_points))
            for u, v in weights @ uv:
                state = BRepClass_FaceClassifier(face, gp_Pnt2d(float(u), float(v)), 1e-7).State()
                if state in (TopAbs_IN, TopAbs_ON):
                    if state == TopAbs_IN:
                        interior += 1
                    # Evaluate the actual surface, not the interior of a CAD tessellation triangle.
                    target_points.append(surface.Value(float(u), float(v)).Coord())
        if not interior:
            raise ValueError(f'No interior CAD samples on face {face_index}; refine sampling before delivery')
        interior_counts.append(interior)
    target_points = np.asarray(target_points)
    reference = MeshDistance(mesh.corners)
    unique_target, target_ids = np.unique(target_points, axis=0, return_inverse=True)
    reverse = reference.distances(unique_target)[target_ids.reshape(-1)]
    if max_allowed_mm is not None and max(reverse) > max_allowed_mm:
        raise ValueError(f'Reverse sampled surface deviation {max(reverse):g} mm exceeds {max_allowed_mm:g} mm; no output published')
    return {'method': 'deterministic bidirectional sampled boundary distances',
            'certified_hausdorff_bound': False, 'sample_spacing_mm': spacing,
            'max_samples_per_direction': max_samples, 'cad_tessellation_deflection_mm': tessellation_mm,
            'triangle_interiors_and_edge_midpoints_sampled': True,
            'cad_samples_evaluated_on_exact_surfaces': True,
            'cad_face_interior_sample_counts': interior_counts,
            'unique_mesh_queries': len(unique_source), 'unique_cad_queries': len(unique_target),
            'mesh_to_cad': statistics(forward, source_points),
            'cad_to_mesh': statistics(reverse, target_points)}


def load_review(path, analysis):
    if path is None:
        return None
    review = json.loads(Path(path).read_text(encoding='utf-8-sig'))
    if (not isinstance(review, dict) or type(review.get('schema_version')) is not int or review['schema_version'] != 1
        or review.get('source_sha256') != analysis['source_sha256']
        or review.get('analysis_sha256') != analysis['analysis_sha256']):
        raise ValueError('Surface review is stale or does not match this source/analysis')
    for field, catalog in (('true_planar_region_ids', 'planar_regions'), ('round_candidate_ids', 'candidate_cylinders'), ('cone_candidate_ids', 'candidate_cones')):
        if field == 'cone_candidate_ids' and field not in review:
            review[field] = []
        ids = review.get(field)
        if not isinstance(ids, list) or any(type(i) is not int or i < 0 or i >= len(analysis[catalog]) for i in ids) or len(set(ids)) != len(ids):
            raise ValueError(f'Invalid surface review field: {field}')
    evidence = review.get('planar_evidence', {})
    approved = {str(i) for i in review['true_planar_region_ids']}
    if not isinstance(evidence, dict) or any(
            key not in approved or not isinstance(reason, str) or not reason.strip()
            for key, reason in evidence.items()):
        raise ValueError('Invalid planar_evidence: supply nonempty reasons for approved planar region IDs')
    return review


def delivery_gate(analysis, recovered_triangles, delivery, review=None):
    if delivery not in ('smooth', 'faceted'):
        raise ValueError('Delivery must be smooth or explicitly faceted')
    suspicious = set(analysis['smooth_transition_triangle_indices_zero_based'])
    for candidate in analysis['candidate_cylinders'] + analysis.get('candidate_cones', []):
        suspicious.update(candidate['source_triangle_indices_zero_based'])
    resolved = set(recovered_triangles)
    ambiguous_planes = []
    if delivery == 'smooth':
        if review is None:
            raise ValueError('Smooth delivery requires --surface-review with source-bound region evidence; '
                             'small-turn detection alone cannot prove complete smooth reconstruction')
        planar = set()
        for i in review['true_planar_region_ids']:
            region = analysis['planar_regions'][i]
            if region['max_planarity_error_mm'] > analysis['fit_tolerance_mm']:
                raise ValueError('Reviewed planar region is not planar within fit tolerance')
            indices = region['source_triangle_indices_zero_based']
            if not suspicious.isdisjoint(indices):
                ambiguous_planes.append(i)
            planar.update(indices)
        rounds = set()
        for i in review['round_candidate_ids']:
            ids = set(analysis['candidate_cylinders'][i]['source_triangle_indices_zero_based'])
            if ids & planar:
                raise ValueError('Review labels the same region as both a true plane and a round surface')
            if not ids <= resolved:
                raise ValueError('Reviewed round candidate has not been completely reconstructed')
            rounds.update(ids)
        for i in review.get('cone_candidate_ids', []):
            ids = set(analysis['candidate_cones'][i]['source_triangle_indices_zero_based'])
            if ids & planar or ids & rounds:
                raise ValueError('Review assigns conflicting plane/cylinder/cone interpretations')
            if not ids <= resolved:
                raise ValueError('Reviewed cone candidate has not been reconstructed')
            rounds.update(ids)
        if resolved != rounds:
            raise ValueError('Reconstructed triangles do not match the reviewed round and cone regions')
        evidence = review.get('planar_evidence', {})
        missing = [i for i in ambiguous_planes if not isinstance(evidence.get(str(i)), str)
                   or not evidence[str(i)].strip()]
        if missing:
            raise ValueError(f'Smooth delivery blocked: planar_evidence needed for ambiguous planes {missing[:20]}')
        unresolved = sorted(set(range(analysis['triangle_count']))-(planar | rounds))
    else:
        unresolved = sorted(suspicious-resolved)
    report = {'mode': delivery, 'unresolved_triangle_indices_zero_based': unresolved,
              'ambiguous_planar_region_ids': ambiguous_planes,
              'planar_evidence': review.get('planar_evidence', {}) if review and delivery == 'smooth' else {},
              'unresolved_triangle_count': len(unresolved),
              'coverage_basis': 'source-bound reviewed plane/round regions' if review else 'heuristic diagnostic only',
              'smooth_transition_continuity': 'unverified' if unresolved else 'no unresolved smooth-transition hypotheses'}
    if delivery == 'smooth' and unresolved:
        raise ValueError(f'Smooth delivery blocked: {len(unresolved)} source triangles have unresolved '
                         'curve/transition hypotheses. Inspect mesh_regions.py report; '
                         'use --delivery faceted only when faceted output is explicitly wanted')
    return report
