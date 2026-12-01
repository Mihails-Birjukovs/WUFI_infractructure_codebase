"""Explicit serial parameter-evaluation interface for optimizer migration.

Only admitted, unchanged evaluations may produce a finite objective. The key
records the full declared contract; it does not yet authorize cache reuse.
"""
from dataclasses import dataclass, asdict
from pathlib import Path
from typing import Mapping, Callable
import hashlib
import json

from . import wufi_parameter_adapters as A
from . import wufi_evaluation as N
from . import wufi_project_serializer as S

@dataclass(frozen=True)
class CaseRequest:
    source: A.PhysicalSource
    parameter: A.FinalLayerThickness | A.CoupledStorageScale
    directory: Path
    executable: Path
    executable_sha: str
    lock: Path
    mask: str
    timeout_s: float
    admission_id: str
    objective_id: str
    contract_files: Mapping[str,str]

@dataclass(frozen=True)
class CaseResult:
    evaluation_key: str
    native: N.AdmittedEvaluation
    objective: float
    objective_receipt: Path
    objective_receipt_sha: str

def verify_request(r):
    N.require(isinstance(r.parameter,(A.FinalLayerThickness,A.CoupledStorageScale)),
              "PARAMETER_POLICY_UNSUPPORTED","An explicit supported parameterization is required")
    N.require(all(isinstance(x,str) and x.strip() for x in (r.admission_id,r.objective_id)),
              "SPEC_INVALID","Named admission and objective contracts required")
    N.require(Path(r.directory).is_absolute(),"SPEC_INVALID","Absolute case workspace required")
    N.require(Path(r.executable).is_file() and S.sha256(r.executable)==r.executable_sha,
              "EXECUTABLE_HASH","Native executable missing or changed")
    N.require(Path(r.source.project).is_file() and S.sha256(r.source.project)==r.source.digest,
              "SOURCE_HASH","Original project missing or changed")
    N.verify_manifest(r.source.inputs,"INPUT_HASH")
    N.verify_manifest(r.contract_files,"CONTRACT_HASH")

def identity(r,structured=False):
    modules={Path(m.__file__).name:S.sha256(m.__file__) for m in (A,N,S)}
    modules[Path(__file__).name]=S.sha256(__file__)
    data=dict(source_sha=r.source.digest,source_inputs=dict(r.source.inputs),
              parameter_type=type(r.parameter).__name__,parameter=asdict(r.parameter),
              solver_version=r.source.solver_version,executable_sha=r.executable_sha,
              export_mask=r.mask,timeout_s=r.timeout_s,admission_id=r.admission_id,
              objective_id=r.objective_id,output_kind="structured_report" if structured else "scalar",contract_files=dict(r.contract_files),
              implementation_sha=modules)
    raw=json.dumps(data,sort_keys=True,separators=(",",":"),allow_nan=False).encode("utf-8")
    return hashlib.sha256(raw).hexdigest(),data

def _evaluate_case(request,admit,scorer,structured):
    """Prepare, evaluate, scientifically admit and score one isolated case.

    No legacy extraction, destructive cleanup, shell command, retry, ranking
    penalty or implicit IC policy. Failure evidence remains in its own directory.
    """
    verify_request(request)
    N.require(callable(admit) and callable(scorer),"SPEC_INVALID","Admission and scoring callbacks required")
    key,manifest=identity(request,structured)
    d=Path(request.directory)
    d.mkdir(parents=True,exist_ok=False)
    N.write_json(d/"CASE_CONTRACT.json",dict(evaluation_key=key,manifest=manifest))
    stage="PREPARATION"
    try:
        prepared=A.prepare(request.source,request.parameter,d/"prepared")
        def spec():
            verify_request(request)
            new_key,_=identity(request,structured)
            N.require(new_key==key,"CONTRACT_HASH","Evaluation contract changed")
            return A.evaluation_spec(prepared,d/"native",request.executable,request.lock,
                      request.source.solver_version,request.mask,request.timeout_s,key)
        def admission(ev):
            spec()
            report=admit(ev)
            spec()
            return report
        stage="NATIVE_ADMISSION"
        result=N.evaluate(spec(),admission)
        stage="OBJECTIVE"
        spec()
        value=N.report_admitted(result,scorer) if structured else N.score_admitted(result,scorer)
        spec()
        receipt=d/("REPORT.json" if structured else "OBJECTIVE.json")
        N.write_json(receipt,dict(status="REPORTED_ADMITTED" if structured else "SCORED_ADMITTED",evaluation_key=key,
                                  native_receipt_sha=result.receipt_sha,
                                  prepared_receipt_sha=prepared.receipt_sha,
                                  objective_id=request.objective_id,**({"report":value} if structured else {"objective":value})))
        return CaseReportResult(key,result,value,receipt,S.sha256(receipt)) if structured else CaseResult(key,result,value,receipt,S.sha256(receipt))
    except BaseException as e:
        N.write_json(d/"CASE_FAILED.json",dict(status="FAILED",stage=stage,
                    failure_code=getattr(e,"code","CONTROLLER_OR_IO_FAILURE"),
                    error=str(e),objective_available=False,evaluation_key=key))
        raise

@dataclass(frozen=True)
class CaseReportResult:
    evaluation_key: str
    native: N.AdmittedEvaluation
    report: dict
    report_receipt: Path
    report_receipt_sha: str

def evaluate_case(request,admit,scorer):
    return _evaluate_case(request,admit,scorer,False)

def evaluate_case_report(request,admit,reporter):
    return _evaluate_case(request,admit,reporter,True)

def evaluate_sweep(requests,admission_factory,scorer_factory):
    """Serial iterator; stop on first failed candidate, with completed receipts retained."""
    for r in requests:
        yield evaluate_case(r,admission_factory(r),scorer_factory(r))
