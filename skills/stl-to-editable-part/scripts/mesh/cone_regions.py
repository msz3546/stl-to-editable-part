"""Detect internal conical patches coaxial with a supported cylinder hypothesis."""
import math
import numpy as np


def detect_cones(mesh, cylinders, tolerance):
    from mesh_regions import basis, components
    axes = []
    for cylinder in cylinders:
        if cylinder['maximum_angular_gap_deg'] > 240:
            continue
        axis, origin = np.asarray(cylinder['axis_direction']), np.asarray(cylinder['axis_point_mm'])
        if any(abs(axis @ a) > 1-1e-8 and np.linalg.norm(np.cross(origin-o, a)) < 10*tolerance for a, o, _ in axes):
            continue
        support = set(cylinder['source_triangle_indices_zero_based'])
        for other in cylinders:
            a, o = np.asarray(other['axis_direction']), np.asarray(other['axis_point_mm'])
            if abs(axis @ a) > 1-1e-8 and np.linalg.norm(np.cross(origin-o, a)) < 10*tolerance:
                support.update(other['source_triangle_indices_zero_based'])
        axes.append((axis, origin, support))
    candidates = []
    for axis, origin, support in axes:
        local = mesh.vertices-origin
        t = local @ axis
        radial = local-t[:, None]*axis
        r = np.linalg.norm(radial, axis=1)
        neighbors = set().union(*(mesh.neighbors[i] for i in support))-support
        seeds = {}
        for i in sorted(neighbors):
            ids = mesh.triangles[i]
            if np.ptp(t[ids]) < 10*tolerance:
                continue
            matrix = np.column_stack((t[ids], np.ones(3)))
            values, _, rank, _ = np.linalg.lstsq(matrix, r[ids], rcond=None)
            slope, intercept = values
            if rank != 2 or not .001 < abs(slope) < 100 or max(abs(matrix @ values-r[ids])) > tolerance:
                continue
            key = tuple(np.round(values/max(tolerance, 1e-6)))
            seeds[key] = (values, i)
        for values, seed in seeds.values():
            slope, intercept = values
            selected = np.flatnonzero(np.all(abs(r[mesh.triangles]-(slope*t[mesh.triangles]+intercept)) < 3*tolerance, axis=1))
            for region in components(selected, mesh.neighbors):
                if seed not in region or len(region) < 12:
                    continue
                ids = np.unique(mesh.triangles[sorted(region)])
                fit, _, rank, _ = np.linalg.lstsq(np.column_stack((t[ids], np.ones(len(ids)))), r[ids], rcond=None)
                if rank != 2:
                    continue
                slope, intercept = fit
                residual = float(max(abs(r[ids]-(slope*t[ids]+intercept))))
                if residual > tolerance or np.ptp(t[ids]) < 10*tolerance:
                    continue
                middle = mesh.corners[sorted(region)].mean(axis=1)-origin
                radial_mid = middle-(middle @ axis)[:, None]*axis
                length = np.linalg.norm(radial_mid, axis=1)
                if np.any(length < tolerance):
                    continue
                gradient = radial_mid/length[:, None]-slope*axis
                facing = np.einsum('ij,ij->i', gradient, mesh.normals[sorted(region)])/np.linalg.norm(gradient, axis=1)
                if np.max(facing) > -.9:
                    continue
                angular_ids = ids[r[ids] > 10*tolerance]
                u, v = basis(axis)
                angles = np.sort(np.arctan2(radial[angular_ids] @ v, radial[angular_ids] @ u))
                gap = float(max(np.diff(np.r_[angles, angles[0]+2*math.pi])))
                if gap > math.radians(240):
                    continue
                low, high = float(min(t[ids])), float(max(t[ids]))
                if min(slope*low+intercept, slope*high+intercept) < -tolerance:
                    continue
                candidates.append({'surface': 'cone_hypothesis', 'side': 'internal',
                    'axis_direction': axis.tolist(), 'axis_point_mm': origin.tolist(),
                    'axial_range_mm': [low, high], 'radius_slope': float(slope),
                    'radius_intercept_mm': float(intercept),
                    'end_radii_mm': [max(0., float(slope*x+intercept)) for x in (low, high)],
                    'half_angle_deg': math.degrees(math.atan(abs(slope))),
                    'max_vertex_residual_mm': residual, 'maximum_angular_gap_deg': math.degrees(gap),
                    'source_triangle_indices_zero_based': sorted(map(int, region)),
                    'rebuildable_csg': True,
                    'interpretation': 'Coaxial cone hypothesis; requires reviewed cylinder/plane evidence'})
    selected, owned = [], set()
    for c in sorted(candidates, key=lambda x: -len(x['source_triangle_indices_zero_based'])):
        region = set(c['source_triangle_indices_zero_based'])
        if region & owned:
            continue
        c['id'] = len(selected)
        selected.append(c)
        owned.update(region)
    return selected
