"""Explicit physical parameter adapters for the qualified WUFI IC policies.

Supported scope: unmonitored final-layer thickness with layer-local coordinates;
uniform, explicitly coupled storage scaling in selected layers, preserving RH.
Other material laws, monitor remapping, IC modes and cases require their own
adapter and independent native acceptance. No automatic physics inference.
"""
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation, localcontext
from pathlib import Path
from typing import Mapping
from xml.sax.saxutils import escape
import json
import re
import zipfile

from . import wufi_project_serializer as S
from . import wufi_evaluation as N

@dataclass(frozen=True)
class PhysicalSource:
    project: Path
    digest: str
    inputs: Mapping[str,str]
    solver_version: str

@dataclass(frozen=True)
class FinalLayerThickness:
    layer_index: int
    thickness_m: str

@dataclass(frozen=True)
class CoupledStorageScale:
    layer_indices: tuple[int,...]
    alpha: str

@dataclass(frozen=True)
class PreparedCandidate:
    project: Path
    digest: str
    inputs: Mapping[str,str]
    parameter_policy: str
    ic_policy: str
    receipt: Path
    receipt_sha: str

def need(ok, message, code="PARAMETER_POLICY_UNSUPPORTED"):
    N.require(ok,code,message)

def dec(value):
    try:
        v=Decimal(str(value).strip().replace(",","."))
    except (InvalidOperation,ValueError,TypeError) as e:
        raise N.EvaluationFailure("PARAMETER_INVALID","Invalid decimal") from e
    need(v.is_finite(),"Nonfinite decimal","PARAMETER_INVALID")
    return v

def number(v):
    s=format(v,"f")
    return s.rstrip("0").rstrip(".") if "." in s else s

def one(items, name):
    need(len(items)==1,"Missing or ambiguous "+name)
    return items[0]

def match(raw,pattern):
    return one(list(re.finditer(pattern,raw,flags=re.S)),"literal XML token")

def scope(raw,tag,selector,value,start=0,end=None,closing=False):
    end=len(raw) if end is None else end
    attr=fr'(?=[^>]*\b{re.escape(selector)}="{re.escape(str(value))}")'
    tail=fr'[^>]*>.*?</{tag}>' if closing else r'[^>]*/>'
    m=match(raw[start:end],fr'<{tag}\b{attr}{tail}'.encode("utf-8"))
    return start+m.start(),start+m.end()

class EditPlan:
    def __init__(self,raw,root):
        self.raw=raw
        self.root=root
        self.edits=[]
        self.changes={}
    def add(self,node,field,old,new,start,end,token,replacement):
        need(id(node) not in self.changes,"Duplicate planned XML node edit")
        need(self.raw[start:end].count(token)==1,"Missing or ambiguous exact byte token")
        i=self.raw.index(token,start,end)
        self.edits.append(S.ByteEdit(i,token,replacement))
        self.changes[id(node)]=(field,old,new)
    def attr(self,node,key,new,span):
        old=node.get(key)
        need(old is not None,"Missing XML attribute")
        if old==new:return
        a,b=span
        token=f'{key}="{escape(old)}"'.encode("utf-8")
        repl=f'{key}="{escape(new)}"'.encode("utf-8")
        self.add(node,"@"+key,old,new,a,b,token,repl)
    def text(self,node,new,span=None):
        old=node.text
        need(old is not None and isinstance(node.tag,str),"Missing XML text")
        if old==new:return
        a,b=span or (0,len(self.raw))
        token=f'<{node.tag}>{escape(old)}</{node.tag}>'.encode("utf-8")
        repl=f'<{node.tag}>{escape(new)}</{node.tag}>'.encode("utf-8")
        self.add(node,"text",old,new,a,b,token,repl)
    def finalize(self):
        edits=sorted(self.edits,key=lambda e:e.start)
        allowed=tuple((p,*self.changes[id(n)]) for n,p in N.walk(self.root) if id(n) in self.changes)
        need(len(edits)==len(allowed)>0,"Empty or incomplete physical edit plan")
        new=S.apply_byte_edits(self.raw,edits)
        need(S.semantic_diff(self.raw,new)==allowed,"Unexpected semantic edit")
        return edits,allowed

def scalar(parent,name):
    return one(parent.findall(f"./Scalars/Scalar[@name='{name}']"),"scalar "+name)

def table(layer,idx):
    f=one(layer.findall(f"./Material/Functions/Function[@id='{idx}']"),"function "+idx)
    need(f.findtext("Generated")=="FALSE","Explicit non-generated function required")
    items=f.find("Items")
    need(items is not None,"Function items missing")
    if idx=="1":
        need((items.get("xunit") or "").strip()=="-" and (items.get("yunit") or "").strip()=="kg/m³","Unsupported storage table units")
    else:
        need((items.get("xunit") or "").strip()=="kg/m³","Unsupported moisture-dependent table units")
    rows=items.findall("Item")
    need(len(rows)>1 and int(items.get("Count"))==len(rows),"Function count mismatch")
    need(len({e.get("Index") for e in rows})==len(rows),"Duplicate function item index")
    x=[dec(e.get("x")) for e in rows];y=[dec(e.get("y")) for e in rows]
    need(all(a<b for a,b in zip(x,x[1:])) and all(v>=0 for v in y),"Invalid tabulated function axes")
    return rows,x,y

def profile_rows(src,expected):
    need(S.sha256(src)==expected,"Original profile digest mismatch","INPUT_HASH")
    rows=[]
    for line in src.read_bytes().splitlines(keepends=True):
        m=re.fullmatch(rb"([0-9]+(?:\.[0-9]+)?)([ \t]+)([^\r\n]+)(\r?\n)?",line)
        need(m is not None,"Unsupported initial-profile format")
        x=dec(m[1].decode("ascii"));v=dec(m[3].decode("ascii"))
        rows.append((x,v,line,m[1],m[2],m[3],m[4] or b""))
    need(len(rows)>=2 and all(a[0]<b[0] for a,b in zip(rows,rows[1:])),"Non-monotone IC profile")
    return rows

def save_profile(src,dest,expected,rows,out,changed):
    with dest.open("xb") as f:f.write(b"".join(out))
    need(dest.read_bytes().splitlines(keepends=True)==out,"Derived profile readback differs","INPUT_SNAPSHOT")
    need(S.sha256(src)==expected,"Original profile changed","INPUT_MUTATION")
    return dict(name=dest.name,original_sha=expected,derived_sha=S.sha256(dest),rows=len(rows),changed_rows=changed)

def geometry_profile(src,dest,expected,bound,old_end,new_end):
    rows=profile_rows(src,expected)
    need(rows[0][0]==0 and rows[-1][0]==old_end,"Geometry IC domain does not match wall")
    out=[];coords=[];count=0
    with localcontext() as ctx:
        ctx.prec=50
        factor=(new_end-bound)/(old_end-bound)
        for x,v,line,xt,sep,vt,nl in rows:
            xp=x if x<bound else (bound+(x-bound)*factor).quantize(Decimal("0.000000001"))
            need((x<bound)==(xp<bound),"Mapped row crossed material interface")
            coords.append(xp)
            if xp==x:out.append(line)
            else:
                out.append(format(xp,".9f").encode("ascii")+sep+vt+nl);count+=1
    need(coords[0]==0 and coords[-1]==new_end and all(a<b for a,b in zip(coords,coords[1:])),"Mapped profile endpoints/order invalid")
    return save_profile(src,dest,expected,rows,out,count)

def inverse_linear(x,y,value):
    need(y[0]<=value<=y[-1],"Initial moisture outside storage domain")
    for k in range(len(y)-1):
        if y[k]<=value<=y[k+1]:
            return x[k]+(x[k+1]-x[k])*(value-y[k])/(y[k+1]-y[k])
    raise N.EvaluationFailure("PARAMETER_INVALID","Initial moisture inversion failed")

def storage_profile(src,dest,expected,ranges,curves,alpha,end):
    rows=profile_rows(src,expected)
    need(rows[0][0]==0 and rows[-1][0]==end,"Storage IC domain does not match wall")
    out=[];count=0;worst=Decimal(0);hits=set()
    with localcontext() as ctx:
        ctx.prec=50
        for x,v,line,xt,sep,vt,nl in rows:
            need(all(x not in (a,b) for a,b,_ in ranges),"Ambiguous exact target-layer interface row")
            selected=[k for a,b,k in ranges if a<x<b]
            if not selected:out.append(line);continue
            k=one(selected,"target layer at IC row");hits.add(k)
            xx,yy=curves[k];value=v*alpha
            old_phi=inverse_linear(xx,yy,v)
            new_phi=inverse_linear(xx,[q*alpha for q in yy],value)
            worst=max(worst,abs(old_phi-new_phi))
            out.append(xt+sep+format(value,"f").encode("ascii")+nl);count+=1
    need(hits==set(curves) and worst<=Decimal("1e-12"),"IC coverage or RH preservation failed")
    q=save_profile(src,dest,expected,rows,out,count)
    q["max_RH_fraction_difference"]=float(worst)
    return q

def common(source):
    need(S.sha256(source.project)==source.digest,"Source digest mismatch","SOURCE_HASH")
    raw,root,case=N.checked_project(source.project,source.solver_version,"SOURCE_ARCHIVE")
    N.check_refs(case,source.inputs);N.verify_manifest(source.inputs,"INPUT_HASH")
    comp=case.find("Component")
    need(comp is not None and comp.findtext("InitialRHID")=="2" and comp.findtext("InitialTempID")=="1"
        and comp.findtext("InitialRHUnitsID")=="0" and comp.findtext("InitialTempUnitsID")=="0",
        "Only the qualified external kg/m3 moisture and temperature IC modes are supported")
    layers=comp.findall("./Layers/Layer")
    need([l.get("Index") for l in layers]==[str(i+1) for i in range(len(layers))],"Noncanonical layer registry")
    ts=[S.validate_layer_thickness(l) for l in layers]
    return raw,root,comp,layers,ts

def geometry(source,request,d,raw,root,comp,layers,ts):
    k=request.layer_index
    need(type(k) is int and k==len(layers),"Only the final layer geometry policy is qualified")
    layer=layers[-1]
    need(not layer.findall("./MonitorPositions/MonitorPosition"),"Final layer has requested monitors")
    try:
        v=S.thickness(request.thickness_m)
    except S.ProjectValidationError as e:
        raise N.EvaluationFailure("PARAMETER_INVALID",str(e)) from e
    need(v!=ts[-1] and v==v.quantize(Decimal("0.000000001")),"Thickness must differ and fit the 1-nm coordinate grid","PARAMETER_INVALID")
    bound=sum(ts[:-1]);old_end=sum(ts);new_end=bound+v
    plan=EditPlan(raw,root);span=scope(raw,"Layer","Index",k,closing=True)
    t=scalar(layer,"Thickness");m=one(layer.findall("./Material/Thickness"),"material thickness")
    plan.attr(t,"value",number(v),scope(raw,"Scalar","name","Thickness",*span))
    plan.text(m,number(v),span)
    expected=dict(source.inputs);receipts=[]
    for tag in ("FileInitialRH","FileInitialTemp"):
        node=one(comp.findall(tag),tag);src=Path(node.text);dest=d/src.name
        h=expected.pop(str(src));q=geometry_profile(src,dest,h,bound,old_end,new_end)
        expected[str(dest)]=q["derived_sha"];receipts.append(q)
        plan.text(node,str(dest))
    edits,allowed=plan.finalize()
    return edits,allowed,expected,receipts,f"final layer {k}: {ts[-1]} -> {v} m","preserve layer-local T and w profiles"

def storage(source,request,d,raw,root,comp,layers,ts):
    indices=request.layer_indices
    need(bool(indices) and all(type(k) is int and 1<=k<=len(layers) for k in indices)
         and len(indices)==len(set(indices)),"Invalid storage target layer registry","PARAMETER_INVALID")
    alpha=dec(request.alpha)
    need(alpha>0 and alpha!=1,"Positive nonidentity multiplier required","PARAMETER_INVALID")
    plan=EditPlan(raw,root);ranges=[];curves={};x=Decimal(0)
    with localcontext() as ctx:
        ctx.prec=50
        for k,(layer,t) in enumerate(zip(layers,ts),1):
            if k not in indices:x+=t;continue
            span=scope(raw,"Layer","Index",k,closing=True)
            mat=layer.find("Material")
            for name in ("Reference Water Content","Typical Built-In Moisture"):
                need(not (scalar(mat,name).get("value") or "").strip(),"Unsupported linked moisture scalar")
            sat=scalar(mat,"Free Water Saturation");sat0=dec(sat.get("value"))
            por=dec(scalar(mat,"Porosity").get("value"))
            rows,xx,yy=table(layer,"1")
            need(xx[0]==0 and xx[-1]==1 and yy[0]==0 and all(a<b for a,b in zip(yy,yy[1:])),"Storage curve must span RH=0..1 and be strictly increasing")
            need(abs(sat0-yy[-1])<=Decimal(".0001") and 0<por<=1 and 0<sat0*alpha<=1000*por,"Saturation/porosity constraint","PARAMETER_INVALID")
            need(abs((sat0-yy[-1])*alpha)<=Decimal(".0001"),"Scaled saturation rounding constraint","PARAMETER_INVALID")
            curves[k]=(xx,yy);ranges.append((x,x+t,k))
            for parent,name in ((mat,"Free Water Saturation"),(layer,"InitialWC")):
                node=scalar(parent,name);old=dec(node.get("value"))
                need(old>=0 and old<=sat0,"Moisture scalar outside valid domain","PARAMETER_INVALID")
                if old*alpha!=old:
                    plan.attr(node,"value",number(old*alpha),scope(raw,"Scalar","name",name,*span))
            for fid in ("1","2","3","4"):
                rs,tx,ty=table(layer,fid);field="y" if fid=="1" else "x"
                if fid!="1":need(tx[0]>=0 and tx[-1]<=sat0+Decimal(".0001"),"Transport axis exceeds original saturation")
                fspan=scope(raw,"Function","id",fid,*span,closing=True)
                for node in rs:
                    old=dec(node.get(field));new=number(old*alpha)
                    if old*alpha==old:continue
                    plan.attr(node,field,new,scope(raw,"Item","Index",node.get("Index"),*fspan))
            x+=t
    node=one(comp.findall("FileInitialRH"),"moisture profile");src=Path(node.text);dest=d/src.name
    expected=dict(source.inputs);h=expected.pop(str(src))
    q=storage_profile(src,dest,h,ranges,curves,alpha,sum(ts));expected[str(dest)]=q["derived_sha"]
    plan.text(node,str(dest))
    edits,allowed=plan.finalize()
    return edits,allowed,expected,[q],f"explicit coupled storage scale {alpha}; layers {tuple(indices)}","preserve initial RH via layer-specific water-content scaling"

def prepare(source:PhysicalSource,request,directory:Path):
    d=Path(directory)
    need(d.is_absolute(),"Absolute preparation directory required","PARAMETER_INVALID")
    d.mkdir(parents=True,exist_ok=False)
    try:
        raw,root,comp,layers,ts=common(source)
        if isinstance(request,FinalLayerThickness):
            edits,allowed,inputs,profiles,policy,ic=geometry(source,request,d,raw,root,comp,layers,ts)
        elif isinstance(request,CoupledStorageScale):
            edits,allowed,inputs,profiles,policy,ic=storage(source,request,d,raw,root,comp,layers,ts)
        else:raise N.EvaluationFailure("PARAMETER_POLICY_UNSUPPORTED","Explicit qualified parameterization required")
        p=d/"prepared.w6p"
        publication=S.publish_candidate(source.project,p,source.digest,edits,allowed)
        _,_,c=N.checked_project(p,source.solver_version,"STAGED_PUBLICATION")
        N.check_refs(c,inputs);N.verify_manifest(inputs,"INPUT_HASH")
        N.verify_manifest(source.inputs,"INPUT_MUTATION")
        need(S.sha256(source.project)==source.digest,"Original source changed","SOURCE_MUTATION")
        receipt=d/"PARAMETER_PREPARATION.json"
        N.write_json(receipt,dict(status="PREPARED_PHYSICAL_CANDIDATE",publication=publication,
            original_source=str(source.project),original_source_sha=source.digest,original_inputs=dict(source.inputs),
            inputs=inputs,parameter_policy=policy,ic_policy=ic,profiles=profiles,allowed_diff=allowed))
        return PreparedCandidate(p,publication["candidate_sha"],inputs,policy,ic,receipt,S.sha256(receipt))
    except Exception as e:
        N.write_json(d/"PREPARATION_FAILED.json",dict(status="QUARANTINED",failure_code=getattr(e,"code","PARAMETER_OR_IO_FAILURE"),error=str(e),objective_available=False))
        raise

def evaluation_spec(candidate:PreparedCandidate,directory,executable,lock,version,mask,timeout_s,contract_id):
    need(S.sha256(candidate.receipt)==candidate.receipt_sha,"Preparation receipt changed","SOURCE_HASH")
    r=json.loads(candidate.receipt.read_text(encoding="utf-8"))
    need(r["status"]=="PREPARED_PHYSICAL_CANDIDATE" and r["publication"]["candidate_sha"]==candidate.digest
         and r["inputs"]==dict(candidate.inputs) and r["parameter_policy"]==candidate.parameter_policy
         and r["ic_policy"]==candidate.ic_policy,"Candidate preparation receipt mismatch","SOURCE_HASH")
    need(S.sha256(candidate.project)==candidate.digest and S.sha256(Path(r["original_source"]))==r["original_source_sha"],"Candidate lineage changed","SOURCE_HASH")
    N.verify_manifest(r["original_inputs"],"INPUT_MUTATION")
    N.verify_manifest(candidate.inputs,"INPUT_MUTATION")
    return N.EvaluationSpec(candidate.project,candidate.digest,candidate.inputs,Path(directory),Path(executable),Path(lock),version,mask,timeout_s,contract_id,candidate.parameter_policy,candidate.ic_policy)
