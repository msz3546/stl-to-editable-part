"""Run production native-validation C# methods against API doubles, without SolidWorks.

The set-based bodies model material cells so moving a hole changes symmetric
solid difference while preserving volume. These are host control-flow tests;
they do not validate the SolidWorks COM bindings or its geometric kernel.
"""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

SOURCE = Path(__file__).resolve().parents[1] / "skills/stl-to-editable-part/scripts/solidworks/SolidWorksPart.cs"
CSC = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Microsoft.NET/Framework64/v4.0.30319/csc.exe"


def method(source, name):
    marker = "    static "
    start = source.index(marker, source.index("\n", source.index("class SolidWorksPart")))
    while True:
        end = source.index("{", start)
        if name + "(" in source[start:end]:
            break
        start = source.index(marker, end)
    depth = 1
    cursor = end + 1
    while depth:
        depth += (source[cursor] == "{") - (source[cursor] == "}")
        cursor += 1
    return source[start:cursor]


@unittest.skipUnless(os.name == "nt" and CSC.is_file(), "Windows .NET Framework C# compiler required")
class NativeValidationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        root = Path(cls.temp.name)
        source = SOURCE.read_text(encoding="utf-8-sig")
        methods = [method(source, name) for name in ("TryDimension", "IsFinite", "Volume", "Bounds")]
        if "static double DifferenceVolume(" in source:
            methods.append(method(source, "DifferenceVolume"))
        harness = HARNESS.replace("// PRODUCTION_METHODS", "\n".join(methods))
        cs = root / "NativeValidation.cs"
        cs.write_text(harness, encoding="utf-8")
        cls.exe = root / "NativeValidation.exe"
        result = subprocess.run([str(CSC), "/nologo", "/r:System.Core.dll", "/out:" + str(cls.exe), str(cs)], capture_output=True, text=True)
        if result.returncode:
            raise AssertionError(result.stdout + result.stderr)

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    def scenario(self, name, expected):
        result = subprocess.run([str(self.exe), name], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(result.stdout.strip(), expected)

    def test_hole_position_edit_changes_shape_without_changing_volume(self):
        self.scenario("shift", "True;restored=True")

    def test_volume_changing_edit_still_works(self):
        self.scenario("grow", "True;restored=True")

    def test_no_geometry_change_is_rejected(self):
        self.scenario("noop", "False;restored=True")

    def test_boolean_failure_is_not_accepted(self):
        self.scenario("bad_boolean", "False;restored=True")

    def test_nonfinite_boolean_measurement_is_not_accepted(self):
        self.scenario("nan_residual", "False;restored=True")

    def test_success_status_alone_does_not_prove_restore(self):
        self.scenario("restore_drift", "error:Scratch edit could not be restored")

    def test_dimension_value_must_be_restored(self):
        self.scenario("restore_value", "error:Scratch edit could not be restored")

    def test_dimension_must_actually_take_the_requested_value(self):
        self.scenario("unchanged_value", "False;restored=True")

    def test_nonfinite_dimension_is_not_edited(self):
        self.scenario("bad_original", "False;restored=True")

    def test_nonfinite_solid_volume_is_rejected(self):
        self.scenario("nan_volume", "error:Invalid solid volume measurement")

    def test_positive_solid_volume_is_measured(self):
        self.scenario("valid_volume", "volume=4")

    def test_nonfinite_bounds_are_rejected(self):
        self.scenario("nan_bounds", "error:Invalid body bounds measurement")

    def test_finite_bounds_are_measured(self):
        self.scenario("valid_bounds", "bounds=6")


HARNESS = r"""
using System;
using System.Linq;
using System.Collections.Generic;

public enum swBodyOperationType_e { SWBODYCUT = 1 }
public enum swBodyOperationError_e { swBodyOperationEmptyBody = 8 }
public class IBody2 {
    public HashSet<int> Cells;
    public bool Fragment;
    public IBody2(params int[] cells) { Cells = new HashSet<int>(cells); }
    public object Copy() { return new IBody2(Cells.ToArray()); }
    public object Operations2(int operation, IBody2 other, out int error) {
        var cells = Cells.Except(other.Cells).ToArray();
        if (cells.Length == 0) { error = 8; return null; }
        if (Runner.Scenario == "bad_boolean") { error = 99; return null; }
        error = 0;
        return new object[] { new IBody2(cells) { Fragment = true } };
    }
    public object GetMassProperties(double density) {
        double volume = Fragment && Runner.Scenario == "nan_residual" ? Double.NaN : Cells.Count * 1e-9;
        return new double[] {0, 0, 0, volume};
    }
    public bool GetExtremePoint(double dx, double dy, double dz, out double x, out double y, out double z) {
        x = Runner.Scenario == "nan_bounds" ? Double.NaN : dx;
        y = dy;
        z = dz;
        return true;
    }
}
public class MassProperty {
    public double Volume { get { return Runner.Scenario == "nan_volume" ? Double.NaN : 4e-9; } }
}
public class ModelExtension {
    public MassProperty CreateMassProperty() { return new MassProperty(); }
}
public class IModelDoc2 {
    public IBody2 Body = new IBody2(1, 2, 3, 4);
    public ModelExtension Extension = new ModelExtension();
    public bool ForceRebuild3(bool topOnly) { return true; }
}
public class IDimension {
    public IModelDoc2 Model;
    public double Value = Runner.Scenario == "bad_original" ? Double.NaN : 10;
    public int Writes;
    public object GetSystemValue3(int config, object names) { return new double[] { Value }; }
    public int SetSystemValue3(double value, int config, object names) {
        Writes++;
        if (Writes == 1) {
            if (Runner.Scenario != "unchanged_value") Value = value;
            Model.Body = Runner.Scenario == "shift" ? new IBody2(1, 2, 3, 5) :
                Runner.Scenario == "noop" ? new IBody2(1, 2, 3, 4) : new IBody2(1, 2, 3, 4, 5);
        } else {
            if (Runner.Scenario != "restore_value") Value = value;
            if (Runner.Scenario != "restore_drift") Model.Body = new IBody2(1, 2, 3, 4);
        }
        return 0;
    }
}
public class IDisplayDimension {
    public IDimension Dimension;
    public string GetNameForSelection() { return "D1@Hole"; }
    public IDimension GetDimension2(int index) { return Dimension; }
}
public static class Runner {
    public static string Scenario;
    static object[] ArrayOf(object source) { return (source as object[]) ?? new object[0]; }
    static void Log(string text) {}
    static IBody2 OneSolid(IModelDoc2 model) { return model.Body; }
    static void CheckSketches(IModelDoc2 model) {}
    // PRODUCTION_METHODS
    public static void Main(string[] args) {
        Scenario = args[0];
        var model = new IModelDoc2();
        var dimension = new IDimension { Model = model };
        try {
            if (Scenario.EndsWith("volume")) { Console.WriteLine("volume=" + Volume(model)); return; }
            if (Scenario.EndsWith("bounds")) { Console.WriteLine("bounds=" + Bounds(model.Body).Length); return; }
            bool result = TryDimension(model, new IDisplayDimension { Dimension = dimension }, 0.95, 0.01);
            Console.WriteLine(result + ";restored=" + (model.Body.Cells.SetEquals(new int[] {1,2,3,4}) && (dimension.Value == 10 || Double.IsNaN(dimension.Value))));
        } catch (InvalidOperationException error) {
            Console.WriteLine("error:" + error.Message);
        }
    }
}
"""

if __name__ == "__main__":
    unittest.main()
