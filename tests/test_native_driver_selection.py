"""Exercise production C# driver selection with bounded API enumerations."""
import os,subprocess,tempfile,unittest
from pathlib import Path
from test_native_validation import method,CSC,SOURCE

@unittest.skipUnless(os.name=='nt' and CSC.is_file(),'Windows C# compiler required')
class DriverSelectionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp=tempfile.TemporaryDirectory();cls.addClassCleanup(cls.temp.cleanup)
        root=Path(cls.temp.name);cs=root/'Selection.cs';cls.exe=root/'Selection.exe'
        cs.write_text(HARNESS.replace('// METHOD',method(SOURCE.read_text(encoding='utf-8-sig'),'TestDimension')),encoding='utf-8')
        result=subprocess.run([str(CSC),'/nologo','/r:System.Core.dll','/out:'+str(cls.exe),str(cs)],capture_output=True,text=True)
        if result.returncode:raise AssertionError(result.stdout+result.stderr)

    def run_case(self,case):
        result=subprocess.run([str(self.exe),case],capture_output=True,text=True)
        self.assertEqual(result.returncode,0,result.stdout+result.stderr)
        return result.stdout.strip()

    def test_explicit_driver_does_not_enumerate_unrelated_sketches(self):
        self.assertEqual(self.run_case('explicit'),'attempts=1;unrelated=0')

    def test_auto_driver_scan_is_bounded_before_editing(self):
        self.assertEqual(self.run_case('auto'),'attempts=1;names=9')

    def test_auto_rejects_after_eight_unsuccessful_candidates(self):
        self.assertEqual(self.run_case('fail'),'attempts=8;rejected=True')

HARNESS=r'''
using System;using System.Linq;using System.Collections.Generic;
public class IModelDoc2 {}
public class IFeature { public string Name;public IFeature(string name){Name=name;} }
public class IDisplayDimension { public string Name;public string GetNameForSelection(){Runner.Names++;return Name;} }
public static class Runner {
 public static int Names,Attempts,Unrelated;static string scenario;
 static IFeature[] Sketches(IModelDoc2 m){return new[]{new IFeature("Other"),new IFeature("Target")};}
 static IEnumerable<IDisplayDimension> Dimensions(IFeature f){
  if(f.Name=="Other"){Unrelated++;throw new Exception("Unrelated dimensions were enumerated");}
  for(int i=1;i<=1000;i++)yield return new IDisplayDimension{Name="D"+i+"@Target"};
 }
 static bool IsDriving(IDisplayDimension d){return true;}
 static bool TryDimension(IModelDoc2 m,IDisplayDimension d,double factor,double tolerance){Attempts++;return scenario!="fail";}
 static void CheckEditable(IModelDoc2 m){}
 static void Log(string s){}
 // METHOD
 public static void Main(string[] args){scenario=args[0];bool rejected=false;
  try{TestDimension(new IModelDoc2(),scenario=="explicit"?"D1@Target":"__auto__",.95,.01);}
  catch(InvalidOperationException){rejected=true;}
  if(scenario=="explicit")Console.WriteLine("attempts="+Attempts+";unrelated="+Unrelated);
  else if(scenario=="auto")Console.WriteLine("attempts="+Attempts+";names="+Names);
  else Console.WriteLine("attempts="+Attempts+";rejected="+rejected);
 }
}
'''
