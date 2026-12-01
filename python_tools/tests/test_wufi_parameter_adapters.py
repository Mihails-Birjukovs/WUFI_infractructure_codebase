"""Synthetic adapter fixtures; no installed WUFI or private model data."""
from pathlib import Path
from tempfile import TemporaryDirectory
from dataclasses import replace
from xml.sax.saxutils import escape
import json
import unittest
import zipfile
import subprocess
from datetime import datetime
from unittest.mock import patch
from python_tools import wufi_qualified_optimizer as Q
from python_tools import wufi_parameter_adapters as A
from python_tools import wufi_evaluation as N
from python_tools import wufi_project_serializer as S

def table(fid,axis,ys):
    return (f'<Function id="{fid}"><Generated>FALSE</Generated>'
            f'<Items Count="2" xunit="{axis}" yunit="kg/m³">'
            f'<Item Index="1" x="0" y="0"/><Item Index="2" x="{1 if fid==1 else 100}" y="{ys}"/>'
            '</Items></Function>')

def layer(k,t,full=False,monitored=False):
    material=('<Scalars><Scalar name="Reference Water Content" value=""/>'
              '<Scalar name="Typical Built-In Moisture" value=""/>'
              '<Scalar name="Free Water Saturation" value="100"/>'
              '<Scalar name="Porosity" value="0.5"/></Scalars><Functions>'
              +table(1," - ",100)+table(2,"kg/m³",1)+table(3,"kg/m³",2)+table(4,"kg/m³",3)
              +'</Functions>') if full else ""
    return (f'<Layer Index="{k}"><Scalars><Scalar name="Thickness" value="{t}"/>'
            '<Scalar name="InitialWC" value="10"/></Scalars>'
            f'<Material><Thickness>{t}</Thickness>{material}</Material>'
            '<MonitorPositions>'+('<MonitorPosition/>' if monitored else '')+'</MonitorPositions></Layer>')

class AdapterTests(unittest.TestCase):
    def setUp(self):
        self.temp=TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.d=Path(self.temp.name).resolve()
        self.p=self.d/"source.w6p";self.out=self.d/"prepared"
        self.w=self.d/"w.asc";self.t=self.d/"t.asc"
        self.w.write_bytes(b"0.000000000\t10\n0.024999000\t10\n0.025001000\t20\n0.144999000\t40\n0.145001000\t5\n0.170000000\t7\n")
        self.t.write_bytes(b"0.000000000\t-2\n0.145000000\t12\n0.170000000\t20\n")
        e=self.d/"e.wac";i=self.d/"i.wac";e.write_bytes(b"e");i.write_bytes(b"i")
        self.inputs={str(p):S.sha256(p) for p in (e,i,self.w,self.t)}
        self.raw=(f'<WUFI><ProgVersion>synthetic</ProgVersion><Cases><Case><Component>'
                  '<InitialRHID>2</InitialRHID><InitialTempID>1</InitialTempID><InitialRHUnitsID>0</InitialRHUnitsID><InitialTempUnitsID>0</InitialTempUnitsID>'
                  f'<FileInitialRH>{escape(str(self.w))}</FileInitialRH><FileInitialTemp>{escape(str(self.t))}</FileInitialTemp>'
                  '<Layers>'+layer(1,"0.025")+layer(2,"0.12",True)+layer(3,"0.025")+'</Layers></Component>'
                  f'<Climate><ClimateFileName>{escape(str(e))}</ClimateFileName><ClimateFileName>{escape(str(i))}</ClimateFileName></Climate>'
                  '</Case></Cases></WUFI>').encode("utf-8")
        self.source=self.make(self.raw)
    def make(self,raw):
        with zipfile.ZipFile(self.p,"w") as z:
            z.writestr("wufi1d.xml",raw);z.writestr("~Checksum",S.canonical_checksum(raw));z.writestr("other",b"keep")
        return A.PhysicalSource(self.p,S.sha256(self.p),self.inputs,"synthetic")
    def test_geometry(self):
        a=A.prepare(self.source,A.FinalLayerThickness(3,"0.026"),self.out)
        _,_,c=N.checked_project(a.project,"synthetic","TEST")
        self.assertEqual(c.findtext("./Component/Layers/Layer[@Index='3']/Material/Thickness"),"0.026")
        self.assertTrue((self.out/"w.asc").read_bytes().endswith(b"0.171000000\t7\n"))
        self.assertTrue((self.out/"t.asc").read_bytes().endswith(b"0.171000000\t20\n"))
        self.assertEqual(S.sha256(self.p),self.source.digest)
        self.assertEqual(len(json.loads(a.receipt.read_text())["allowed_diff"]),4)
        spec=A.evaluation_spec(a,self.d/"eval",self.d/"WUFI.exe",self.d/"lock","synthetic","1",1,"test")
        self.assertEqual(spec.source_sha,a.digest)
    def test_storage(self):
        a=A.prepare(self.source,A.CoupledStorageScale((2,),".95"),self.out)
        self.assertEqual((self.out/"w.asc").read_bytes(),b"0.000000000\t10\n0.024999000\t10\n0.025001000\t19.00\n0.144999000\t38.00\n0.145001000\t5\n0.170000000\t7\n")
        self.assertEqual(a.inputs[str(self.t)],self.inputs[str(self.t)])
        _,_,c=N.checked_project(a.project,"synthetic","TEST")
        l=c.find("./Component/Layers/Layer[@Index='2']")
        for k in (1,2,3,4):
            q=l.find(f"./Material/Functions/Function[@id='{k}']/Items/Item[@Index='2']")
            self.assertEqual(q.get("y" if k==1 else "x"),"95")
            if k!=1:self.assertEqual(q.get("y"),str(k-1))
        self.assertEqual(S.sha256(self.p),self.source.digest)
    def rejected(self,request,code,source=None):
        with self.assertRaises(N.EvaluationFailure) as cm:A.prepare(source or self.source,request,self.out)
        self.assertEqual(cm.exception.code,code)
        self.assertTrue((self.out/"PREPARATION_FAILED.json").is_file())
        self.assertFalse((self.out/"prepared.w6p").exists())
    def test_small_thickness(self):self.rejected(A.FinalLayerThickness(3,".0009"),"PARAMETER_INVALID")
    def test_nonfinal_layer(self):self.rejected(A.FinalLayerThickness(2,".121"),"PARAMETER_POLICY_UNSUPPORTED")
    def test_excess_saturation(self):self.rejected(A.CoupledStorageScale((2,),"6"),"PARAMETER_INVALID")
    def test_bad_units(self):
        q=self.make(self.raw.replace(b'xunit="kg/m',b'xunit="unknown/m'))
        self.rejected(A.CoupledStorageScale((2,),".95"),"PARAMETER_POLICY_UNSUPPORTED",q)
    def test_ambiguous_interface(self):
        self.w.write_bytes(self.w.read_bytes().replace(b"0.025001000",b"0.025000000"))
        self.inputs[str(self.w)]=S.sha256(self.w)
        self.rejected(A.CoupledStorageScale((2,),".95"),"PARAMETER_POLICY_UNSUPPORTED")
    def test_unsupported_IC_mode(self):
        q=self.make(self.raw.replace(b"<InitialRHID>2",b"<InitialRHID>1"))
        self.rejected(A.FinalLayerThickness(3,".026"),"PARAMETER_POLICY_UNSUPPORTED",q)
    def test_mutated_preparation(self):
        a=A.prepare(self.source,A.FinalLayerThickness(3,".026"),self.out)
        (self.out/"w.asc").write_bytes(b"changed")
        with self.assertRaises(N.EvaluationFailure):A.evaluation_spec(a,self.d/"eval",self.d/"WUFI.exe",self.d/"lock","synthetic","1",1,"test")
    def test_existing_destination(self):
        self.out.mkdir()
        (self.out/"keep").write_bytes(b"keep")
        with self.assertRaises(FileExistsError):A.prepare(self.source,A.FinalLayerThickness(3,".026"),self.out)
        self.assertEqual((self.out/"keep").read_bytes(),b"keep")


    def request(self):
        exe=self.d/"WUFI.exe";exe.write_bytes(b"synthetic executable; mocked only")
        contract=self.d/"contract.md";contract.write_bytes(b"synthetic contract")
        return Q.CaseRequest(self.source,A.FinalLayerThickness(3,".026"),self.out,exe,S.sha256(exe),
            self.d/"lock","111",1,"synthetic admission","synthetic objective",{str(contract):S.sha256(contract)})
    def mock_native(self,request,admit,score,structured=False):
        class Child:
            pid=12345
            def wait(self,timeout):return 0
            def poll(self):return 0
            def kill(self):raise AssertionError("Finished child must not be killed")
        def fake(argv,cwd,**kw):
            p=cwd/"candidate.w6p"
            with zipfile.ZipFile(p) as z:raw=z.read("wufi1d.xml")
            stamp=datetime.now().isoformat(sep=" ",timespec="seconds")
            stat=(f"<ResultStatistic><ComputingDateStamp>{stamp}</ComputingDateStamp>"
                  "<AbortDate/><ConvFailureCount>0</ConvFailureCount><RainFailureCount>0</RainFailureCount></ResultStatistic>").encode()
            raw=raw.replace(b"</Case>",stat+b"</Case>")
            with zipfile.ZipFile(p,"w") as z:
                z.writestr("wufi1d.xml",raw);z.writestr("~Checksum",S.canonical_checksum(raw))
            (cwd/"candidate_0.asc").write_bytes(b"synthetic result")
            return Child()
        with patch.object(N.subprocess,"Popen",side_effect=fake),patch.object(N.subprocess,"run",return_value=subprocess.CompletedProcess([],0,stdout="INFO: no tasks")):
            return (Q.evaluate_case_report if structured else Q.evaluate_case)(request,admit,score)
    def test_complete_case_bridge(self):
        r=self.request()
        key,_=Q.identity(r)
        self.assertNotEqual(key,Q.identity(replace(r,objective_id="different"))[0])
        self.assertNotEqual(key,Q.identity(replace(r,parameter=A.FinalLayerThickness(3,".027")))[0])
        x=self.mock_native(r,lambda _ : {"passed":True},lambda p:float(len(p.read_bytes())))
        self.assertEqual(x.evaluation_key,key);self.assertEqual(x.objective,16.)
        self.assertEqual(json.loads(x.objective_receipt.read_text())["status"],"SCORED_ADMITTED")
    def test_bridge_no_score_on_rejection(self):
        r=self.request()
        with self.assertRaises(N.EvaluationFailure):
            self.mock_native(r,lambda _ : {"passed":False},lambda _:self.fail("Rejected case scored"))
        self.assertFalse((r.directory/"OBJECTIVE.json").exists())
        self.assertTrue((r.directory/"CASE_FAILED.json").is_file())
    def test_bridge_contract_mutation_during_score(self):
        r=self.request()
        def changed(_):
            Path(next(iter(r.contract_files))).write_bytes(b"changed")
            return 1.
        with self.assertRaises(N.EvaluationFailure):
            self.mock_native(r,lambda _ : {"passed":True},changed)
        self.assertFalse((r.directory/"OBJECTIVE.json").exists())
        self.assertEqual(json.loads((r.directory/"CASE_FAILED.json").read_text())["stage"],"OBJECTIVE")
    def test_sweep_stops_on_failure(self):
        r=self.request()
        with patch.object(Q,"evaluate_case",side_effect=N.EvaluationFailure("SYNTHETIC","stop")) as q:
            with self.assertRaises(N.EvaluationFailure):list(Q.evaluate_sweep([r,r],lambda _:lambda x:{"passed":True},lambda _:lambda x:1.))
            self.assertEqual(q.call_count,1)

    def test_structured_bridge(self):
        r=self.request()
        self.assertNotEqual(Q.identity(r)[0],Q.identity(r,True)[0])
        x=self.mock_native(r,lambda _:{"passed":True},lambda _:{"rank":[0,.026,.2]},True)
        self.assertEqual(x.report,{"rank":[0,.026,.2]})
        self.assertEqual(x.evaluation_key,Q.identity(r,True)[0])
        self.assertEqual(json.loads(x.report_receipt.read_text())["status"],"REPORTED_ADMITTED")
        self.assertFalse((r.directory/"OBJECTIVE.json").exists())
    def test_structured_bridge_rejects_nonfinite(self):
        r=self.request()
        with self.assertRaises(ValueError):
            self.mock_native(r,lambda _:{"passed":True},lambda _:{"rank":[1,float("inf"),.026]},True)
        self.assertFalse((r.directory/"REPORT.json").exists())
        self.assertTrue((r.directory/"CASE_FAILED.json").is_file())
    def test_structured_bridge_rejection(self):
        r=self.request()
        with self.assertRaises(N.EvaluationFailure):
            self.mock_native(r,lambda _:{"passed":False},lambda _:self.fail("Rejected case reported"),True)
        self.assertFalse((r.directory/"REPORT.json").exists())
    def test_structured_bridge_mutation(self):
        r=self.request()
        def reporter(path):
            path.write_bytes(b"changed")
            return {"rank":[0,.026,.2]}
        with self.assertRaises(N.EvaluationFailure):
            self.mock_native(r,lambda _:{"passed":True},reporter,True)
        self.assertFalse((r.directory/"REPORT.json").exists())
if __name__=="__main__":unittest.main()
