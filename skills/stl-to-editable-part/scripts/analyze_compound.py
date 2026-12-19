"""Measure an aligned, ribbed part from binary STL. Never certify or modify a CAD part."""
import argparse
import hashlib
import json
from pathlib import Path

import numpy as np


RECORD = np.dtype([("normal", "<f4", 3), ("points", "<f4", (3, 3)), ("attr", "<u2")])
UNITS = {"mm": 1., "cm": 10., "m": 1000., "in": 25.4, "ft": 304.8}


def components(labels, adjacent):
    """Minimum reachable ID on a graph. Hook roots then compress the paths."""
    parent = np.arange(labels, dtype=np.int32)
    edges = np.asarray(adjacent).reshape(labels, -1)
    while True:
        prev = parent.copy()
        for col in edges.T:
            np.minimum.at(parent, prev, prev[col])
        parent = parent[parent]
        if np.array_equal(parent, prev):
            return parent


def topology(faces, count):
    # Each directed edge must occur once and have exactly one reverse edge.
    a = faces.ravel()
    b = np.roll(faces, -1, axis=1).ravel()
    code = a.astype(np.int64) * count + b
    order = np.argsort(code)
    keys = code[order]
    if np.any(keys[1:] == keys[:-1]):
        raise ValueError("Repeated directed edge or inconsistent winding")
    reverse = b.astype(np.int64) * count + a
    idx = np.searchsorted(keys, reverse)
    if idx.max() >= len(keys) or not np.array_equal(keys[idx], reverse):
        raise ValueError("Open boundary or inconsistent winding")
    twin = order[idx].astype(np.int32)
    del order, keys, idx, code, reverse
    # Rotate around each vertex via next(twin). Separate cycles detect pinches
    # even on a shell where all edges have exactly two incident triangles.
    rotate = twin + np.where(twin % 3 == 2, -2, 1).astype(np.int32)
    label = np.arange(len(a), dtype=np.int32)
    for _ in range(len(a).bit_length()):
        label = np.minimum(label, label[rotate])
        rotate = rotate[rotate]
    used = np.unique(a).size
    if np.count_nonzero(label == np.arange(len(a), dtype=np.int32)) != used:
        raise ValueError("Non-manifold vertex link")
    if np.any(components(len(faces), twin // 3)):
        raise ValueError("Multiple disconnected shells")
    return dict(used_vertices=used, edges=len(a)//2, triangles=len(faces),
                euler_characteristic=used-len(a)//2+len(faces), shells=1,
                oriented_edge_pairs=True, single_cycle_vertex_links=True)


def read_stl(source, units, allow_collapsed):
    raw = Path(source).read_bytes()
    n = int.from_bytes(raw[80:84], "little")
    if not n or len(raw) != 84 + RECORD.itemsize*n or 3*n >= 2**31:
        raise ValueError("Expected one nonempty binary STL with an exact triangle count")
    rows = np.frombuffer(raw, dtype=RECORD, offset=84)
    points = rows["points"].reshape(-1, 3).copy()
    if not np.isfinite(points).all():
        raise ValueError("Nonfinite coordinate")
    points[points == 0] = 0  # Unify signed zero, never round close coordinates.
    _, first, ids = np.unique(points.view("V12").ravel(), return_index=True, return_inverse=True)
    v = points[first].astype(float) * UNITS[units]
    f = ids.reshape(-1, 3).astype(np.int32)
    del points, ids
    collapsed = np.any(f == np.roll(f, 1, axis=1), axis=1)
    dropped = np.flatnonzero(collapsed).tolist()
    if dropped and not allow_collapsed:
        raise ValueError(f"Collapsed triangles ({len(dropped)}), first zero-based IDs {dropped[:12]}. "
                         "Inspect before using --allow-collapsed for analysis only.")
    if collapsed.all():
        raise ValueError("No usable triangles")
    f = f[~collapsed]
    # Deleted triangles have two identical endpoints and exactly zero volume.
    evidence = topology(f, len(v))
    t = v[f]
    normal = np.cross(t[:, 1]-t[:, 0], t[:, 2]-t[:, 0])
    if np.any(np.linalg.norm(normal, axis=1) == 0):
        raise ValueError("Collinear triangle with three distinct vertices")
    volume = np.einsum("ij,ij->", t[:, 0]-t[0, 0], normal)/6
    if not np.isfinite(volume) or volume <= 0:
        raise ValueError("Expected positive oriented volume")
    evidence.update(input_sha256=hashlib.sha256(raw).hexdigest(), input_triangles=n, input_units=units,
                    excluded_collapsed_ids=dropped, signed_volume_mm3=float(volume))
    return t, evidence


def section(t, axis, at):
    """Intersect triangles with a half-open plane, keeping the other two coordinates."""
    h = t[:, :, axis]
    q = t[(h.min(1) <= at) & (h.max(1) > at)]
    tags = q[:, :, axis] > at
    i, j = np.nonzero(tags != np.roll(tags, -1, axis=1))
    a, b = q[i, j], q[i, (j+1) % 3]
    u = (at-a[:, axis]) / (b[:, axis]-a[:, axis])
    return np.delete(a + u[:, None]*(b-a), axis, axis=1).reshape(-1, 2, 2)


def crossings(lines, at):
    a, b = lines[:, 0], lines[:, 1]
    take = (a[:, 0] > at) != (b[:, 0] > at)
    a, b = a[take], b[take]
    return np.sort(a[:, 1]+(at-a[:, 0])*(b[:, 1]-a[:, 1])/(b[:, 0]-a[:, 0]))


def wall_planes(t, tol):
    """Measure material on the two sides and bottom from large opposing planes."""
    n = np.cross(t[:, 1]-t[:, 0], t[:, 2]-t[:, 0])/2
    extent = np.ptp(t, axis=(0, 1))
    result = {}
    for axis, sign, name in [(0, -1, "left"), (0, 1, "right"), (2, -1, "bottom"), (1, 1, "back")]:
        h = t[:, :, axis]
        planar = np.ptp(h, axis=1) == 0
        levels, inv = np.unique(h[planar, 0], return_inverse=True)
        area = np.bincount(inv, weights=n[planar, axis] * sign)
        limit = np.prod(np.delete(extent, axis)) * .06
        extreme = (np.min if sign < 0 else np.max)(h)
        candidates = np.flatnonzero((np.abs(levels-extreme) < tol) & (area >= limit))
        if len(candidates) != 1:
            continue
        outer = levels[candidates[0]]
        distance = sign*(outer-levels)
        inner = np.flatnonzero((area <= -limit) & (distance > tol) & (distance < extent[axis]/4))
        if len(inner) == 1:
            i = inner[0]
            result[name] = dict(outer_mm=float(outer), inner_mm=float(levels[i]),
                                outer_extent_delta_mm=float(abs(extreme-outer)),
                                thickness_mm=float(distance[i]), inner_area_mm2=float(-area[i]))
    return result


def paired_gap(t, walls, tol):
    """Find the same rear-open gap in two side-wall sections, with a web ahead of it."""
    if not {"left", "right"} <= walls.keys():
        return None
    samples = []
    for side in ("left", "right"):
        side_wall = walls[side]
        x = (side_wall["inner_mm"]+side_wall["outer_mm"])/2
        lines = section(t, 0, x)
        if not len(lines):
            return None
        lo, hi = lines[:, :, 0].min(), lines[:, :, 0].max()
        intervals = []
        for y in np.linspace(lo, hi, 131)[1:-1]:
            z = crossings(lines, y)
            intervals.append((y, z))
        groups = []
        for i, (y, z) in enumerate(intervals):
            if len(z) == 4 and min(np.diff(z)) > tol:
                if not groups or i != groups[-1][-1]+1 or np.max(abs(z[1:3]-intervals[groups[-1][0]][1][1:3])) > tol:
                    groups.append([])
                groups[-1].append(i)
        groups = [g for g in groups if len(g) >= 5]
        if len(groups) != 1:
            return None
        g = groups[0]
        floor, roof = np.median([intervals[i][1][1:3] for i in g], axis=0)
        if not any(len(z) == 2 and z[0] <= floor and z[1] >= roof for y, z in intervals[:g[0]]):
            return None
        tail = intervals[g[-1]+1:]
        if not tail or any(len(z) > 2 or (len(z) and z[-1] > floor+tol) for _, z in tail):
            return None
        samples.append(dict(x_mm=float(x), y_sample_span_mm=[float(intervals[i][0]) for i in (g[0], g[-1])],
                            floor_mm=float(floor), roof_mm=float(roof), supported_rays=len(g)))
    for key in ("floor_mm", "roof_mm"):
        if abs(samples[0][key]-samples[1][key]) > tol:
            return None
    start, end = np.array([s["y_sample_span_mm"] for s in samples]).T
    if max(start) >= min(end):
        return None
    return dict(clearance_mm=samples[0]["roof_mm"]-samples[0]["floor_mm"], sections=samples)


def envelope(lines, grid):
    """Frontmost ordinate on each ray. Preserve gaps instead of interpolating through them."""
    result = np.full(len(grid), np.inf)
    for a, b in lines:
        if a[0] > b[0]:
            a, b = b, a
        if b[0] == a[0]:
            continue
        lo = np.searchsorted(grid, a[0])
        hi = np.searchsorted(grid, b[0], side="right")
        if lo < hi:
            h = a[1]+(grid[lo:hi]-a[0])*(b[1]-a[1])/(b[0]-a[0])
            np.minimum(result[lo:hi], h, out=result[lo:hi])
    return result


def center_run(lines, bounds, tol, columns=8193):
    """Find the largest symmetric, odd run of similar ribs, excluding turned ends."""
    grid = np.linspace(*bounds, columns+2)[1:-1]
    step = grid[1]-grid[0]
    y = envelope(lines, grid)
    peaks = np.flatnonzero((y[1:-1] < y[:-2]) & (y[1:-1] <= y[2:]))+1
    if len(peaks) < 5:
        return None
    mid = columns//2
    center = np.argmin(abs(peaks-mid))
    if abs(peaks[center]-mid) > 1 or not 2 <= center < len(peaks)-2:
        return None
    pitch = np.median(np.diff(peaks[center-2:center+3])) * step
    if pitch < 24*step:
        return None
    # Reject a shifted or missing tooth. Check both flanks, not just the tips.
    start = center
    for i in range(1, min(center+1, len(peaks)-center)):
        positions = peaks[center-i:center+i+1]
        if (np.ptp(y[positions]) > tol or
                np.max(abs(np.diff(positions)*step-pitch)) > 2*step+tol):
            break
        start = center-i
    radius = center-start
    while radius >= 2:
        indices = np.arange(-radius, radius+1)
        found = peaks[center+indices]
        # Refine the peak position with the local triangular section endpoints.
        pts = lines.reshape(-1, 2)
        tips = []
        for j in found:
            block = pts[abs(pts[:, 0]-grid[j]) <= 2*step]
            if not len(block):
                return None
            tips.append(block[np.argmin(block[:, 1])])
        tips = np.array(tips)
        pitch = np.dot(indices, tips[:, 0]-grid[mid])/np.dot(indices, indices)
        expected = grid[mid]+pitch*indices
        stations = expected[:, None]+pitch*np.linspace(-.5, .5, 25)
        profile = envelope(lines, stations.ravel()).reshape(stations.shape)
        if np.isfinite(profile).all():
            template = np.median(profile, axis=0)
            fit = np.max(abs(profile-template))
            drift = np.max(abs(tips[:, 0]-expected))
            depth = min(template[0], template[-1])-template[12]
            if depth > 3*tol and drift <= tol and fit <= tol:
                return dict(count=len(indices), pitch_mm=float(pitch), first_tip_x_mm=float(expected[0]),
                            last_tip_x_mm=float(expected[-1]), depth_mm=float(depth),
                            tip_y_mm=float(template[12]), max_profile_residual_mm=float(fit),
                            max_tip_drift_mm=float(drift), excluded_extrema=int(len(peaks)-len(indices)))
        radius -= 1
    return None


def interpolate_profiles(x, y, samples):
    """Natural cubic interpolation of several sampled traces sharing one height grid."""
    h = np.diff(x)
    second = np.zeros_like(y, dtype=float)
    if len(x) > 2:
        slope = np.diff(y, axis=0)/h[:, None]
        m = np.diag(2*(h[:-1]+h[1:]))
        m += np.diag(h[1:-1], 1) + np.diag(h[1:-1], -1)
        second[1:-1] = np.linalg.solve(m, 6*np.diff(slope, axis=0))
    left = np.clip(np.searchsorted(x, samples)-1, 0, len(h)-1)
    right = left+1
    width = h[left, None]
    u = ((samples-x[left])[:, None])/width
    v = 1-u
    return (v*y[left]+u*y[right] +
            ((v**3-v)*second[left]+(u**3-u)*second[right])*(width**2/6))


def profile_stations(t, bounds, pattern, tol):
    """Refine the worst sampled cubic residual until tolerance or the station budget."""
    lo, hi = bounds[:, 2]
    heights = np.linspace(lo, hi, 259)[1:-1]
    mid = bounds[:, 0].mean()
    pitch = pattern["pitch_mm"]
    # Track the center, grooves, last two tips and the shoulders outside the run.
    xs = mid + pitch*np.array([0., -.5, .5])
    end = pattern["last_tip_x_mm"]-mid
    xs = np.unique(np.r_[xs, mid-end, mid+end, mid-end-pitch, mid+end+pitch])
    xs = xs[(xs > bounds[0, 0]) & (xs < bounds[1, 0])]
    curves = np.array([envelope(section(t, 0, x)[:, :, ::-1], heights) for x in xs]).T
    valid = np.isfinite(curves).all(axis=1)
    # A sloping floor can occlude the rib tips. Stop tracing at that transition.
    center = np.searchsorted(xs, mid)
    depth = curves[valid][:, [center-1, center+1]] - curves[valid, center, None]
    valid[valid] = np.all(abs(depth-pattern["depth_mm"]) <= tol, axis=1)
    # Follow only the contiguous band containing the middle measurement.
    if not valid[len(heights)//2]:
        return None
    i = j = len(heights)//2
    while i > 0 and valid[i-1]:
        i -= 1
    while j+1 < len(heights) and valid[j+1]:
        j += 1
    if j-i < 4:
        return None
    levels, traces = heights[i:j+1], curves[i:j+1]
    keep = [0, len(levels)-1]
    while True:
        estimate = interpolate_profiles(levels[keep], traces[keep], levels)
        residuals = np.max(abs(estimate-traces), axis=1)
        worst = int(np.argmax(residuals))
        if residuals[worst] <= tol or len(keep) >= 32 or worst in keep:
            break
        keep.append(worst)
        keep.sort()
    return dict(tracked_x_mm=xs.tolist(), measured_heights=len(levels), selected_z_mm=levels[keep].tolist(),
                selected_y_mm=traces[keep].tolist(), max_sampled_cubic_residual_mm=float(residuals[worst]),
                within_sample_tolerance=bool(residuals[worst] <= tol), station_budget=32)


def analyze(t, tol):
    if not np.isfinite(tol) or tol <= 0:
        raise ValueError("Tolerance must be positive and finite")
    bounds = np.array([t.min(axis=(0, 1)), t.max(axis=(0, 1))])
    walls = wall_planes(t, tol)
    gap = paired_gap(t, walls, tol)
    levels = bounds[0, 2] + (bounds[1, 2]-bounds[0, 2])*np.array([.31, .501, .729, .832])
    rows = [dict(z_mm=float(z), run=center_run(section(t, 2, z), bounds[:, 0], tol)) for z in levels]
    runs = [r["run"] for r in rows if r["run"]]
    pattern = stations = None
    if len(runs) == len(levels) and len({p["count"] for p in runs}) == 1:
        if all(np.ptp([p[k] for p in runs]) <= tol for k in ("first_tip_x_mm", "last_tip_x_mm", "depth_mm")):
            pattern = {k: float(np.median([p[k] for p in runs]))
                       for k in ("pitch_mm", "first_tip_x_mm", "last_tip_x_mm", "depth_mm")}
            pattern["count"] = runs[0]["count"]
            stations = profile_stations(t, bounds, pattern, tol)
    return dict(schema="compound-sections-v1", analysis_only=True, native_verified=False,
                coordinates="mm, +Z up, -Y front, X pattern", bounds_mm=bounds.tolist(),
                tolerance_mm=tol, plane_pairs=walls, paired_gap_candidate=gap,
                section_measurements=rows, centered_rib_candidate=pattern, cubic_stations=stations)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--units", choices=UNITS, required=True)
    parser.add_argument("--allow-collapsed", action="store_true")
    parser.add_argument("--tolerance-mm", type=float, default=.015)
    args = parser.parse_args(argv)
    t, evidence = read_stl(args.source, args.units, args.allow_collapsed)
    result = analyze(t, args.tolerance_mm)
    result["source"] = evidence
    data = json.dumps(result, indent=2, allow_nan=False)
    with args.report.open("x", encoding="utf-8") as stream:
        stream.write(data+"\n")


if __name__ == "__main__":
    main()
