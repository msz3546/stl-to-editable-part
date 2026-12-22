"""Execute production Audit and Run methods with API doubles, without SolidWorks COM."""
import importlib.util
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

from test_native_validation import method, CSC, SOURCE

SCRIPTS = SOURCE.parent.parent
spec = importlib.util.spec_from_file_location('entrypoint_workflow', SCRIPTS/'convert_part.py')
workflow = importlib.util.module_from_spec(spec)
spec.loader.exec_module(workflow)


@unittest.skipUnless(os.name == 'nt' and CSC.is_file(), 'Windows .NET Framework C# compiler required')
class NativeEntrypointTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temporary = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.temporary.cleanup)
        cls.root = Path(cls.temporary.name)
        source = (SCRIPTS/'solidworks/SolidWorksPart.cs').read_text(encoding='utf-8-sig')
        audit_methods = '\n'.join(method(source, m) for m in ('ArrayOf', 'BelongsToSketch', 'Audit'))
        if 'static string Number(' in source:
            audit_methods += '\n' + method(source, 'Number')
        cls.audit = cls.compile('Audit', AUDIT_HARNESS.replace('// METHODS', audit_methods))
        run_method = source[source.index('    public static void Run('):source.rfind('\n}')]
        cls.run_executable = cls.compile('Run', RUN_HARNESS.replace('// METHODS', run_method))

    @classmethod
    def compile(cls, name, code):
        cs = cls.root/(name+'.cs')
        exe = cs.with_suffix('.exe')
        cs.write_text(code, encoding='utf-8')
        result = subprocess.run([str(CSC), '/nologo', '/r:System.Core.dll', '/out:'+str(exe), str(cs)],
                                capture_output=True, text=True)
        if result.returncode:
            raise AssertionError(result.stdout+result.stderr)
        return exe

    def output(self, exe, *arguments):
        result = subprocess.run([str(exe), *arguments], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stdout+result.stderr)
        return result.stdout.strip()

    def test_audit_numbers_round_trip_in_decimal_comma_cultures(self):
        expected = {'round_trip': {'bounds_mm': [[0, 1.5], [0, 2.5], [0, 3.5]], 'volume_mm3': 12.5}}
        baseline = self.output(self.audit, 'en-US')
        for culture in ('en-US', 'de-DE', 'fr-FR'):
            with self.subTest(culture=culture):
                log = self.output(self.audit, culture)
                workflow.verify_import(log, expected, 0.001, 0.01)
                self.assertEqual(log, baseline)

    def test_summary_avoids_dimension_labels_and_surface_enumeration(self):
        log=self.output(self.audit,'en-US','summary')
        self.assertIn('name_reads=0;face_reads=0;sketch_reads=0',log)

    def test_explicit_detailed_audit_visits_a_duplicate_sketch_once(self):
        log=self.output(self.audit,'en-US','detailed')
        self.assertIn('name_reads=1;face_reads=1;sketch_reads=1',log)

    def test_final_audit_counts_each_sketch_once_without_geometry_enumeration(self):
        log = self.output(self.audit, 'en-US', 'final')
        self.assertIn('name_reads=1;face_reads=0;sketch_reads=0', log)
        self.assertEqual(workflow.dimension_counts(log), {'model': 1, 'sketch:empty': 1})

    def test_default_validation_always_tests_an_automatic_driver(self):
        for mode in ('Validate', 'RebuildValidate'):
            for option in ('default', '', '   '):
                with self.subTest(mode=mode, option=option):
                    self.assertEqual(self.output(self.run_executable, mode, option),
                                     'comparisons=1;editTests=1;dimension=__auto__')

    def test_explicit_driver_is_preserved(self):
        for mode in ('Validate', 'RebuildValidate'):
            self.assertEqual(self.output(self.run_executable, mode, 'D2@Hole'),
                             'comparisons=1;editTests=1;dimension=D2@Hole')

    def test_failure_of_default_driver_validation_is_propagated(self):
        for mode in ('Validate', 'RebuildValidate'):
            self.assertEqual(self.output(self.run_executable, mode, 'default', 'fail'), 'error:no geometry change')

    def test_powershell_default_selects_an_automatic_driver(self):
        script = self.root/'read-default.ps1'
        script.write_text("""param([string]$SourceFile)
$tokens=$null; $errors=$null
$tree=[System.Management.Automation.Language.Parser]::ParseFile($SourceFile,[ref]$tokens,[ref]$errors)
$parameter=$tree.ParamBlock.Parameters | Where-Object { $_.Name.VariablePath.UserPath -eq 'EditDimension' }
if ($parameter.DefaultValue) { [Console]::WriteLine($parameter.DefaultValue.SafeGetValue()) }
""", encoding='utf-8')
        ps = Path(os.environ.get('WINDIR', r'C:\Windows'))/'System32/WindowsPowerShell/v1.0/powershell.exe'
        result = subprocess.run([str(ps), '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', str(script),
                                 str(SCRIPTS/'solidworks/solidworks-part.ps1')], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stdout+result.stderr)
        self.assertEqual(result.stdout.strip(), '__auto__')

AUDIT_HARNESS = r"""
using System;
using System.Linq;
using System.Collections.Generic;
using System.Globalization;
public enum swDimensionDrivenState_e { swDimensionDriving = 0 }
public class ISketchRelation { public int GetRelationType() { return 0; } }
public class Relations { public object GetRelations(int kind) { return new object[0]; } }
public class ISketch { public Relations RelationManager = new Relations(); public int GetConstrainedStatus() { return 3; } }
public class Dimension { public int DrivenState = 0; }
public class IDisplayDimension { public Dimension GetDimension2(int x) { return new Dimension(); } public string GetNameForSelection() { Runner.NameReads++;return "D1"; } }
public class IFeature {
 public string Name = "empty";
 public string GetTypeName2() { return Runner.Performance ? "ProfileFeature" : "empty"; }
 public object GetSpecificFeature2() { Runner.SketchReads++;return new ISketch(); }
 public object GetFirstDisplayDimension() { return Runner.Performance ? new IDisplayDimension() : null; }
 public object GetNextDisplayDimension(IDisplayDimension d) { return null; }
 public object GetOwnerFeature() { return null; }
}
public class ISurface { public bool IsCylinder() { return false; } public double[] CylinderParams = new double[7]; }
public class IFace2 { public object GetSurface() { return new ISurface(); } }
public class IBody2 {
 public int Check2() { return 0; }
 public int GetFaceCount() { return 6; }
 public object GetFaces() { Runner.FaceReads++;return new object[0]; }
 public bool GetExtremePoint(double dx,double dy,double dz,out double x,out double y,out double z) {
  x=dx>0 ? 0.0015 : 0; y=dy>0 ? 0.0025 : 0; z=dz>0 ? 0.0035 : 0; return true;
 }
}
public interface IPartDoc { object GetBodies2(int type,bool visible); }
public class MassProperty { public double Volume = 12.5e-9; }
public class Extension { public MassProperty CreateMassProperty() { return new MassProperty(); } }
public class IModelDoc2 : IPartDoc {
 public Extension Extension = new Extension();
 public object GetBodies2(int type,bool visible) { return new object[]{new IBody2()}; }
}
public static class Runner {
 public static bool Performance;public static int NameReads,FaceReads,SketchReads;
 static IEnumerable<IFeature> Tree(IModelDoc2 model) { var f=new IFeature();return Performance ? new[]{f,f} : new IFeature[0]; }
 static void Log(string text) { Console.WriteLine(text); }
 // METHODS
 public static void Main(string[] args) { System.Threading.Thread.CurrentThread.CurrentCulture = CultureInfo.GetCultureInfo(args[0]);Performance=args.Length>1;Audit(new IModelDoc2(),args.Length>1 && args[1]=="detailed",args.Length>1 && args[1]=="final");if(Performance)Console.WriteLine("name_reads="+NameReads+";face_reads="+FaceReads+";sketch_reads="+SketchReads); }
}
"""

RUN_HARNESS = r"""
using System;
using System.Linq;
using System.Collections.Generic;
public class ISldWorks {}
public class IModelDoc2 {}
public class IFeature {
 public bool Is3DInterconnectFeature = false;
 public int BreakLink(bool x,bool y) { return 0; }
}
public static class Runner {
 static int editTests, comparisons; static string lastDimension; static bool failEdit;
 static ISldWorks Connect() { return new ISldWorks(); }
 static IModelDoc2 Open(ISldWorks app,string path,bool allowStep) { return new IModelDoc2(); }
 static void Activate(ISldWorks app,IModelDoc2 model) {}
 static void CloseTaskDocument(ISldWorks app,IModelDoc2 model) {}
 class Plan {}
 static Plan RebuildFromPlan(ISldWorks app,string a,string b,string c) { return new Plan(); }
 static void VerifySpecialFeatures(IModelDoc2 m,Plan plan,bool radius,double factor,double tolerance) {}
 static void ExportSpecialStep(IModelDoc2 m,Plan plan,string source) {}
 static void CheckEditable(IModelDoc2 model) {}
 static void OneSolid(IModelDoc2 model) {}
 static void DefineSketches(IModelDoc2 model) {}
 static void SavePart(IModelDoc2 model,string path) {}
 static void Preview(ISldWorks app,IModelDoc2 model,string path) {}
 static void Audit(IModelDoc2 model,bool detailed=false,bool finalReview=false) { if(!finalReview) throw new InvalidOperationException("Final audit missing"); }
 static IEnumerable<IFeature> Tree(IModelDoc2 model) { return new IFeature[0]; }
 static bool IsImported(IFeature f) { return false; }
 static void Log(string text) {}
 static void CompareBodies(IModelDoc2 model,IModelDoc2 baseline,double volume,double bounds) { comparisons++; }
 static void TestDimension(IModelDoc2 model,string name,double factor,double tolerance) { editTests++; lastDimension=name; if(failEdit) throw new InvalidOperationException("no geometry change"); }
 // METHODS
 public static void Main(string[] args) {
  failEdit=args.Length>2; try { Run(args[0],"part.SLDPRT",null,"baseline.SLDPRT",null,0.01,0.001,args[1]=="default"?null:args[1],0.95,null);
  Console.WriteLine("comparisons="+comparisons+";editTests="+editTests+";dimension="+lastDimension); } catch(InvalidOperationException e) { Console.WriteLine("error:"+e.Message); }
 }
}
"""

if __name__ == '__main__':
    unittest.main()

