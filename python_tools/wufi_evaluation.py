"""Serial, fail-closed WUFI evaluation lifecycle (review candidate).

Caller supplies independently anchored candidate and inputs, a named physical/IC
policy and an application-specific scientific admission callback. No objective
is returned from the native runner. No automatic retries or concurrent workers.
"""
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Callable, Mapping
from xml.sax.saxutils import escape
import json
import math
import os
import shutil
import subprocess
import time
import zipfile

from . import wufi_project_serializer as S

class EvaluationFailure(RuntimeError):
    def __init__(self, code, message):
        self.code = code
        super().__init__(message)

def require(condition, code, message):
    if not condition:
        raise EvaluationFailure(code, message)

@dataclass(frozen=True)
class EvaluationSpec:
    source: Path
    source_sha: str
    inputs: Mapping[str, str]
    directory: Path
    executable: Path
    lock: Path
    solver_version: str
    mask: str
    timeout_s: float
    contract_id: str
    parameter_policy: str
    ic_policy: str

@dataclass(frozen=True)
class NativeEvidence:
    directory: Path
    prelaunch: Path
    project: Path
    asc: Path
    input_hashes: Mapping[str, str]
    started_at: float

@dataclass(frozen=True)
class AdmittedEvaluation:
    directory: Path
    project: Path
    asc: Path
    receipt: Path
    receipt_sha: str

def write_json(path, data):
    tmp = path.with_suffix(".tmp")
    with tmp.open("x", encoding="utf-8") as f:
        json.dump(data, f, indent=2, allow_nan=False)
        f.flush()
        os.fsync(f.fileno())
    tmp.replace(path)

def checked_project(path, version, failure_code):
    try:
        with zipfile.ZipFile(path) as z:
            _, raw = S.checked_members(z)
            root = S.parse_model(raw)
        require(root.findtext("ProgVersion") == version, failure_code,
                "Unexpected WUFI project version")
        cases = root.findall("./Cases/Case")
        require(len(cases) == 1, failure_code, "Single explicit case required")
        return raw, root, cases[0]
    except EvaluationFailure:
        raise
    except Exception as e:
        raise EvaluationFailure(failure_code, str(e)) from e

def refs(case):
    return [e.text for tag in ("ClimateFileName", "FileInitialRH", "FileInitialTemp")
            for e in case.iter(tag)]

def check_refs(case, expected):
    paths = refs(case)
    require(len(paths) == len(set(paths)) == 4 and set(paths) == set(expected),
            "INPUT_REFERENCE", "Expected four explicit, distinct external input references")
    require(all(Path(p).is_absolute() for p in paths),
            "INPUT_REFERENCE", "Relative or implicit external inputs not qualified")

def verify_manifest(expected, code):
    try:
        S.verify_input_manifest(expected)
    except Exception as e:
        raise EvaluationFailure(code, str(e)) from e

def walk(root):
    def visit(node, path):
        yield node, path
        for i, child in enumerate(node):
            yield from visit(child, f"{path}/{S.tag_name(child.tag)}[{i}]")
    return visit(root, f"/{root.tag}")

def input_plan(raw, root, original, snapshots, directory):
    edits, allowed = [], []
    for node, loc in walk(root):
        if node.tag not in ("ClimateFileName", "FileInitialRH", "FileInitialTemp"):
            continue
        old = node.text
        require(old in original, "INPUT_REFERENCE", "Undeclared input path")
        new = str(directory / Path(old).name)
        require(snapshots.get(new) == original[old], "INPUT_SNAPSHOT", "Snapshot mapping mismatch")
        token = f"<{node.tag}>{escape(old)}</{node.tag}>".encode("utf-8")
        replacement = f"<{node.tag}>{escape(new)}</{node.tag}>".encode("utf-8")
        require(raw.count(token) == 1, "INPUT_REFERENCE", "Ambiguous literal input path")
        edits.append(S.ByteEdit(raw.index(token), token, replacement))
        allowed.append((loc, "text", old, new))
    require(len(edits) == 4, "INPUT_REFERENCE", "Incomplete input edit plan")
    return sorted(edits, key=lambda e: e.start), allowed

def ensure_idle(executable):
    try:
        r = subprocess.run(["tasklist", "/FI", f"IMAGENAME eq {executable.name}",
                            "/FO", "CSV", "/NH"], capture_output=True, text=True,
                           timeout=15, check=True)
    except Exception as e:
        raise EvaluationFailure("PROCESS_QUERY_FAILED", str(e)) from e
    require(executable.name.casefold() not in r.stdout.casefold(),
            "CONTROLLER_BUSY", "A native solver process is active")

def copy_verified(source, dest, digest):
    require(S.sha256(source) == digest, "SOURCE_HASH", "Copy source digest differs")
    with source.open("rb") as f, dest.open("xb") as g:
        shutil.copyfileobj(f, g, 1024 * 1024)
    require(S.sha256(dest) == digest, "SNAPSHOT_HASH", "Snapshot digest differs")

def stop_owned_child(child):
    if child is None:
        return True
    try:
        if child.poll() is None:
            child.kill()
            child.wait(timeout=15)
        return child.poll() is not None
    except Exception:
        return False

def evaluate(spec: EvaluationSpec, admit: Callable[[NativeEvidence], dict]):
    """Create one isolated evaluation. Return only after mandatory scientific admission."""
    d = Path(spec.directory)
    require(d.is_absolute(), "SPEC_INVALID", "Absolute evaluation directory required")
    require(callable(admit) and all(isinstance(s, str) and s.strip() for s in
            (spec.contract_id, spec.parameter_policy, spec.ic_policy, spec.solver_version)),
            "SPEC_INVALID", "Explicit admission, parameter and IC policy required")
    require(isinstance(spec.mask, str) and bool(spec.mask) and set(spec.mask) <= {"0", "1"}
            and "1" in spec.mask and math.isfinite(spec.timeout_s) and spec.timeout_s > 0,
            "SPEC_INVALID", "Invalid mask or native timeout")
    try:
        d.mkdir(parents=True, exist_ok=False)
    except FileExistsError as e:
        raise EvaluationFailure("DESTINATION_EXISTS", "Existing evaluation directory preserved") from e
    receipt = d / "EVALUATION.json"
    original = dict(spec.inputs)
    source, executable, lock = Path(spec.source), Path(spec.executable), Path(spec.lock)
    pre, project, asc = d / "PRELAUNCH.w6p", d / "candidate.w6p", d / "candidate_0.asc"
    data = dict(status="PREPARING", phase="PREPARE", contract_id=spec.contract_id,
                parameter_policy=spec.parameter_policy, ic_policy=spec.ic_policy,
                source=str(source), source_sha=spec.source_sha, original_inputs=original,
                solver_version=spec.solver_version, mask=spec.mask, timeout_s=spec.timeout_s)
    child = None
    identity = None
    lock_created = False
    pid_bytes = str(os.getpid()).encode("ascii")
    error = None
    write_json(receipt, data)
    try:
        require(source.is_file() and S.sha256(source) == spec.source_sha,
                "SOURCE_HASH", "Anchored source archive differs or is missing")
        raw, root, case = checked_project(source, spec.solver_version, "SOURCE_ARCHIVE")
        check_refs(case, original)
        verify_manifest(original, "INPUT_HASH")
        try:
            snapshots = S.snapshot_inputs(original, d / "inputs")
        except Exception as e:
            raise EvaluationFailure("INPUT_SNAPSHOT", str(e)) from e
        edits, allowed = input_plan(raw, root, original, snapshots, d / "inputs")
        try:
            publication = S.publish_candidate(source, pre, spec.source_sha, edits, allowed)
        except Exception as e:
            raise EvaluationFailure("STAGED_PUBLICATION", str(e)) from e
        _, _, before = checked_project(pre, spec.solver_version, "STAGED_PUBLICATION")
        check_refs(before, snapshots)
        copy_verified(pre, project, publication["candidate_sha"])
        data.update(status="PREPARED", publication=publication, snapshot_inputs=snapshots,
                    prelaunch_sha=publication["candidate_sha"])
        write_json(receipt, data)
        data["phase"] = "LOCK"
        require(executable.is_absolute() and executable.name.casefold() == "wufi.exe"
                and executable.is_file(), "NATIVE_UNAVAILABLE", "Explicit WUFI.exe required")
        require(lock.is_absolute() and lock.parent.is_dir(), "SPEC_INVALID", "Existing lock parent required")
        ensure_idle(executable)
        try:
            fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError as e:
            raise EvaluationFailure("CONTROLLER_BUSY", "Existing controller lock preserved") from e
        lock_created = True
        with os.fdopen(fd, "wb") as f:
            identity = os.fstat(f.fileno())
            f.write(pid_bytes)
            f.flush()
        ensure_idle(executable)
        verify_manifest(snapshots, "INPUT_HASH")
        require(not asc.exists(), "NATIVE_EXPORT_STALE", "Output already exists before launch")
        data["phase"] = "NATIVE"
        start = time.time()
        before_date = before.findtext("./ResultStatistic/ComputingDateStamp")
        with (d / "stdout.txt").open("x") as so, (d / "stderr.txt").open("x") as se:
            try:
                child = subprocess.Popen([str(executable), project.name, "-C", "-s", "-v" + spec.mask],
                                         cwd=d, stdin=subprocess.DEVNULL, stdout=so, stderr=se)
            except Exception as e:
                raise EvaluationFailure("NATIVE_LAUNCH", str(e)) from e
            data.update(status="RUNNING", pid=child.pid, started_local=datetime.fromtimestamp(start).isoformat())
            write_json(receipt, data)
            try:
                rc = child.wait(timeout=spec.timeout_s)
            except subprocess.TimeoutExpired as e:
                data["timed_out"] = True
                raise EvaluationFailure("NATIVE_TIMEOUT", "Native child exceeded timeout") from e
        data.update(status="NATIVE_EXIT", rc=rc, elapsed_s=time.time()-start)
        write_json(receipt, data)
        require(rc == 0, "NATIVE_EXIT_ERROR", "Nonzero native exit")
        for _ in range(20):
            if asc.is_file():
                break
            time.sleep(.5)
        require(asc.is_file(), "NATIVE_EXPORT_MISSING", "Native ASC missing")
        require(asc.stat().st_mtime >= start-2, "NATIVE_EXPORT_STALE", "Native ASC timestamp stale")
        data["phase"] = "POSTFLIGHT"
        _, _, saved = checked_project(project, spec.solver_version, "NATIVE_SAVE_INVALID")
        check_refs(saved, snapshots)
        stat = saved.find("ResultStatistic")
        require(stat is not None, "NATIVE_SAVE_INVALID", "Native result statistic missing")
        date = stat.findtext("ComputingDateStamp")
        try:
            timestamp = datetime.fromisoformat(date).timestamp()
        except (TypeError, ValueError, OverflowError) as e:
            raise EvaluationFailure("NATIVE_SAVE_INVALID", "Invalid native computing date") from e
        require(date != before_date and start-120 <= timestamp <= time.time()+120,
                "NATIVE_SAVE_STALE", "Native save has no new computing date")
        require(not stat.findtext("AbortDate") and
                stat.findtext("ConvFailureCount") == stat.findtext("RainFailureCount") == "0",
                "NATIVE_CONVERGENCE", "Native convergence, rain or abort failure")
        post_sha, asc_sha = S.sha256(project), S.sha256(asc)
        data.update(postsave_sha=post_sha, asc_sha=asc_sha, native_checksum_verified=True,
                    native_date=date, native_failure_counts_zero=True)
        verify_manifest(snapshots, "INPUT_MUTATION")
        verify_manifest(original, "INPUT_MUTATION")
        data["phase"] = "SCIENTIFIC_ADMISSION"
        try:
            report = admit(NativeEvidence(d, pre, project, asc, dict(snapshots), start))
            require(isinstance(report, dict) and report.get("passed") is True,
                    "SCIENTIFIC_ADMISSION", "Application-specific admission did not pass")
            json.dumps(report, allow_nan=False)
        except EvaluationFailure:
            raise
        except Exception as e:
            raise EvaluationFailure("SCIENTIFIC_ADMISSION", str(e)) from e
        require(S.sha256(source) == spec.source_sha and S.sha256(pre) == publication["candidate_sha"],
                "SOURCE_MUTATION", "Source or immutable prelaunch snapshot changed")
        require(S.sha256(project) == post_sha and S.sha256(asc) == asc_sha,
                "ARTIFACT_MUTATION", "Native output changed during admission")
        verify_manifest(snapshots, "INPUT_MUTATION")
        verify_manifest(original, "INPUT_MUTATION")
        data.update(scientific_admission=report, phase="COMPLETE")
    except BaseException as e:
        # Interrupts must never fall through to an ADMITTED receipt.
        if isinstance(e, EvaluationFailure):
            error = e
        elif isinstance(e, (KeyboardInterrupt, SystemExit)):
            error = EvaluationFailure("CONTROLLER_INTERRUPTED", str(e))
        else:
            error = EvaluationFailure("INFRASTRUCTURE_OR_IO", str(e))
    finally:
        if lock_created:
            terminated = stop_owned_child(child)
            data["child_termination_confirmed"] = terminated
            if terminated:
                try:
                    current = lock.stat()
                    require(identity is not None and os.path.samestat(identity, current)
                            and lock.read_bytes() == pid_bytes,
                            "LOCK_OWNERSHIP_UNCERTAIN", "Controller lock changed")
                    lock.unlink()
                    data["lock_retained"] = False
                except Exception as e:
                    data["lock_retained"] = True
                    data["prior_failure_code"] = getattr(error, "code", None)
                    error = EvaluationFailure("LOCK_OWNERSHIP_UNCERTAIN", str(e))
            else:
                data["lock_retained"] = True
                data["prior_failure_code"] = getattr(error, "code", None)
                error = EvaluationFailure("NATIVE_TERMINATION_UNCERTAIN", "Child termination unconfirmed; lock retained")
        if error is not None:
            data.update(status="QUARANTINED", failure_code=error.code, error=str(error))
            data.pop("scientific_admission", None)
            write_json(receipt, data)
            write_json(d / "QUARANTINED.json", {"failure_code":error.code, "phase":data["phase"],
                       "lock_retained":data.get("lock_retained",False), "objective_available":False})
        else:
            data.update(status="ADMITTED")
            write_json(receipt, data)
    if error is not None:
        raise error
    return AdmittedEvaluation(d, project, asc, receipt, S.sha256(receipt))

def _evaluate_admitted(result: AdmittedEvaluation, scorer):
    """Only score an admitted, unchanged result. No failed-run penalty is inferred."""
    require(isinstance(result, AdmittedEvaluation), "NOT_ADMITTED", "Admission receipt required")
    require(result.receipt.is_file() and S.sha256(result.receipt) == result.receipt_sha,
            "NOT_ADMITTED", "Admission receipt changed")
    data = json.loads(result.receipt.read_text(encoding="utf-8"))
    require(data.get("status") == "ADMITTED" and not (result.directory/"QUARANTINED.json").exists(),
            "NOT_ADMITTED", "Evaluation not admitted")
    def check():
        require(result.project == result.directory/"candidate.w6p" and
                result.asc == result.directory/"candidate_0.asc" and
                result.receipt == result.directory/"EVALUATION.json",
                "NOT_ADMITTED", "Result paths differ from evaluation")
        require(S.sha256(result.project) == data["postsave_sha"] and
                S.sha256(result.asc) == data["asc_sha"] and
                S.sha256(result.directory/"PRELAUNCH.w6p") == data["prelaunch_sha"] and
                S.sha256(Path(data["source"])) == data["source_sha"],
                "ARTIFACT_MUTATION", "Admitted evidence changed")
        verify_manifest(data["snapshot_inputs"], "INPUT_MUTATION")
        verify_manifest(data["original_inputs"], "INPUT_MUTATION")
    check()
    value = scorer(result.asc)
    check()
    require(S.sha256(result.receipt) == result.receipt_sha, "NOT_ADMITTED", "Receipt changed during scoring")
    return value

def score_admitted(result: AdmittedEvaluation, scorer: Callable[[Path], float]):
    def checked(path):
        value=float(scorer(path))
        require(math.isfinite(value),"OBJECTIVE_INVALID","Nonfinite objective")
        return value
    return _evaluate_admitted(result,checked)

def report_admitted(result: AdmittedEvaluation, reporter):
    """Structured metrics; no reduction of a lexicographic rank to a scalar."""
    def checked(path):
        report=reporter(path)
        require(isinstance(report,dict) and bool(report),"OBJECTIVE_INVALID","Nonempty structured report required")
        # Round-trip normalizes to JSON and rejects NaN/Inf in nested results.
        return json.loads(json.dumps(report,allow_nan=False))
    return _evaluate_admitted(result,checked)
