"""Independent samples for the three deliberately bounded feature families."""
import json
from pathlib import Path
import sys
import tempfile
import unittest

import numpy as np
from test_mesh_validation import MESH, ascii_stl
from test_csg_reconstruction import convert_case, hole, BRepPrimAPI_MakeBox, read, write_mesh
from OCP.BRepFilletAPI import BRepFilletAPI_MakeFillet
from OCP.BRepMesh import BRepMesh_IncrementalMesh
from OCP.TopExp import TopExp
from OCP.TopAbs import TopAbs_EDGE
from OCP.TopTools import TopTools_IndexedMapOfShape
from OCP.TopoDS import TopoDS
sys.path.insert(0, str(MESH.parent))
from plan_envelope import prepare
from plan_from_regions import make_plan
from convert_part import check_plan_source


def loft_mesh(warp=False):
    # Independent function samples, not a tessellation of the fitted STEP.
    def outline(v):
        x = np.linspace(0, 1, 25)
        y = 4+5*x-11*x**2+5*x**3+v*(1-2*x+3*x**2-1.2*x**3)
        if warp:
            y += v*(1-v)*x*(1-x)
        return [[0.,0.,v*5.],[10.,0.,v*5.]]+[[10*t,h,v*5.] for t,h in zip(x[::-1],y[::-1])]
    triangles = []
    n = len(outline(0))
    for j in range(6):
        a, b = outline(j/6), outline((j+1)/6)
        for i in range(n):
            k = (i+1) % n
            triangles.extend([[a[i],a[k],b[k]],[a[i],b[k],b[i]]])
    a, b = outline(0), outline(1)
    for i in range(1, n-1):
        triangles.extend([[a[0],a[i+1],a[i]],[b[0],b[i],b[i+1]]])
    return ascii_stl(triangles)


class SurfacePlanTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.src = self.root/"fixture.stl"
        self.out = self.root/"candidate"

    def test_three_way_corner_rounds(self):
        blank = BRepPrimAPI_MakeBox(10.,8.,6.).Shape()
        edges = TopTools_IndexedMapOfShape()
        TopExp.MapShapes_s(blank, TopAbs_EDGE, edges)
        maker = BRepFilletAPI_MakeFillet(blank)
        for i in range(1,13):
            maker.Add(1., TopoDS.Edge_s(edges.FindKey(i)))
        maker.Build()
        shape = maker.Shape()
        BRepMesh_IncrementalMesh(shape, .012, False, .34, False)
        write_mesh(shape, self.src, deflection=.018)
        result = prepare(self.src, self.out, "rounded_box", spacing=4.)
        ev = result["fit_evidence"]
        self.assertAlmostEqual(ev["radius_mm"], 1., places=6)
        self.assertEqual(ev["tangent_edges"], 48)
        self.assertLess(ev["max_normal_angle_deg"], .01)
        self.assertEqual(result["round_trip"]["faces"], 26)
        plan = json.loads((self.out/"plan.json").read_text())
        self.assertEqual(plan["features"][1]["kind"], "box_fillet")
        check_plan_source(plan, result)

    def test_two_independent_cubics(self):
        self.src.write_bytes(loft_mesh())
        report = prepare(self.src, self.out, "spline_loft", spacing=4.)
        plan = json.loads((self.out/"plan.json").read_text())
        check_plan_source(plan, report)
        section = plan['features'][0]['sections']
        self.assertEqual(np.shape(section), (2,4,3))
        np.testing.assert_allclose(np.array(section[0])[:,1], [4., 17/3, 11/3, 3.], atol=1e-6)
        # Integral of the independent function over 10 x 5 mm.
        self.assertAlmostEqual(report["round_trip"]["volume_mm3"], 50*(4+5/2-11/3+5/4+.35), places=4)
        for field in ("source_sha256", "baseline_sha256"):
            with self.assertRaises(ValueError):
                check_plan_source(dict(plan, **{field:"stale"}), report)

    def test_unsupported_middle_warp_cannot_hide_behind_exact_caps(self):
        self.src.write_bytes(loft_mesh(warp=True))
        with self.assertRaisesRegex(ValueError, "unsupported change"):
            prepare(self.src, self.out, "spline_loft")
        self.assertFalse(self.out.exists())

    def test_missing_round_support_is_rejected(self):
        self.src.write_bytes(loft_mesh())
        with self.assertRaises(ValueError):
            prepare(self.src, self.out, "rounded_box")
        self.assertFalse(self.out.exists())

    def test_insufficient_sampling_cannot_publish_a_plan(self):
        self.src.write_bytes(loft_mesh())
        with self.assertRaisesRegex(ValueError, "sampling budget"):
            prepare(self.src, self.out, "spline_loft", budget=15)
        self.assertFalse(self.out.exists())

    def test_oblique_blind_and_compound_through(self):
        for name, point, axis, length, mode in [
                ("blind", (3,5,12), (1,0,-2), 9, "blind"),
                ("through", (2,3,12), (.55,.42,-2), 18, "through_all")]:
            folder = self.root/name
            folder.mkdir()
            shape = hole(BRepPrimAPI_MakeBox(10.,10.,10.).Shape(), point, axis, 1., length)
            report, step, _ = convert_case(shape, folder)
            plan, evidence = make_plan(report["feature_graph"], read(step))
            with self.assertRaisesRegex(ValueError, "source-bound"):
                check_plan_source(plan, report)
            plan["baseline_sha256"] = report["step_sha256"]
            check_plan_source(plan, report)
            with self.assertRaisesRegex(ValueError, "region analysis"):
                check_plan_source({k:v for k,v in plan.items() if k != "analysis_sha256"}, report)
            feature = plan["features"][-1]
            self.assertEqual(feature["kind"], "oblique_cut")
            self.assertEqual(feature["end_condition"], mode)
            self.assertLess(max(evidence["ocp_simulation_difference_mm3"]), 1e-4)
            unit = np.asarray(axis)/np.linalg.norm(axis)
            self.assertAlmostEqual(abs(np.dot(unit, feature["normal"])), 1., places=7)
            if mode == "blind":
                floor = np.array(feature["start_mm"])+feature["length_mm"]*np.array(feature["normal"])
                np.testing.assert_allclose(floor, point+length*unit, atol=1e-5)
            graph = report["feature_graph"]
            graph["void_features"][0]["open_ends"] = [False,False]
            with self.assertRaisesRegex(ValueError, "exterior opening"):
                make_plan(graph, read(step))
