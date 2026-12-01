"""Synthetic lifecycle fault injection. No real native process can be launched."""
import json
import os
import subprocess
import tempfile
import time
import unittest
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from unittest.mock import patch
from xml.sax.saxutils import escape
import zipfile

from python_tools import wufi_evaluation as N
from python_tools import wufi_project_serializer as S

class Child:
    pid = 12345
    def __init__(self, mode):
        self.mode = mode
        self.rc = None
        self.killed = False
    def wait(self, timeout):
        if self.mode == "interrupt" and not self.killed:
            raise KeyboardInterrupt()
        if self.mode in ("timeout", "uncertain") and not self.killed:
            raise subprocess.TimeoutExpired("synthetic", timeout)
        self.rc = -9 if self.killed else (7 if self.mode == "exit" else 0)
        return self.rc
    def poll(self):
        return self.rc
    def kill(self):
        if self.mode == "uncertain":
            raise OSError("synthetic unconfirmed termination")
        self.killed = True

class LifecycleTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.d = self.root / "eval"
        self.lock = self.root / "controller.lock"
        exe = self.root / "WUFI.exe"
        exe.write_bytes(b"synthetic placeholder; never execute")
        names = ("outside.wac", "inside.wac", "initial_w.asc", "initial_t.asc")
        self.inputs = {}
        for name in names:
            p = self.root / name
            p.write_bytes(name.encode())
            self.inputs[str(p)] = S.sha256(p)
        e, i, w, t = [escape(p) for p in self.inputs]
        self.raw = (f'<WUFI><ProgVersion>synthetic</ProgVersion><Cases><Case>'
                    f'<Component><FileInitialRH>{w}</FileInitialRH><FileInitialTemp>{t}</FileInitialTemp>'
                    '<Layers><Layer Index="1"><Scalars><Scalar name="Thickness" value="0.025"/>'
                    '</Scalars><Material><Thickness>0.025</Thickness></Material></Layer></Layers></Component>'
                    f'<Climate><ClimateLeft><ClimateFileName>{e}</ClimateFileName></ClimateLeft>'
                    f'<ClimateRight><ClimateFileName>{i}</ClimateFileName></ClimateRight></Climate>'
                    '<ResultStatistic><ComputingDateStamp>2000-01-01 00:00:00</ComputingDateStamp>'
                    '<AbortDate/><ConvFailureCount>0</ConvFailureCount><RainFailureCount>0</RainFailureCount>'
                    '</ResultStatistic></Case></Cases></WUFI>').encode()
        self.source = self.root / "source.w6p"
        self.archive(self.source, self.raw)
        self.spec = N.EvaluationSpec(self.source, S.sha256(self.source), self.inputs,
                    self.d, exe, self.lock, "synthetic", "111", 1.0,
                    "synthetic-admission-v1", "fixture", "fixed synthetic input")
        self.children = []
        self.admissions = 0

    @staticmethod
    def archive(p, raw, bad_crc=False):
        with zipfile.ZipFile(p, "w") as z:
            z.writestr("wufi1d.xml", raw)
            z.writestr("~Checksum", b"invalid" if bad_crc else S.canonical_checksum(raw))
            z.writestr("unchanged.dat", b"synthetic")

    def launch(self, mode, argv, cwd, **kw):
        self.assertEqual(argv, [str(self.spec.executable), "candidate.w6p", "-C", "-s", "-v111"])
        self.assertEqual(cwd, self.d)
        self.assertTrue(self.lock.exists())
        if mode == "launch_error":
            raise OSError("synthetic launch failure")
        child = Child(mode)
        self.children.append(child)
        if mode in ("timeout", "uncertain", "exit", "interrupt"):
            return child
        p = cwd / "candidate.w6p"
        with zipfile.ZipFile(p) as z:
            raw = z.read("wufi1d.xml")
        if mode != "stale_save":
            stamp = datetime.now().isoformat(sep=" ", timespec="seconds").encode()
            raw = raw.replace(b"2000-01-01 00:00:00", stamp)
        if mode == "convergence":
            raw = raw.replace(b"<ConvFailureCount>0", b"<ConvFailureCount>1")
        if mode == "malformed":
            p.write_bytes(b"not a zip")
        else:
            self.archive(p, raw, mode == "bad_crc")
        if mode != "missing_export":
            asc = cwd / "candidate_0.asc"
            asc.write_bytes(b"synthetic result\n")
            if mode == "stale_export":
                os.utime(asc, (time.time()-600, time.time()-600))
        if mode == "mutated_input":
            (cwd/"inputs"/"outside.wac").write_bytes(b"modified")
        if mode == "mutated_original_input":
            (self.root/"outside.wac").write_bytes(b"modified")
        return child

    def admit(self, evidence):
        self.admissions += 1
        self.assertEqual(evidence.asc.read_bytes(), b"synthetic result\n")
        return {"passed":True, "synthetic_only":True}

    def run_fake(self, mode, admit=None, spec=None, busy=False):
        with patch.object(N.subprocess, "run", return_value=subprocess.CompletedProcess(
                [],0,stdout='"WUFI.exe","1"' if busy else "INFO: no tasks")), \
             patch.object(N.subprocess,"Popen",side_effect=lambda *a,**k:self.launch(mode,*a,**k)), \
             patch.object(N.time,"sleep",return_value=None):
            return N.evaluate(spec or self.spec, admit or self.admit)

    def rejected(self, mode, code, admit=None, retained=False, spec=None, busy=False):
        with self.assertRaises(N.EvaluationFailure) as cm:
            self.run_fake(mode,admit=admit,spec=spec,busy=busy)
        self.assertEqual(cm.exception.code,code)
        q=json.loads((self.d/"QUARANTINED.json").read_text())
        r=json.loads((self.d/"EVALUATION.json").read_text())
        self.assertEqual(q["failure_code"],code)
        self.assertEqual(r["status"],"QUARANTINED")
        self.assertFalse(q["objective_available"])
        self.assertNotIn("scientific_admission",r)
        self.assertEqual(self.lock.exists(),retained)
        result=N.AdmittedEvaluation(self.d,self.d/"candidate.w6p",self.d/"candidate_0.asc",
                         self.d/"EVALUATION.json",S.sha256(self.d/"EVALUATION.json"))
        with self.assertRaises(N.EvaluationFailure):
            N.score_admitted(result,lambda _:self.fail("Rejected candidate was scored"))

    def test_valid_and_score(self):
        x=self.run_fake("valid")
        self.assertEqual(self.admissions,1)
        self.assertEqual(N.score_admitted(x,lambda p:float(len(p.read_bytes()))),17.)
        self.assertFalse(self.lock.exists())
        self.assertFalse((self.d/"QUARANTINED.json").exists())
        self.assertEqual(S.sha256(self.source),self.spec.source_sha)
        with self.assertRaises(N.EvaluationFailure):
            N.score_admitted(x,lambda _:float("nan"))
    def test_nonzero(self):self.rejected("exit","NATIVE_EXIT_ERROR")
    def test_timeout(self):
        self.rejected("timeout","NATIVE_TIMEOUT")
        self.assertTrue(self.children[0].killed)
    def test_uncertain(self):self.rejected("uncertain","NATIVE_TERMINATION_UNCERTAIN",retained=True)
    def test_interrupt(self):
        self.rejected("interrupt","CONTROLLER_INTERRUPTED")
        self.assertTrue(self.children[0].killed)
    def test_missing_export(self):self.rejected("missing_export","NATIVE_EXPORT_MISSING")
    def test_stale_export(self):self.rejected("stale_export","NATIVE_EXPORT_STALE")
    def test_bad_save(self):self.rejected("malformed","NATIVE_SAVE_INVALID")
    def test_bad_crc(self):self.rejected("bad_crc","NATIVE_SAVE_INVALID")
    def test_stale_save(self):self.rejected("stale_save","NATIVE_SAVE_STALE")
    def test_convergence(self):self.rejected("convergence","NATIVE_CONVERGENCE")
    def test_input_mutation(self):self.rejected("mutated_input","INPUT_MUTATION")
    def test_original_input_mutation(self):self.rejected("mutated_original_input","INPUT_MUTATION")
    def test_admission_rejection(self):
        self.rejected("valid","SCIENTIFIC_ADMISSION",admit=lambda _:{"passed":False})
    def test_admission_artifact_mutation(self):
        def mutate(ev):
            ev.asc.write_bytes(b"changed")
            return {"passed":True}
        self.rejected("valid","ARTIFACT_MUTATION",admit=mutate)
    def test_source_mutation(self):
        def mutate(ev):
            self.source.write_bytes(b"changed")
            return {"passed":True}
        self.rejected("valid","SOURCE_MUTATION",admit=mutate)
    def test_launch_failure(self):self.rejected("launch_error","NATIVE_LAUNCH")
    def test_source_digest(self):
        self.rejected("valid","SOURCE_HASH",spec=replace(self.spec,source_sha="0"*64))
        self.assertEqual(self.children,[])
    def test_bad_input_digest(self):
        m=dict(self.inputs)
        m[next(iter(m))]="0"*64
        self.rejected("valid","INPUT_HASH",spec=replace(self.spec,inputs=m))
        self.assertEqual(self.children,[])
    def test_existing_lock(self):
        self.lock.write_bytes(b"external owner")
        self.rejected("valid","CONTROLLER_BUSY",retained=True)
        self.assertEqual(self.lock.read_bytes(),b"external owner")
        self.assertEqual(self.children,[])
    def test_busy_process(self):
        self.rejected("valid","CONTROLLER_BUSY",busy=True)
        self.assertEqual(self.children,[])
    def test_existing_destination(self):
        self.d.mkdir()
        (self.d/"keep").write_bytes(b"preserve")
        with self.assertRaises(N.EvaluationFailure) as cm:self.run_fake("valid")
        self.assertEqual(cm.exception.code,"DESTINATION_EXISTS")
        self.assertEqual((self.d/"keep").read_bytes(),b"preserve")
        self.assertEqual(self.children,[])
    def test_mutated_after_admission(self):
        x=self.run_fake("valid")
        x.asc.write_bytes(b"changed")
        with self.assertRaises(N.EvaluationFailure):
            N.score_admitted(x,lambda _:self.fail("Changed result was scored"))

if __name__=="__main__":
    unittest.main()
