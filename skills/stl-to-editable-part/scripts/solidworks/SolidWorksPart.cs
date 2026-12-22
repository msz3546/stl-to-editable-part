using System;
using System.IO;
using System.Linq;
using System.Collections.Generic;
using System.Globalization;
using System.Runtime.InteropServices;
using System.Web.Script.Serialization;
using SolidWorks.Interop.sldworks;
using SolidWorks.Interop.swconst;

public static class SolidWorksPart {
    public class Plan {
        public PlanFeature[] features { get; set; }
    }
    public class PlanFeature {
        public string kind { get; set; }
        public double[] normal { get; set; }
        public double[] start_mm { get; set; }
        public double radius_mm { get; set; }
        public double length_mm { get; set; }
        public double floor_mm { get; set; }
        public double thickness_mm { get; set; }
        public double[] corner_radii_mm { get; set; }
        public double[][][] sections { get; set; }
        public string name { get; set; }
        public int axis { get; set; }
        public double low { get; set; }
        public double high { get; set; }
        public bool cut { get; set; }
        public double[][][] polygons { get; set; }
        public double[][] circles { get; set; }
        public string from_face { get; set; }
        public int direction { get; set; }
        public string end_condition { get; set; }
    }

    static void Log(string s) { Console.WriteLine(s); Console.Out.Flush(); }
    static string Number(double value) { return value.ToString("R", CultureInfo.InvariantCulture); }
    static void CloseTaskDocument(ISldWorks app, IModelDoc2 document) {
        string title=String.Empty;
        try {
            title=document.GetTitle();
            app.CloseDoc(title);
        } catch(COMException error) {
            Log("SolidWorks reported a document-close error for " + title + ": " + error.Message);
            if(String.IsNullOrEmpty(title)) throw;
            // Some sessions report an RPC error after completing CloseDoc.
            if(ArrayOf(app.GetDocuments()).Cast<IModelDoc2>().Any(d=>d.GetTitle()==title))
                throw;
        }
    }
    static object[] ArrayOf(object source) { return (source as object[]) ?? new object[0]; }
    [DllImport("ole32.dll", PreserveSig=false)]
    static extern void GetRunningObjectTable(int reserved, out System.Runtime.InteropServices.ComTypes.IRunningObjectTable table);
    [DllImport("ole32.dll", PreserveSig=false)]
    static extern void CreateBindCtx(int reserved, out System.Runtime.InteropServices.ComTypes.IBindCtx context);
    static ISldWorks AttachEmptyInstance(string selector) {
        int pid;
        if(!Int32.TryParse(selector,out pid) || pid<=0) throw new ArgumentException("Invalid STL_TO_PART_SW_PID");
        System.Runtime.InteropServices.ComTypes.IRunningObjectTable table;
        System.Runtime.InteropServices.ComTypes.IBindCtx ctx;
        System.Runtime.InteropServices.ComTypes.IEnumMoniker items;
        GetRunningObjectTable(0,out table);
        CreateBindCtx(0,out ctx);
        table.EnumRunning(out items);
        var entry=new System.Runtime.InteropServices.ComTypes.IMoniker[1];
        while(items.Next(1,entry,IntPtr.Zero)==0) {
            string name;
            try { entry[0].GetDisplayName(ctx,null,out name); }
            catch(COMException) { continue; }
            if(name!="SolidWorks_PID_"+pid) continue;
            object obj;
            table.GetObject(entry[0],out obj);
            var app=(ISldWorks)obj;
            if(app.GetProcessID()!=pid || app.GetDocumentCount()!=0 || app.CommandInProgress)
                throw new InvalidOperationException("Requested SolidWorks instance must be idle with no open documents");
            return app;
        }
        throw new InvalidOperationException("Requested SolidWorks PID is unavailable. No fallback was attempted.");
    }
    static ISldWorks Connect() {
        ISldWorks app;
        string selector=System.Environment.GetEnvironmentVariable("STL_TO_PART_SW_PID");
        if(!String.IsNullOrEmpty(selector)) app=AttachEmptyInstance(selector);
        else {
            try { app = (ISldWorks)Marshal.GetActiveObject("SldWorks.Application"); }
            catch (COMException) { app = (ISldWorks)Activator.CreateInstance(Type.GetTypeFromProgID("SldWorks.Application")); }
        }
        Log("SOLIDWORKS " + app.RevisionNumber() + " PID " + app.GetProcessID() + " documents " + app.GetDocumentCount());
        return app;
    }
    static IEnumerable<IFeature> Tree(IModelDoc2 model) {
        for (IFeature f = model.FirstFeature() as IFeature; f != null; f = f.GetNextFeature() as IFeature) {
            yield return f;
            foreach (var sub in Children(f)) yield return sub;
        }
    }
    static IEnumerable<IFeature> Children(IFeature feature) {
        for (IFeature f = feature.GetFirstSubFeature() as IFeature; f != null; f = f.GetNextSubFeature() as IFeature) {
            yield return f;
            foreach (var sub in Children(f)) yield return sub;
        }
    }
    // Summary calls during construction avoid dimension-name and face enumeration.
    // Inventory unique dimensions after reopening and restoring the edited candidate.
    static void Audit(IModelDoc2 model, bool detailed=false, bool finalReview=false) {
        const int threshold = 100;
        var features=Tree(model).GroupBy(f=>f.GetTypeName2()+"\0"+f.Name,StringComparer.OrdinalIgnoreCase)
            .Select(group=>group.First()).ToArray();
        int sketchCount = features.Count(f=>f.GetTypeName2()=="ProfileFeature" || f.GetTypeName2()=="3DProfileFeature");
        if(!detailed) {
            Log("feature_count="+features.Length);
            Log("sketch_count="+sketchCount);
        }
        if(detailed || finalReview) {
            var all = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
            foreach(var f in features) {
                string type = f.GetTypeName2();
                bool isSketch = type=="ProfileFeature" || type=="3DProfileFeature";
                var own = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
                var displays = new HashSet<IDisplayDimension>();
                var drivingNames = new List<string>();
                for(var d=f.GetFirstDisplayDimension() as IDisplayDimension; d!=null; d=f.GetNextDisplayDimension(d) as IDisplayDimension) {
                    if(!displays.Add(d)) throw new InvalidOperationException("Cyclic dimension inventory");
                    string name=d.GetNameForSelection();
                    if(String.IsNullOrWhiteSpace(name)) throw new InvalidOperationException("Missing dimension identity");
                    all.Add(name);
                    if(isSketch && !BelongsToSketch(name,f.Name)) continue;
                    if(!own.Add(name)) continue;
                    if(detailed && isSketch && d.GetDimension2(0).DrivenState==(int)swDimensionDrivenState_e.swDimensionDriving)
                        drivingNames.Add(name);
                }
                if(isSketch) {
                    if(String.IsNullOrWhiteSpace(f.Name)) throw new InvalidOperationException("Missing sketch identity");
                    Log("dimension_sketch_count="+own.Count+" id="+Uri.EscapeDataString(f.Name));
                    if(own.Count>threshold) Log("dimension_necessity_review=required scope=sketch:"+f.Name+" count="+own.Count);
                }
                if(!detailed) continue;
                string line = f.Name+" ["+type+"]";
                if(isSketch) {
                    var sketch=(ISketch)f.GetSpecificFeature2();
                    var rels=ArrayOf(sketch.RelationManager.GetRelations(0));
                    int fix=rels.Cast<ISketchRelation>().Count(r=>new int[]{17,70,74}.Contains(r.GetRelationType()));
                    var owner=f.GetOwnerFeature() as IFeature;
                    line+=" sketch_status="+sketch.GetConstrainedStatus()+" dims="+own.Count+" driving="+drivingNames.Count
                        +" fix="+fix+" owner="+(owner==null ? "-" : owner.Name)+" driving_names="+String.Join(",",drivingNames);
                }
                Log(line);
            }
            Log("dimension_count="+all.Count+" dimension_density_threshold="+threshold
                +" dimension_necessity_review="+(all.Count>threshold ? "required" : "not_triggered")+" scope=model sketches="+sketchCount);
        }
        var bodies = ArrayOf(((IPartDoc)model).GetBodies2(0,false));
        Log("solid_count=" + bodies.Length);
        foreach (IBody2 body in bodies) {
            Log("body_check=" + body.Check2() + " faces=" + body.GetFaceCount());
            double[] extrema = new double[6];
            for (int i=0; i<6; i++) {
                var axis=new double[3]; axis[i%3] = i<3 ? -1 : 1;
                double x,y,z;
                if (!body.GetExtremePoint(axis[0],axis[1],axis[2],out x,out y,out z)) throw new Exception("Cannot read exact bounds");
                extrema[i] = new double[]{x,y,z}[i%3]*1000;
            }
            Log("bounds_mm=" + String.Join(",",extrema.Select(Number)));
            if(detailed) foreach (IFace2 face in ArrayOf(body.GetFaces())) {
                var surface = (ISurface)face.GetSurface();
                if (!surface.IsCylinder()) continue;
                var p = (double[])surface.CylinderParams;
                Log("cylinder_axis_point_mm=" + String.Join(",",p.Take(3).Select(v=>Number(1000*v)))
                    + " direction=" + String.Join(",",p.Skip(3).Take(3).Select(Number)) + " diameter_mm=" + Number(2000*p[6]));
            }
        }
        if (bodies.Length > 0) Log("volume_mm3=" + Number(model.Extension.CreateMassProperty().Volume * 1e9));
    }
    static void DefineSketches(IModelDoc2 model) {
        var names = Tree(model).Where(f => f.GetTypeName2() == "ProfileFeature").Select(f => f.Name).Distinct().ToArray();
        string origin = Tree(model).First(f => f.GetTypeName2() == "OriginProfileFeature").Name;
        foreach (string name in names) {
            var feature = Tree(model).First(f => f.Name==name && f.GetTypeName2()=="ProfileFeature");
            var sketch = (ISketch)feature.GetSpecificFeature2();
            var oldFixes = ArrayOf(sketch.RelationManager.GetRelations(0)).Cast<ISketchRelation>()
                .Where(r => new[]{17,70,74}.Contains(r.GetRelationType())).ToArray();
            if (sketch.GetConstrainedStatus()==3 && oldFixes.Length==0) continue;
            model.ClearSelection2(true);
            if (!feature.Select2(false,0)) throw new Exception("Sketch could not be selected " + name);
            model.EditSketch();
            var active = (ISketch)model.SketchManager.ActiveSketch;
            if (active == null) throw new Exception("Sketch edit failed " + name);
            try {
                foreach (var relation in ArrayOf(active.RelationManager.GetRelations(0)).Cast<ISketchRelation>().Where(r => new[]{17,70,74}.Contains(r.GetRelationType())).ToArray()) {
                    if (!active.RelationManager.DeleteRelation((SketchRelation)relation))
                        throw new Exception("Could not replace fixed relation in " + name);
                }
                model.ClearSelection2(true);
                bool selected = false;
                foreach (string point in new[]{"Point1","点1"}) {
                    selected = model.Extension.SelectByID2(point + "@" + origin,"EXTSKETCHPOINT",0,0,0,false,6,null,0);
                    if (selected) break;
                }
                Log("Define " + name + " origin_selected=" + selected);
                var empty = new DispatchWrapper(null);
                int code = model.SketchManager.FullyDefineSketch(true,true,1023,true,1,empty,1,empty,1,1);
                Log("FullyDefineSketch=" + code + " status=" + active.GetConstrainedStatus());
            } finally {
                model.ClearSelection2(true);
                model.SketchManager.InsertSketch(true);
            }
        }
    }
    static double[] P(double x, double y, double z) { return new[]{x,y,z}; }
    static double[] Local(IMathUtility math, ISketch sketch, double[] world) {
        var point=(IMathPoint)math.CreatePoint(world.Select(v=>v/1000).ToArray());
        return (double[])((IMathPoint)point.MultiplyTransform(sketch.ModelToSketchTransform)).ArrayData;
    }
    static double[] Normal(IMathUtility math, ISketch sketch) {
        var vector=(IMathVector)math.CreateVector(P(0,0,1));
        return (double[])((IMathVector)vector.MultiplyTransform(sketch.ModelToSketchTransform.Inverse())).ArrayData;
    }
    static IFeature Plane(IModelDoc2 model, int axis) {
        string[] names = axis==0 ? new[]{"右视基准面","Right Plane"} :
            axis==1 ? new[]{"上视基准面","Top Plane"} : new[]{"前视基准面","Front Plane"};
        return Tree(model).First(f=>f.GetTypeName2()=="RefPlane" && names.Contains(f.Name));
    }
    static void DefineRemainingSplinePoints(IModelDoc2 model, ISketch sketch, string origin) {
        var points=ArrayOf(sketch.GetSketchPoints2()).Cast<ISketchPoint>().Where(p=>p.Status==2).ToArray();
        // Only one cubic (four poles) and two floor corners per section.
        // Never expand STL vertices into hundreds of coordinate dimensions.
        if(points.Length>6) throw new InvalidOperationException("Unexpected spline degrees of freedom");
        foreach(var p in points) {
            foreach(bool x in new[]{true,false}) {
                if(p.Status!=2) break;
                model.ClearSelection2(true);
                if(!new[]{"Point1","点1"}.Any(n=>model.Extension.SelectByID2(n+"@"+origin,"EXTSKETCHPOINT",0,0,0,false,0,null,0))
                   || !p.Select4(true,null)) throw new InvalidOperationException("Spline point selection failed");
                if(Math.Abs(x?p.X:p.Y)<1e-10) {
                    model.SketchAddConstraints(x?"sgVERTICALPOINTS2D":"sgHORIZONTALPOINTS2D");
                    continue;
                }
                var dim=x ? model.AddHorizontalDimension2(p.X/2+.003,p.Y/2+.003,0)
                          : model.AddVerticalDimension2(p.X/2+.003,p.Y/2+.003,0);
                if(dim==null) throw new InvalidOperationException("Failed to dimension spline control point");
            }
        }
        model.ClearSelection2(true);
    }

    static IFeature FinishProfile(IModelDoc2 model, ISketch sketch, string name, int mask, bool spline=false) {
        model.ClearSelection2(true);
        string origin=Tree(model).First(f=>f.GetTypeName2()=="OriginProfileFeature").Name;
        if(!new[]{"Point1","点1"}.Any(p=>model.Extension.SelectByID2(p+"@"+origin,"EXTSKETCHPOINT",0,0,0,false,6,null,0)))
            throw new InvalidOperationException("Missing origin for "+name);
        var empty=new DispatchWrapper(null);
        model.SketchManager.FullyDefineSketch(true,mask!=0,mask,true,1,empty,1,empty,1,1);
        int state=sketch.GetConstrainedStatus();
        if(spline && state==2) {
            DefineRemainingSplinePoints(model,sketch,origin);
            state=sketch.GetConstrainedStatus();
        }
        if(state!=3) throw new InvalidOperationException("Incomplete profile "+name+" state="+state);
        var profile=(IFeature)sketch;
        model.ClearSelection2(true);
        model.SketchManager.InsertSketch(true);
        profile.Name=name;
        return profile;
    }

    static double Dot(double[] a, double[] b) {
        return a.Zip(b,(x,y)=>x*y).Sum();
    }

    static ISketch BeginProfile(IModelDoc2 m, IFeature plane) {
        m.ClearSelection2(true);
        if(!plane.Select2(false,0)) throw new InvalidOperationException("Datum selection failed");
        m.SketchManager.InsertSketch(true);
        var sketch=m.SketchManager.ActiveSketch as ISketch;
        if(sketch==null) throw new InvalidOperationException("Cannot open profile");
        return sketch;
    }

    static void CheckNewFeature(IModelDoc2 m, IFeature result, string name) {
        if(result==null || result.GetErrorCode()!=0) throw new InvalidOperationException("Feature failed: "+name);
        result.Name=name;
        Log("Created "+result.Name+" type="+result.GetTypeName2());
        OneSolid(m);
    }

    static double[] ShellRadii(PlanFeature f) {
        return f.corner_radii_mm.Where(r=>r>0).Distinct().ToArray();
    }

    static void OpenShell(IModelDoc2 m, PlanFeature f) {
        int axis=f.axis,u=(axis+1)%3,v=(axis+2)%3;
        var box=OneSolid(m);
        var b=Bounds(box);
        double t=f.thickness_mm;
        var radii=f.corner_radii_mm;
        if(ArrayOf(box.GetEdges()).Length!=12 || ArrayOf(box.GetFaces()).Length!=6 ||
           b[axis+3]-b[axis]<=t || b[u+3]-b[u]<=2*t || b[v+3]-b[v]<=2*t ||
           Enumerable.Range(0,2).Any(i=>radii[i]+radii[i+2]>=b[u+3]-b[u] ||
                                      radii[2*i]+radii[2*i+1]>=b[v+3]-b[v]))
            throw new InvalidOperationException("No clearance for the requested shell or rounds");
        int group=0;
        foreach(double radius in ShellRadii(f)) {
            // Reacquire edges after each radius group changes the topology.
            var edges=ArrayOf(OneSolid(m).GetEdges()).Cast<IEdge>().ToArray();
            m.ClearSelection2(true);
            int count=0;
            for(int i=0;i<4;i++) {
                if(radii[i]!=radius) continue;
                double x=b[u+3*(i/2)],y=b[v+3*(i%2)];
                var edge=edges.SingleOrDefault(e=>{
                    if(!((ICurve)e.GetCurve()).IsLine()) return false;
                    var a=(double[])((IVertex)e.GetStartVertex()).GetPoint();
                    var z=(double[])((IVertex)e.GetEndVertex()).GetPoint();
                    return new[]{a,z}.All(p=>Math.Abs(p[u]*1000-x)<1e-5 && Math.Abs(p[v]*1000-y)<1e-5) &&
                        Math.Abs(Math.Abs(a[axis]-z[axis])*1000-(b[axis+3]-b[axis]))<1e-5;
                });
                if(edge==null || !((IEntity)edge).Select4(true,null))
                    throw new InvalidOperationException("Could not select the requested upright corner");
                count++;
            }
            if(((ISelectionMgr)m.SelectionManager).GetSelectedObjectCount2(-1)!=count)
                throw new InvalidOperationException("Unexpected upright selection count");
            Log("Vertical fillet R="+Number(radius)+" selected="+count);
            var round=m.FeatureManager.FeatureFillet(195,radius/1000,0,0,null,null,null) as IFeature;
            CheckNewFeature(m,round,f.name+"_Round"+(++group));
        }
        m.ClearSelection2(true);
        double mouth=b[axis+(f.direction>0 ? 3 : 0)];
        var opening=ArrayOf(OneSolid(m).GetFaces()).Cast<IFace2>().SingleOrDefault(face=>{
            var surface=(ISurface)face.GetSurface();
            if(!surface.IsPlane()) return false;
            var p=(double[])surface.PlaneParams;
            return Math.Abs(p[axis])>1-1e-9 && Math.Abs(p[axis+3]*1000-mouth)<1e-5;
        });
        if(opening==null || !((IEntity)opening).Select4(false,null))
            throw new InvalidOperationException("Could not select the shell opening");
        m.InsertFeatureShell(t/1000,false);
        var shell=(IFeature)m.FeatureByPositionReverse(0);
        if(shell==null || shell.GetTypeName2()!="Shell")
            throw new InvalidOperationException("Expected a native Shell feature");
        CheckNewFeature(m,shell,f.name);
        CheckShell(m,f,b,radii,t);
    }

    static void CheckShell(IModelDoc2 m,PlanFeature f,double[] b,double[] radii,double thickness) {
        var body=OneSolid(m);
        int axis=f.axis,u=(axis+1)%3,v=(axis+2)%3;
        if(Bounds(body).Zip(b,(a,z)=>Math.Abs(a-z)).Max()>1e-5)
            throw new InvalidOperationException("Shell driver changed outside dimensions");
        var planes=new List<double>[3];
        for(int j=0;j<3;j++) {
            planes[j]=new List<double>{b[j],b[j+3]};
            if(j!=axis || f.direction>0) planes[j].Add(b[j]+thickness);
            if(j!=axis || f.direction<0) planes[j].Add(b[j+3]-thickness);
        }
        var arcs=new List<double[]>();
        for(int i=0;i<4;i++) {
            double r=radii[i];
            if(r==0) continue;
            double x=b[u+3*(i/2)]+(i<2?r:-r), y=b[v+3*(i%2)]+(i%2==0?r:-r);
            arcs.Add(P(x,y,r));
            arcs.Add(P(x,y,r-thickness));
        }
        foreach(IFace2 face in ArrayOf(body.GetFaces())) {
            var s=(ISurface)face.GetSurface();
            if(s.IsPlane()) {
                var p=(double[])s.PlaneParams;
                int j=Array.FindIndex(p,0,3,x=>Math.Abs(x)>1-1e-9);
                int k=j<0 ? -1 : planes[j].FindIndex(d=>Math.Abs(p[3+j]*1000-d)<1e-5);
                if(k<0) throw new InvalidOperationException("Incorrect shell side or floor position");
                planes[j].RemoveAt(k);
            } else if(s.IsCylinder()) {
                var p=(double[])s.CylinderParams;
                int k=arcs.FindIndex(q=>Math.Abs(q[0]-p[u]*1000)<1e-5 && Math.Abs(q[1]-p[v]*1000)<1e-5 &&
                    Math.Abs(q[2]-p[6]*1000)<1e-5 && Math.Abs(p[3+axis])>1-1e-9);
                if(k<0) throw new InvalidOperationException("Incorrect shell radius or center");
                arcs.RemoveAt(k);
            } else throw new InvalidOperationException("Unexpected shell surface");
        }
        if(planes.Any(list=>list.Count!=0) || arcs.Count!=0)
            throw new InvalidOperationException("Shell faces missing");
        Log("Checked shell sides=4 bottom=1 thickness_mm="+Number(thickness)+" radii_mm="+String.Join(",",radii.Select(Number)));
    }

    static void VerifyShellDrivers(IModelDoc2 m,PlanFeature f,bool edit,double factor,double tolerance) {
        var bounds=Bounds(OneSolid(m));
        CheckShell(m,f,bounds,f.corner_radii_mm,f.thickness_mm);
        var groups=ShellRadii(f);
        for(int i=0;i<=groups.Length;i++) {
            bool wall=i==0;
            string label=wall ? f.name : f.name+"_Round"+i;
            var owner=Tree(m).First(x=>x.Name==label);
            if(owner.GetTypeName2()!=(wall?"Shell":"Fillet") || owner.IsSuppressed() || owner.GetErrorCode()!=0)
                throw new InvalidOperationException("Missing shell driver feature "+label);
            double requested=wall ? f.thickness_mm : groups[i-1];
            var driver=Dimensions(owner).SingleOrDefault(d=>IsDriving(d) &&
                Math.Abs(((IDimension)d.GetDimension2(0)).SystemValue*1000-requested)<1e-5);
            if(driver==null) throw new InvalidOperationException("Missing driving dimension on "+label);
            if(!edit) continue;
            if(!TryDimension(m,driver,factor,tolerance,value=>{
                var radii=f.corner_radii_mm.Select(r=>!wall && r==requested ? value*1000 : r).ToArray();
                CheckShell(m,f,bounds,radii,wall ? value*1000 : f.thickness_mm);
            })) throw new InvalidOperationException("Failed to verify shell parameter "+label);
            CheckShell(m,f,bounds,f.corner_radii_mm,f.thickness_mm);
        }
    }

    static void BoxFillet(IModelDoc2 m, PlanFeature f) {
        var body=OneSolid(m);
        var edges=ArrayOf(body.GetEdges()).Cast<IEdge>().ToArray();
        var faces=ArrayOf(body.GetFaces()).Cast<IFace2>().ToArray();
        var bounds=Bounds(body);
        if(edges.Length!=12 || faces.Length!=6 || !faces.All(x=>((ISurface)x.GetSurface()).IsPlane()))
            throw new InvalidOperationException("A rectangular blank is required");
        var counts=new int[3];
        foreach(var edge in edges) {
            var a=(double[])((IVertex)edge.GetStartVertex()).GetPoint();
            var b=(double[])((IVertex)edge.GetEndVertex()).GetPoint();
            int changed=0;
            for(int i=0;i<3;i++) {
                double span=bounds[i+3]-bounds[i];
                if(span<=2*f.radius_mm || new[]{a[i],b[i]}.Any(x=>
                    Math.Min(Math.Abs(x*1000-bounds[i]),Math.Abs(x*1000-bounds[i+3]))>1e-5))
                    throw new InvalidOperationException("Fillet edge is outside the measured blank");
                if(Math.Abs(a[i]-b[i])>1e-9) { changed++; counts[i]++; }
            }
            if(changed!=1 || !((ICurve)edge.GetCurve()).IsLine())
                throw new InvalidOperationException("Expected axis-aligned straight edges");
        }
        if(counts.Any(x=>x!=4)) throw new InvalidOperationException("Incomplete edge set");
        m.ClearSelection2(true);
        foreach(var edge in edges)
            if(!((IEntity)edge).Select4(true,null)) throw new InvalidOperationException("Round selection failed");
        if(((ISelectionMgr)m.SelectionManager).GetSelectedObjectCount2(-1)!=12)
            throw new InvalidOperationException("Missing selected edges");
        var fillet=m.FeatureManager.FeatureFillet(195,f.radius_mm/1000,0,0,null,null,null) as IFeature;
        CheckNewFeature(m,fillet,f.name);
        CheckRound(m,f.radius_mm);
    }

    static void CheckRound(IModelDoc2 m, double radius) {
        int cylinders=0, balls=0;
        foreach(IFace2 face in ArrayOf(OneSolid(m).GetFaces())) {
            var s=(ISurface)face.GetSurface();
            double r;
            if(s.IsCylinder()) { r=((double[])s.CylinderParams)[6]; cylinders++; }
            else if(s.IsSphere()) { r=((double[])s.SphereParams)[3]; balls++; }
            else if(s.IsPlane()) continue;
            else throw new InvalidOperationException("Unexpected transition surface");
            if(!IsFinite(r) || Math.Abs(r*1000-radius)>1e-5) throw new InvalidOperationException("Wrong round radius");
        }
        Log("round cylinders="+cylinders+" spherical corners="+balls+" R="+Number(radius));
        if(cylinders!=12 || balls!=8) throw new InvalidOperationException("Incomplete rounded corners");
    }

    static IFeature CubicSection(IModelDoc2 m, IMathUtility math, double[][] controls, double floor, string name) {
        double z=controls[0][2];
        var plane=Plane(m,2);
        if(Math.Abs(z)>1e-8) {
            m.ClearSelection2(true);
            if(!plane.Select2(false,0) ||
               m.FeatureManager.InsertRefPlane(8+(z<0?256:0),Math.Abs(z)/1000,0,0,0,0)==null)
                throw new InvalidOperationException("Section datum failed");
            plane=(IFeature)m.FeatureByPositionReverse(0);
            plane.Name=name+"_Plane";
        }
        var sk=BeginProfile(m,plane);
        var p=controls.Select(q=>Local(math,sk,q)).ToArray();
        if(p.Any(q=>Math.Abs(q[2])>1e-8)) throw new InvalidOperationException("Wrong section plane");
        var loop=new[]{p[3],Local(math,sk,P(controls[3][0],floor,z)),Local(math,sk,P(controls[0][0],floor,z)),p[0]};
        m.SketchManager.AddToDB=true;
        try {
            var data=(ISplineParamData)m.SketchManager.CreateSplineParamData();
            data.Dimension=3; data.Order=4; data.Periodic=0; data.ControlPointsCount=4;
            if(!data.SetControlPoints(p.SelectMany(q=>P(q[0],q[1],0)).ToArray()) ||
               !data.SetKnotPoints(new double[]{0,0,0,0,1,1,1,1}) ||
               ArrayOf(m.SketchManager.CreateSplinesByEqnParams2((SplineParamData)data)).Length!=1)
                throw new InvalidOperationException("Cubic section failed");
            for(int i=0;i<3;i++)
                if(m.SketchManager.CreateLine(loop[i][0],loop[i][1],0,loop[i+1][0],loop[i+1][1],0)==null)
                    throw new InvalidOperationException("Section flank failed");
        } finally { m.SketchManager.AddToDB=false; }
        var points=ArrayOf(sk.GetSketchPoints2()).Cast<ISketchPoint>().ToArray();
        foreach(var corner in loop) {
            var match=points.Where(q=>Math.Abs(q.X-corner[0])<1e-9 && Math.Abs(q.Y-corner[1])<1e-9).ToArray();
            if(match.Length==1) continue;
            m.ClearSelection2(true);
            if(match.Length!=2 || !match[0].Select4(false,null) || !match[1].Select4(true,null))
                throw new InvalidOperationException("Ambiguous spline endpoint");
            m.SketchAddConstraints("sgMERGEPOINTS");
        }
        foreach(ISketchSegment segment in ArrayOf(sk.GetSketchSegments())) {
            if(segment.GetType()!=0) continue;
            var line=(ISketchLine)segment;
            var a=(ISketchPoint)line.GetStartPoint2();
            var b=(ISketchPoint)line.GetEndPoint2();
            m.ClearSelection2(true);
            if(!segment.Select4(false,null)) throw new InvalidOperationException("Cannot constrain flank");
            m.SketchAddConstraints(Math.Abs(a.Y-b.Y)<1e-10?"sgHORIZONTAL":"sgVERTICAL");
        }
        var atOrigin=ArrayOf(sk.GetSketchPoints2()).Cast<ISketchPoint>()
            .SingleOrDefault(q=>Math.Abs(q.X)<1e-10 && Math.Abs(q.Y)<1e-10);
        if(atOrigin!=null && atOrigin.Status==2) {
            string origin=Tree(m).First(f=>f.GetTypeName2()=="OriginProfileFeature").Name;
            m.ClearSelection2(true);
            if(!new[]{"Point1","点1"}.Any(n=>m.Extension.SelectByID2(n+"@"+origin,"EXTSKETCHPOINT",0,0,0,false,0,null,0))
               || !atOrigin.Select4(true,null)) throw new InvalidOperationException("Cannot locate section origin");
            m.SketchAddConstraints("sgCOINCIDENT");
        }
        return FinishProfile(m,sk,name,0,true);
    }

    static void HideConstruction(IModelDoc2 m, IFeature datum) {
        m.ClearSelection2(true);
        if(!datum.Select2(false,0)) throw new InvalidOperationException("Cannot select construction "+datum.Name);
        if(datum.GetTypeName2()=="RefPlane") m.BlankRefGeom();
        else m.BlankSketch();
        m.ClearSelection2(true);
    }

    static void SplineLoft(IModelDoc2 m, IMathUtility math, PlanFeature f) {
        var a=CubicSection(m,math,f.sections[0],f.floor_mm,f.name+"_A");
        var b=CubicSection(m,math,f.sections[1],f.floor_mm,f.name+"_B");
        m.ClearSelection2(true);
        if(!a.Select2(false,1) || !b.Select2(true,1)) throw new InvalidOperationException("Section selection failed");
        var loft=m.FeatureManager.InsertProtrusionBlend2(false,true,false,1,0,0,1,1,true,true,false,0,0,0,true,false,true,0);
        CheckNewFeature(m,loft,f.name);
        foreach(var plane in Tree(m).Where(x=>x.GetTypeName2()=="RefPlane" &&
            (x.Name==f.name+"_A_Plane" || x.Name==f.name+"_B_Plane")).ToArray())
            HideConstruction(m,plane);
    }

    static void ObliqueCut(IModelDoc2 m, IMathUtility math, PlanFeature f) {
        double[] n=f.normal;
        int axis=Enumerable.Range(0,3).OrderByDescending(i=>Math.Abs(n[i])).First();
        var basis=Plane(m,axis);
        var guide=BeginProfile(m,basis);
        double[] hinge=P(0,0,0);
        int u=(axis+1)%3, v=(axis+2)%3;
        hinge[u]=-n[v]; hinge[v]=n[u];
        double scale=10/Math.Sqrt(Dot(hinge,hinge));
        double[] end=Local(math,guide,hinge.Select(x=>x*scale).ToArray());
        ISketchSegment line;
        m.SketchManager.AddToDB=true;
        try { line=(ISketchSegment)m.SketchManager.CreateLine(0,0,0,end[0],end[1],0); }
        finally { m.SketchManager.AddToDB=false; }
        if(line==null) throw new InvalidOperationException("Hinge creation failed");
        var hingeSketch=FinishProfile(m,guide,f.name+"_Hinge",1023);
        m.ClearSelection2(true);
        var data=((ISelectionMgr)m.SelectionManager).CreateSelectData();
        data.Mark=1;
        if(!basis.Select2(false,0) || !line.Select4(true,data))
            throw new InvalidOperationException("Hinge selection failed");
        double angle=Math.Acos(Math.Abs(n[axis]));
        var rp=m.FeatureManager.InsertRefPlane(16,angle,4,0,0,0) as IRefPlane;
        if(rp==null) throw new InvalidOperationException("Inclined plane creation failed");
        var datum=(IFeature)m.FeatureByPositionReverse(0);
        datum.Name=f.name+"_Plane";
        var transform=(double[])rp.Transform.ArrayData;
        if(Math.Abs(Dot(n,transform.Skip(6).Take(3).ToArray()))<1-1e-9) {
            var tilt=(IDimension)Dimensions(datum).Single(IsDriving).GetDimension2(0);
            if(tilt.SetSystemValue3(Math.PI-angle,1,null)!=0 || !m.ForceRebuild3(false))
                throw new InvalidOperationException("Could not orient the angled plane");
        }
        var sk=BeginProfile(m,datum);
        double[] normal=Normal(math,sk), local=Local(math,sk,f.start_mm);
        double align=Dot(normal,n);
        Log("Oblique normal="+String.Join(",",normal.Select(Number))+" align="+Number(align));
        if(Math.Abs(align)<1-1e-9) throw new InvalidOperationException("Incorrect oblique datum orientation");
        m.SketchManager.AddToDB=true;
        try {
            if(m.SketchManager.CreateCircleByRadius(local[0],local[1],0,f.radius_mm/1000)==null)
                throw new InvalidOperationException("Bore profile failed");
        } finally { m.SketchManager.AddToDB=false; }
        var profile=FinishProfile(m,sk,f.name+"_Profile",0);
        if(!profile.Select2(false,0)) throw new InvalidOperationException("Bore selection failed");
        var cut=m.FeatureManager.FeatureCut4(true,false,align>0,f.end_condition=="through_all"?1:0,0,
            f.length_mm/1000,0,false,false,false,false,0,0,false,false,false,false,false,true,true,false,false,false,
            Math.Abs(local[2])>1e-12?3:0,Math.Abs(local[2]),local[2]<0,false);
        CheckNewFeature(m,cut,f.name);
        HideConstruction(m,datum);
        HideConstruction(m,hingeSketch);
    }

    static void BuildExtrusion(IModelDoc2 model, IMathUtility math, string label, int axis,
            double low, double high, bool cut, double[][][] polygons, double[][] circles,
            string fromFace=null, int direction=0, string endCondition=null) {
        model.ClearSelection2(true);
        bool attached=!String.IsNullOrEmpty(fromFace);
        double faceCoordinate=0;
        if(attached) {
            var body=OneSolid(model);
            double x,y,z;
            var vector=new double[3]; vector[axis]=fromFace=="max" ? 1 : -1;
            if(!body.GetExtremePoint(vector[0],vector[1],vector[2],out x,out y,out z))
                throw new Exception("Cannot measure exterior datum face");
            faceCoordinate=new[]{x,y,z}[axis];
            var support=ArrayOf(body.GetFaces()).Cast<IFace2>().FirstOrDefault(face=>{
                var surface=(ISurface)face.GetSurface();
                if(!surface.IsPlane()) return false;
                var p=(double[])surface.PlaneParams;
                return Math.Abs(p[axis])>0.999999 && Math.Abs(p[3+axis]-faceCoordinate)<1e-7;
            });
            if(support==null || !((IEntity)support).Select4(false,null))
                throw new Exception("Cannot select exterior planar datum " + label);
        } else if(!Plane(model,axis).Select2(false,0)) throw new Exception("Cannot select base plane for " + label);
        model.SketchManager.InsertSketch(true);
        var sketch=(ISketch)model.SketchManager.ActiveSketch;
        if(sketch==null) throw new Exception("Cannot start sketch " + label);
        var normal=Normal(math,sketch);
        if(Math.Abs(normal[axis])<0.999999) throw new Exception("Wrong sketch plane " + label);
        model.SketchManager.AddToDB=true;
        try {
            foreach(var polygon in polygons) {
                var lines = new List<ISketchLine>();
                var points = polygon.Select(point=>Local(math,sketch,point)).ToArray();
                for(int i=0;i<points.Length;i++) {
                    var a=points[i]; var b=points[(i+1)%points.Length];
                    var segment=model.SketchManager.CreateLine(a[0],a[1],0,b[0],b[1],0);
                    if(segment==null) throw new Exception("Could not create line " + label);
                    lines.Add((ISketchLine)segment);
                }
                for(int i=0;i<lines.Count;i++) {
                    var end=lines[i].GetEndPoint2();
                    var nextStart=lines[(i+1)%lines.Count].GetStartPoint2();
                    if (Object.ReferenceEquals(end,nextStart)) continue;
                    model.ClearSelection2(true);
                    if (!((ISketchPoint)end).Select4(false,null) || !((ISketchPoint)nextStart).Select4(true,null))
                        throw new Exception("Could not select adjoining endpoints " + label);
                    model.SketchAddConstraints("sgMERGEPOINTS");
                }
            }
            foreach(var circle in circles) {
                var world=P(circle[0],circle[1],circle[2]);
                if(attached) world[axis]=faceCoordinate*1000;
                var p=Local(math,sketch,world);
                if(model.SketchManager.CreateCircleByRadius(p[0],p[1],0,circle[3]/1000)==null)
                    throw new Exception("Could not create circle " + label);
            }
        } finally { model.SketchManager.AddToDB=false; }
        string origin=Tree(model).First(f=>f.GetTypeName2()=="OriginProfileFeature").Name;
        model.ClearSelection2(true);
        foreach(string point in new[]{"Point1","点1"}) {
            if(model.Extension.SelectByID2(point+"@"+origin,"EXTSKETCHPOINT",0,0,0,false,6,null,0)) break;
        }
        var empty=new DispatchWrapper(null);
        int defined=model.SketchManager.FullyDefineSketch(true,true,1023,true,1,empty,1,empty,1,1);
        int state=sketch.GetConstrainedStatus();
        Log(label + " define code=" + defined + " state=" + state);
        if(state!=3) throw new Exception("Sketch not fully defined for " + label);
        var profile=(IFeature)sketch;
        model.ClearSelection2(true);
        model.SketchManager.InsertSketch(true);
        profile.Name=label+"草图";
        if(!profile.Select2(false,0)) throw new Exception("Cannot select generated profile " + label);
        int sign=direction==0 ? 1 : direction;
        bool reversed = cut ? normal[axis]*sign>0 : normal[axis]*sign<0;
        double depth = (high-low)/1000;
        double start = attached ? 0 : low/1000*normal[axis];
        int startMode = Math.Abs(start)>1e-12 ? 3 : 0;
        IFeature feature;
        if(cut) {
            feature=model.FeatureManager.FeatureCut4(true,false,reversed,endCondition=="through_all" ? 1 : 0,0,depth,0,
                false,false,false,false,0,0,false,false,false,false,false,true,true,false,false,false,
                startMode,Math.Abs(start),start<0,false);
        } else {
            feature=model.FeatureManager.FeatureExtrusion3(true,false,reversed,0,0,depth,0,
                false,false,false,false,0,0,false,false,false,false,true,false,true,
                startMode,Math.Abs(start),start<0);
        }
        if(feature==null) throw new Exception("Feature creation failed: "+label+" normal="+normal[axis]+" start="+start);
        feature.Name=label;
        Log("Created " + label + " type=" + feature.GetTypeName2() + " error=" + feature.GetErrorCode());
        if(feature.GetErrorCode()!=0) throw new Exception("Feature reports a rebuild error: " + label);
        var bodies=ArrayOf(((IPartDoc)model).GetBodies2(0,false));
        Log("Feature solids=" + bodies.Length + " volume_mm3=" + model.Extension.CreateMassProperty().Volume*1e9);
        if(bodies.Length!=1) throw new Exception("Unexpected number of solids after " + label);
    }

    static bool IsFinite(double value) {
        return !Double.IsNaN(value) && !Double.IsInfinity(value);
    }

    static void CheckPoint(double[] point, int size, int axis) {
        if (point==null || point.Length!=size || point.Any(value=>!IsFinite(value)) || Math.Abs(point[axis])>1e-7)
            throw new ArgumentException("Sketch coordinates must lie on the chosen base plane, in mm");
    }

    static void SavePart(IModelDoc2 model, string destination) {
        if (File.Exists(destination)) throw new IOException("Destination already exists: " + destination);
        int errors=0, warnings=0;
        bool saved=model.Extension.SaveAs(destination,0,1,null,ref errors,ref warnings);
        Log("SaveAs=" + saved + " errors=" + errors + " warnings=" + warnings);
        if (!saved || errors!=0 || !File.Exists(destination) || new FileInfo(destination).Length==0)
            throw new IOException("SLDPRT save failed");
    }

    static Plan RebuildFromPlan(ISldWorks app, string source, string destination, string template) {
        var plan=new JavaScriptSerializer().Deserialize<Plan>(File.ReadAllText(source));
        if(plan==null || plan.features==null || plan.features.Length==0 || plan.features.Any(f=>f==null) || plan.features[0].cut)
            throw new ArgumentException("The plan needs at least one feature, starting with a boss extrusion");
        var names=new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        foreach(var feature in plan.features) {
            if(String.IsNullOrWhiteSpace(feature.name) || !names.Add(feature.name))
                throw new ArgumentException("Use unique, non-empty feature names");
            if(feature.kind=="open_shell") {
                if(!feature.cut || plan.features.Length!=2 || feature!=plan.features[1] ||
                   feature.axis<0 || feature.axis>2 || (feature.direction!=1 && feature.direction!=-1) ||
                   !IsFinite(feature.thickness_mm) || feature.thickness_mm<=0 ||
                   feature.corner_radii_mm==null || feature.corner_radii_mm.Length!=4 ||
                   feature.corner_radii_mm.Any(r=>!IsFinite(r) || (r!=0 && r<=feature.thickness_mm)))
                    throw new ArgumentException("Invalid constant thickness shell");
                continue;
            }
            if(feature.kind=="box_fillet") {
                if(feature.cut || plan.features.Length!=2 || feature!=plan.features[1] ||
                   !IsFinite(feature.radius_mm) || feature.radius_mm<=0)
                    throw new ArgumentException("Invalid box fillet");
                continue;
            }
            if(feature.kind=="spline_loft") {
                var sections=feature.sections;
                if(feature.cut || plan.features.Length!=1 || !IsFinite(feature.floor_mm) ||
                   sections==null || sections.Length!=2 || sections.Any(a=>a==null || a.Length!=4 ||
                   a.Any(q=>q==null || q.Length!=3 || !q.All(IsFinite) || q[1]<=feature.floor_mm)) ||
                   sections[1][0][2]<=sections[0][0][2])
                    throw new ArgumentException("Invalid cubic loft");
                foreach(var section in sections)
                    for(int j=0;j<4;j++)
                        if(section[j][2]!=section[0][2] || section[j][0]!=sections[0][j][0] ||
                            (j>0 && section[j][0]<=section[j-1][0]))
                            throw new ArgumentException("Incompatible loft sections");
                continue;
            }
            if(feature.kind=="oblique_cut") {
                if(!feature.cut || feature.normal==null || feature.start_mm==null ||
                   feature.normal.Length!=3 || feature.start_mm.Length!=3 ||
                   !feature.normal.All(IsFinite) || !feature.start_mm.All(IsFinite) ||
                   Math.Abs(Dot(feature.normal,feature.normal)-1)>1e-8 || feature.normal.Max(x=>Math.Abs(x))>1-1e-12 ||
                   !IsFinite(feature.radius_mm) || feature.radius_mm<=0 || !IsFinite(feature.length_mm) || feature.length_mm<=0 ||
                   (feature.end_condition!="blind" && feature.end_condition!="through_all"))
                    throw new ArgumentException("Invalid oblique bore");
                continue;
            }
            if(!String.IsNullOrEmpty(feature.kind)) throw new ArgumentException("Unsupported native feature kind");
            if(feature.axis<0 || feature.axis>2 || !IsFinite(feature.low) || !IsFinite(feature.high) || feature.high<=feature.low)
                throw new ArgumentException("A feature must have a valid axis and high > low");
            feature.polygons=feature.polygons ?? new double[0][][];
            feature.circles=feature.circles ?? new double[0][];
            if(feature.direction!=0 && feature.direction!=1 && feature.direction!=-1)
                throw new ArgumentException("Cut direction must be -1 or +1");
            if(feature.direction!=0 && String.IsNullOrEmpty(feature.from_face))
                throw new ArgumentException("Directed cuts require an exterior datum face");
            if(!String.IsNullOrEmpty(feature.from_face) &&
               (!feature.cut || (feature.from_face!="min" && feature.from_face!="max") || feature.polygons.Length!=0 || feature.direction==0))
                throw new ArgumentException("Exterior face attachment requires a directed circular cut");
            if(!String.IsNullOrEmpty(feature.end_condition) && feature.end_condition!="blind" && feature.end_condition!="through_all")
                throw new ArgumentException("Unknown cut end condition");
            if(feature.end_condition=="through_all" && (!feature.cut || String.IsNullOrEmpty(feature.from_face)))
                throw new ArgumentException("Through-all needs an exterior face attached cut");
            if(feature.polygons.Length+feature.circles.Length==0)
                throw new ArgumentException("A feature must have at least one sketch contour");
            foreach(var polygon in feature.polygons) {
                if(polygon==null || polygon.Length<3) throw new ArgumentException("A polygon needs three or more vertices");
                foreach(var point in polygon) CheckPoint(point,3,feature.axis);
            }
            foreach(var circle in feature.circles) {
                CheckPoint(circle,4,feature.axis);
                if(circle[3]<=0) throw new ArgumentException("Circle radius must be positive");
            }
        }
        if(String.IsNullOrWhiteSpace(template)) {
            template=app.GetUserPreferenceStringValue((int)swUserPreferenceStringValue_e.swDefaultTemplatePart);
            if(!File.Exists(template)) template=app.GetDocumentTemplate(1,"",0,0,0);
        }
        if(!File.Exists(template)) throw new ArgumentException("Set -Template to a valid SolidWorks .prtdot");
        var model=(IModelDoc2)app.NewDocument(template,0,0,0);
        if(model==null) throw new InvalidOperationException("Could not open the part template");
        try {
            var math=(IMathUtility)app.GetMathUtility();
            foreach(var feature in plan.features) {
                if(feature.kind=="oblique_cut") ObliqueCut(model,math,feature);
                else if(feature.kind=="open_shell") OpenShell(model,feature);
                else if(feature.kind=="box_fillet") BoxFillet(model,feature);
                else if(feature.kind=="spline_loft") SplineLoft(model,math,feature);
                else BuildExtrusion(model,math,feature.name,feature.axis,feature.low,feature.high,feature.cut,feature.polygons,feature.circles,
                    feature.from_face,feature.direction,feature.end_condition);
            }
            CheckEditable(model);
            model.ClearSelection2(true);
            model.ShowNamedView2("",7);
            model.ViewZoomtofit2();
            Audit(model);
            SavePart(model,destination);
        } finally { CloseTaskDocument(app,model); }
        return plan;
    }

    static void VerifySpecialFeatures(IModelDoc2 m,Plan plan,bool testRadius,double factor,double tolerance) {
        if(plan==null) return;
        foreach(var f in plan.features.Where(x=>!String.IsNullOrEmpty(x.kind))) {
            if(f.kind=="open_shell") {
                VerifyShellDrivers(m,f,testRadius,factor,tolerance);
                continue;
            }
            string expected=f.kind=="oblique_cut"?"ICE":f.kind=="spline_loft"?"Blend":"Fillet";
            var actual=Tree(m).FirstOrDefault(x=>x.Name==f.name);
            if(actual==null || actual.GetTypeName2()!=expected || actual.IsSuppressed() || actual.GetErrorCode()!=0)
                throw new InvalidOperationException("Native feature missing or changed after reopen: "+f.name);
            Log("Reopened "+f.name+" type="+expected);
            if(f.kind=="box_fillet") {
                CheckRound(m,f.radius_mm);
                if(testRadius) {
                    var radius=Dimensions(actual).FirstOrDefault(d=>IsDriving(d) &&
                        Math.Abs(((IDimension)d.GetDimension2(0)).SystemValue*1000-f.radius_mm)<1e-5);
                    if(radius==null || !TryDimension(m,radius,factor,tolerance))
                        throw new InvalidOperationException("Fillet driver edit failed");
                    CheckRound(m,f.radius_mm);
                }
            } else if(f.kind=="oblique_cut") {
                var plane=Tree(m).First(x=>x.Name==f.name+"_Plane" && x.GetTypeName2()=="RefPlane");
                var parentNames=ArrayOf(plane.GetParents()).Cast<IFeature>().Select(x=>x.Name).ToArray();
                Log("Datum "+plane.Name+" parents="+String.Join(",",parentNames));
                if(!parentNames.Contains(f.name+"_Hinge") || plane.IsSuppressed() || plane.GetErrorCode()!=0)
                    throw new InvalidOperationException("Oblique datum lost its sketch reference");
                var rp=(IRefPlane)plane.GetSpecificFeature2();
                var n=((double[])rp.Transform.ArrayData).Skip(6).Take(3).ToArray();
                if(Math.Abs(Dot(n,f.normal))<1-1e-9) throw new InvalidOperationException("Bore axis changed");
                bool found=false;
                foreach(IFace2 face in ArrayOf(OneSolid(m).GetFaces())) {
                    var surface=(ISurface)face.GetSurface();
                    if(!surface.IsCylinder()) continue;
                    var p=(double[])surface.CylinderParams;
                    var delta=Enumerable.Range(0,3).Select(i=>p[i]*1000-f.start_mm[i]).ToArray();
                    var off=Dot(delta,f.normal);
                    if(Math.Abs(p[6]*1000-f.radius_mm)<=1e-5 &&
                       Math.Abs(Dot(p.Skip(3).Take(3).ToArray(),f.normal))>=1-1e-9 &&
                       Enumerable.Range(0,3).All(i=>Math.Abs(delta[i]-off*f.normal[i])<1e-5)) found=true;
                }
                if(!found) throw new InvalidOperationException("No cylinder at the planned oblique axis");
            } else {
                foreach(string suffix in new[]{"_A","_B"}) {
                    var sketch=(ISketch)Sketches(m).Single(x=>x.Name==f.name+suffix).GetSpecificFeature2();
                    if(ArrayOf(sketch.GetSketchSegments()).Cast<ISketchSegment>().Count(x=>x.GetType()==3)!=1)
                        throw new InvalidOperationException("Cubic section was not preserved");
                }
            }
        }
    }

    static IBody2 OneSolid(IModelDoc2 model) {
        var solidBodies=ArrayOf(((IPartDoc)model).GetBodies2(0,false));
        var surfaceBodies=ArrayOf(((IPartDoc)model).GetBodies2(1,false));
        if(solidBodies.Length!=1 || surfaceBodies.Length!=0)
            throw new InvalidOperationException("Expected one closed solid and no surface bodies");
        var body=(IBody2)solidBodies[0];
        if(body.Check2()!=0) throw new InvalidOperationException("Solid body check failed");
        return body;
    }

    static IFeature[] Sketches(IModelDoc2 model) {
        return Tree(model).Where(f=>f.GetTypeName2()=="ProfileFeature" || f.GetTypeName2()=="3DProfileFeature")
            .GroupBy(f=>f.Name).Select(group=>group.First()).ToArray();
    }

    // A reference plane's angle can also appear in the child sketch's
    // display list. It is a model dimension, not a driver of the profile.
    static bool BelongsToSketch(string id,string sketch) {
        return !String.IsNullOrWhiteSpace(id) && (!id.Contains("@") ||
            String.Equals(id.Split('@')[1],sketch,StringComparison.OrdinalIgnoreCase));
    }

    static IEnumerable<IDisplayDimension> Dimensions(IFeature feature) {
        bool sketch=feature.GetTypeName2()=="ProfileFeature" || feature.GetTypeName2()=="3DProfileFeature";
        for(var display=feature.GetFirstDisplayDimension() as IDisplayDimension;display!=null;display=feature.GetNextDisplayDimension(display) as IDisplayDimension)
            if(!sketch || BelongsToSketch(display.GetNameForSelection(),feature.Name)) yield return display;
    }

    static bool IsDriving(IDisplayDimension display) {
        return display.GetDimension2(0).DrivenState==(int)swDimensionDrivenState_e.swDimensionDriving;
    }

    static void CheckSketches(IModelDoc2 model) {
        var sketches=Sketches(model);
        if(sketches.Length==0) throw new InvalidOperationException("No editable modeling sketches");
        foreach(var feature in sketches) {
            var sketch=(ISketch)feature.GetSpecificFeature2();
            if(sketch.GetConstrainedStatus()!=3) throw new InvalidOperationException("Sketch not fully defined: " + feature.Name);
            if(ArrayOf(sketch.RelationManager.GetRelations(0)).Cast<ISketchRelation>().Any(r=>new[]{17,70,74}.Contains(r.GetRelationType())))
                throw new InvalidOperationException("Fixed relation remains: " + feature.Name);
            if(!Dimensions(feature).Any(IsDriving)) throw new InvalidOperationException("No driving dimensions: " + feature.Name);
            var owner=feature.GetOwnerFeature() as IFeature;
            var consumers=(owner==null ? ArrayOf(feature.GetChildren()).Cast<IFeature>() : new[]{owner})
                .Where(f=>f.GetTypeName2()!="ProfileFeature" && f.GetTypeName2()!="3DProfileFeature" && !f.IsSuppressed()).ToArray();
            if(consumers.Length==0) throw new InvalidOperationException("Sketch has no active consumer: " + feature.Name);
            if(consumers.Any(f=>f.GetErrorCode()!=0)) throw new InvalidOperationException("Sketch feature failed to rebuild: " + feature.Name);
        }
        Log("Verified fully defined sketches=" + sketches.Length);
    }

    static void CheckEditable(IModelDoc2 model) {
        if(!model.ForceRebuild3(false)) throw new InvalidOperationException("SolidWorks rebuild failed");
        if(Tree(model).Any(f=>f.Is3DInterconnectFeature || (!f.IsSuppressed() && IsImported(f))))
            throw new InvalidOperationException("An imported solid or 3D Interconnect link remains");
        OneSolid(model);
        CheckSketches(model);
    }

    static bool IsImported(IFeature feature) {
        string type=feature.GetTypeName2();
        return type=="BaseBody" || type=="MBimport" || type=="Imported";
    }

    static double Volume(IModelDoc2 model) {
        double volume=model.Extension.CreateMassProperty().Volume*1e9;
        if(!IsFinite(volume) || volume<=0) throw new InvalidOperationException("Invalid solid volume measurement");
        return volume;
    }

    static double[] Bounds(IBody2 body) {
        var bounds=new double[6];
        for(int i=0; i<bounds.Length; i++) {
            var axis=new double[3];
            axis[i%3]=i<3 ? -1 : 1;
            double x,y,z;
            if(!body.GetExtremePoint(axis[0],axis[1],axis[2],out x,out y,out z))
                throw new InvalidOperationException("Could not measure body bounds");
            bounds[i]=new[]{x,y,z}[i%3]*1000;
            if(!IsFinite(bounds[i])) throw new InvalidOperationException("Invalid body bounds measurement");
        }
        return bounds;
    }

    static void CompareBodies(IModelDoc2 result, IModelDoc2 baseline, double volumeTolerance, double boundsTolerance) {
        IBody2 first=OneSolid(result), second=OneSolid(baseline);
        double volumeDelta=Math.Abs(Volume(result)-Volume(baseline));
        double boundsDelta=Bounds(first).Zip(Bounds(second),(a,b)=>Math.Abs(a-b)).Max();
        Log("Volume delta mm3=" + volumeDelta + " max bounds delta mm=" + boundsDelta);
        if(volumeDelta>volumeTolerance || boundsDelta>boundsTolerance)
            throw new InvalidOperationException("Solid does not match the geometric baseline");
        foreach(var pair in new[]{new[]{first,second},new[]{second,first}}) {
            double residual=DifferenceVolume(pair[0],pair[1]);
            if(residual>volumeTolerance) throw new InvalidOperationException("Geometric difference exceeds tolerance");
        }
    }

    static double DifferenceVolume(IBody2 first, IBody2 second) {
        int error;
        var copy=(IBody2)first.Copy();
        var other=(IBody2)second.Copy();
        if(copy==null || other==null) throw new InvalidOperationException("Could not copy bodies for comparison");
        var difference=ArrayOf(copy.Operations2((int)swBodyOperationType_e.SWBODYCUT,other,out error));
        if(error!=0 && error!=(int)swBodyOperationError_e.swBodyOperationEmptyBody)
            throw new InvalidOperationException("Boolean comparison failed: " + error);
        double residual=0;
        foreach(IBody2 body in difference) {
            var properties=body.GetMassProperties(1.0) as double[];
            if(properties==null || properties.Length<4 || !IsFinite(properties[3]))
                throw new InvalidOperationException("Invalid Boolean difference volume measurement");
            residual+=Math.Abs(properties[3])*1e9;
        }
        if(!IsFinite(residual)) throw new InvalidOperationException("Invalid Boolean difference volume measurement");
        Log("Boolean difference fragments=" + difference.Length + " residual mm3=" + residual);
        return residual;
    }

    static bool TryDimension(IModelDoc2 model, IDisplayDimension display, double factor, double volumeTolerance,
                             System.Action<double> checkEdited=null) {
        string name=display.GetNameForSelection();
        var dimension=(IDimension)display.GetDimension2(0);
        double oldValue=((double[])dimension.GetSystemValue3(1,null))[0];
        if(!IsFinite(oldValue) || oldValue==0) return false;
        var original=(IBody2)OneSolid(model).Copy();
        if(original==null) throw new InvalidOperationException("Could not preserve the solid before the edit test");
        double requested=oldValue*factor;
        double valueTolerance=Math.Max(1e-12,Math.Abs(oldValue)*1e-9);
        try {
            if(dimension.SetSystemValue3(requested,1,null)!=0 || !model.ForceRebuild3(false))
                return false;
            double actual=((double[])dimension.GetSystemValue3(1,null))[0];
            if(!IsFinite(actual) || Math.Abs(actual-requested)>valueTolerance) return false;
            var changed=OneSolid(model);
            CheckSketches(model);
            if(checkEdited!=null) checkEdited(actual);
            // Moving a hole changes the shape while leaving the total volume unchanged.
            double delta=DifferenceVolume(original,changed)+DifferenceVolume(changed,original);
            if(delta<=1e-6) return false;
            Log("Edit verified " + name + ", symmetric solid difference mm3=" + delta);
            return true;
        } catch(InvalidOperationException) {
            return false;
        } finally {
            if(dimension.SetSystemValue3(oldValue,1,null)!=0 || !model.ForceRebuild3(false))
                throw new InvalidOperationException("Scratch edit could not be restored");
            double restored=((double[])dimension.GetSystemValue3(1,null))[0];
            var restoredBody=OneSolid(model);
            CheckSketches(model);
            if(!IsFinite(restored) || Math.Abs(restored-oldValue)>valueTolerance ||
                Math.Max(DifferenceVolume(original,restoredBody),DifferenceVolume(restoredBody,original))>volumeTolerance)
                throw new InvalidOperationException("Scratch edit could not be restored");
        }
    }

    static void TestDimension(IModelDoc2 model, string name, double factor, double volumeTolerance) {
        bool automatic=name=="__auto__";
        string owner=!automatic && name.Contains("@") ? name.Substring(name.IndexOf('@')+1) : null;
        var names=Sketches(model).Reverse()
            .Where(f=>owner==null || String.Equals(f.Name,owner,StringComparison.OrdinalIgnoreCase))
            .SelectMany(Dimensions).Where(IsDriving).Select(d=>d.GetNameForSelection())
            .Where(n=>automatic || String.Equals(n,name,StringComparison.OrdinalIgnoreCase))
            .Distinct().Take(automatic ? 8 : 1).ToArray();
        if(!automatic) {
            if(names.Length==0)
                throw new InvalidOperationException("Driving dimension not found: " + name + ". Use Audit to list dimension names.");
        }
        foreach(string candidate in names) {
            string candidateOwner=candidate.Contains("@") ? candidate.Substring(candidate.IndexOf('@')+1) : null;
            // Resolve again after a previous edit/rebuild; do not reuse a stale
            // display-dimension proxy or enumerate unrelated engraving sketches.
            var display=Sketches(model)
                .Where(f=>candidateOwner==null || String.Equals(f.Name,candidateOwner,StringComparison.OrdinalIgnoreCase))
                .SelectMany(Dimensions)
                .First(d=>String.Equals(d.GetNameForSelection(),candidate,StringComparison.OrdinalIgnoreCase));
            if(TryDimension(model,display,factor,volumeTolerance)) {
                CheckEditable(model);
                return;
            }
            Log("No valid solid change from edit test: " + candidate);
        }
        throw new InvalidOperationException("No tested dimension produced a valid solid change. Choose a representative driver with -EditDimension.");
    }

    static void Preview(ISldWorks app, IModelDoc2 model, string path) {
        Activate(app,model);
        // In small hidden windows the default view can put most of the part
        // outside SaveBMP's frame. Resize only the task document.
        var view=(IModelView)model.ActiveView;
        if(!app.Visible && view!=null) {
            view.FrameState=0;
            view.FrameWidth=1620;
            view.FrameHeight=1040;
        }
        model.ClearSelection2(true);
        model.ShowNamedView2("",7);
        model.ViewZoomtofit2();
        model.GraphicsRedraw2();
        if(!model.SaveBMP(path,1600,1000) || !File.Exists(path))
            throw new IOException("Could not save validation preview");
    }

    static void Activate(ISldWorks app,IModelDoc2 model) {
        int error=0;
        app.ActivateDoc3(model.GetTitle(),false,0,ref error);
        var active=(IModelDoc2)app.ActiveDoc;
        if(active==null || !Object.ReferenceEquals(active,model))
            throw new InvalidOperationException("Could not activate the task document: " + model.GetTitle());
    }

    static IModelDoc2 Open(ISldWorks app,string path,bool allowStep) {
        if(app.GetOpenDocumentByName(path)!=null) throw new InvalidOperationException("Use a closed working copy: " + path);
        int error=0, warning=0;
        IModelDoc2 model=null;
        bool part=path.EndsWith(".sldprt",StringComparison.OrdinalIgnoreCase);
        if(part) {
            model=app.OpenDoc6(path,1,3,"",ref error,ref warning);
            Log("SLDPRT open error=" + error + " warnings=" + warning);
        } else if(allowStep) {
            var data=app.GetImportFileData(path);
            model=app.LoadFile4(path,"r",data,ref error);
            Log("STEP LoadFile4 error=" + error);
            if(model==null) {
                var spec=(IDocumentSpecification)app.GetOpenDocSpec(path);
                spec.DocumentType=1;
                spec.Silent=true;
                model=app.OpenDoc7(spec);
                error=spec.Error;
                Log("STEP OpenDoc7 error=" + error);
            }
        }
        if(model==null) throw new InvalidOperationException("Could not open part. If STEP API import failed, use the desktop to save an imported SLDPRT copy.");
        if(part && !String.Equals(Path.GetFullPath(model.GetPathName()),path,StringComparison.OrdinalIgnoreCase))
            throw new InvalidOperationException("SolidWorks returned an already open document with a different path");
        if(model.GetType()!=1 || error!=0) {
            app.CloseDoc(model.GetTitle());
            throw new InvalidOperationException("Source did not open as a valid SolidWorks part");
        }
        return model;
    }

    static void ExportSpecialStep(IModelDoc2 model,Plan plan,string source) {
        if(plan==null || !plan.features.Any(f=>!String.IsNullOrEmpty(f.kind))) return;
        string step=Path.Combine(Path.GetDirectoryName(source),"native-export.step");
        if(File.Exists(step)) throw new IOException("Native STEP already exists");
        model.ClearSelection2(true);
        int errors=0,warnings=0;
        bool saved=model.Extension.SaveAs(step,0,3,null,ref errors,ref warnings);
        Log("Native STEP errors="+errors+" warnings="+warnings);
        if(!saved || errors!=0 || !File.Exists(step) || new FileInfo(step).Length==0)
            throw new IOException("Could not export reopened native solid");
        Log("native_export=native-export.step");
    }

    public static void Run(string mode,string source,string destination,string baseline,string template,
        double volumeTolerance,double boundsTolerance,string editDimension,double editFactor,string preview) {
        var app=Connect();
        if(mode=="Probe") return;
        Plan plan=null;
        if(mode=="Rebuild" || mode=="RebuildValidate") {
            plan=RebuildFromPlan(app,source,destination,template);
            if(mode=="Rebuild") return;
            source=destination;
            mode="Validate";
        }
        var model=Open(app,source,mode=="Prepare");
        try {
            Activate(app,model);
            switch(mode) {
                case "Prepare":
                    OneSolid(model);
                    foreach(var feature in Tree(model).Where(f=>f.Is3DInterconnectFeature).ToArray()) {
                        int result=feature.BreakLink(false,true);
                        Log("BreakLink=" + result);
                        if(result!=0) throw new InvalidOperationException("Could not detach copied imported solid");
                    }
                    if(Tree(model).Any(f=>f.Is3DInterconnectFeature) || !Tree(model).Any(IsImported))
                        throw new InvalidOperationException("Independent import feature was not created");
                    OneSolid(model);
                    Audit(model);
                    SavePart(model,destination);
                    break;
                case "Define":
                    DefineSketches(model);
                    CheckEditable(model);
                    Audit(model);
                    SavePart(model,destination);
                    break;
                case "Audit":
                    Audit(model,true);
                    break;
                case "Validate":
                    CheckEditable(model);
                    var reference=Open(app,baseline,false);
                    try { CompareBodies(model,reference,volumeTolerance,boundsTolerance); }
                    finally { CloseTaskDocument(app,reference); }
                    Activate(app,model);
                    ExportSpecialStep(model,plan,source);
                    VerifySpecialFeatures(model,plan,true,editFactor,volumeTolerance);
                    TestDimension(model,String.IsNullOrWhiteSpace(editDimension) ? "__auto__" : editDimension,editFactor,volumeTolerance);
                    VerifySpecialFeatures(model,plan,false,editFactor,volumeTolerance);
                    if(!String.IsNullOrWhiteSpace(preview)) Preview(app,model,preview);
                    Audit(model, finalReview:true);
                    break;
            }
        } finally { CloseTaskDocument(app,model); }
    }
}
