"""Admission-gated legacy lexicographic thickness report."""
from dataclasses import asdict,replace
from pathlib import Path
import json
from . import wufi_qualified_optimizer as Q
from . import wufi_evaluation as N
from . import wufi_parameter_adapters as A
from . import wufi_project_serializer as S
from . import wufi_legacy_objectives as O

def load_rank_contract(path,digest):
    N.require(S.sha256(path)==digest,"CONTRACT_HASH","Ranking contract changed")
    j=json.loads(Path(path).read_text(encoding="utf-8"))
    N.require(set(j)=={"export","rank","surface_resistance_confirmed"} and j["surface_resistance_confirmed"] is True,
              "OBJECTIVE_CONTRACT","Explicit ranking/export contract required")
    e=j["export"]
    export=O.ExportContract(tuple(e["timestamps"]),e["width"],tuple(e["temperature_columns"]),
            tuple(e["rh_columns"]),tuple(e["layer_water_columns"]),e["total_water_column"],e["datetime_format"])
    O.validate_contract(export)
    rank=O.RankContract(j["rank"]["u_target"],tuple(O.LayerLimit(**x) for x in j["rank"]["limits"]))
    return export,rank

def evaluate_ranked_case(request,admit,rank_contract_path):
    N.require(isinstance(request.parameter,A.FinalLayerThickness),"PARAMETER_POLICY_UNSUPPORTED",
              "Legacy thickness ranking requires a qualified thickness parameter")
    path=str(Path(rank_contract_path))
    N.require(path in request.contract_files,"CONTRACT_HASH","Rank contract must be independently anchored")
    digest=request.contract_files[path]
    export,rank=load_rank_contract(path,digest)
    # Anchor the reporter implementation as part of the evaluation identity.
    files=dict(request.contract_files)
    for module in (O,):
        q=str(Path(module.__file__).resolve())
        actual=S.sha256(q)
        N.require(q in files and files[q]==actual,"CONTRACT_HASH","Objective implementation must be anchored")
    q=str(Path(__file__).resolve())
    N.require(q in files and files[q]==S.sha256(q),"CONTRACT_HASH","Ranking adapter must be anchored")
    def reporter(asc):
        current,limits=load_rank_contract(path,digest)
        N.require(current==export and limits==rank,"CONTRACT_HASH","Rank contract changed")
        return O.report(asc.parent/"candidate.w6p",asc,request.source.solver_version,export,rank,
            request.parameter.layer_index,request.parameter.thickness_m,surface_resistance_confirmed=True)
    return Q.evaluate_case_report(request,admit,reporter)

def evaluate_ranked_sweep(requests,admission_factory,rank_contract_path):
    """No cache, retries, or failed-run rank. Stops on the first failure."""
    for r in requests:
        yield evaluate_ranked_case(r,admission_factory(r),rank_contract_path)
