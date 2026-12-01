"""Strict export and legacy objective definitions; no native execution here."""
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
import math
import pandas as pd
import numpy as np
from . import wufi_evaluation as N
from . import wufi_project_serializer as S

@dataclass(frozen=True)
class ExportContract:
    timestamps: tuple[str,...]
    width: int  # numeric columns, excluding timestamp
    temperature_columns: tuple[int,...]  # 1-based numeric positions
    rh_columns: tuple[int,...]
    layer_water_columns: tuple[int,...]
    total_water_column: int
    datetime_format: str = "%Y-%m-%dT%H:%M:%S"

def need(ok,msg):
    N.require(ok,"OBJECTIVE_CONTRACT",msg)

def validate_contract(c):
    need(type(c.width) is int and c.width>0,"Invalid declared width")
    need(len(c.timestamps)>=2,"Explicit nontrivial timestamp axis required")
    dates=[datetime.strptime(t,c.datetime_format) for t in c.timestamps]
    need(all(a<b for a,b in zip(dates,dates[1:])),"Expected timestamps not strictly increasing")
    need(len(c.temperature_columns)==len(c.rh_columns)>0 and bool(c.layer_water_columns),"Incomplete course registry")
    columns=(*c.temperature_columns,*c.rh_columns,*c.layer_water_columns,c.total_water_column)
    need(all(type(i) is int and 1<=i<=c.width for i in columns) and len(set(columns))==len(columns),"Invalid or overlapping column registry")

def read_export(path,c):
    validate_contract(c)
    rows=[]
    with Path(path).open("r",encoding="ascii") as f:
        for i,line in enumerate(f):
            fields=line.split()
            need(len(fields)==c.width+1,"Unexpected row width")
            need(i<len(c.timestamps) and fields[0]==c.timestamps[i],"Unexpected, missing or unordered timestamp")
            rows.append(fields[1:])
    need(len(rows)==len(c.timestamps),"Incomplete declared timestamp axis")
    # Same numeric conversion as historical summary, but no coercion of bad values.
    data=pd.DataFrame(rows)
    for k in data.columns:
        data[k]=pd.to_numeric(data[k].str.replace(",",".",regex=False),errors="raise")
    need(np.isfinite(data.to_numpy(dtype=float)).all(),"Nonfinite export course")
    return data

def water_summary(path,c):
    data=read_export(path,c)
    names=[f"Layer {k}" for k in range(1,len(c.layer_water_columns)+1)]+["Total construction"]
    result={}
    for name,i in zip(names,(*c.layer_water_columns,c.total_water_column)):
        v=data.iloc[:,i-1]
        first=float(v.iloc[0]);last=float(v.iloc[-1])
        result.update({f"{name} mean water content":float(v.mean(skipna=True)),
                       f"{name} maximum water content":float(v.max(skipna=True)),
                       f"{name} initial water content":first,
                       f"{name} final water content":last,
                       f"{name} water accumulation":last-first})
    need(all(math.isfinite(v) for v in result.values()),"Nonfinite summary")
    return result

def one(items,name):
    need(len(items)==1,"Missing or ambiguous "+name)
    return items[0]

def number(raw):
    x=float(raw.strip().replace(",","."))
    need(math.isfinite(x),"Nonfinite thermal property")
    return x

def u_value(project,version,*,surface_resistance_confirmed):
    need(surface_resistance_confirmed is True,"Explicit surface resistance convention required")
    _,_,case=N.checked_project(project,version,"OBJECTIVE_PROJECT")
    comp=case.find("Component")
    layers=comp.findall("./Layers/Layer")
    need(bool(layers),"No construction layers")
    sc=comp.find("./SurfaceTransfer/Scalars")
    need(sc is not None,"Surface transfer scalars missing")
    resistances=[]
    for name in ("HeatTransferCoeffExt","HeatTransferCoeffInt"):
        r=number(one(sc.findall(f"./Scalar[@name='{name}']"),name).get("value"))
        need(r>=0,"Negative surface resistance")
        resistances.append(r)
    total=resistances[0]+resistances[1]
    for layer in layers:
        d=float(S.validate_layer_thickness(layer))
        design=layer.findall(".//Scalar[@name='Thermal Conductivity, Design Value']")
        dry=layer.findall(".//Scalar[@name='Thermal Conductivity, Dry, 10°C']")
        need(len(design)<=1 and len(dry)<=1,"Ambiguous thermal conductivity")
        raw=design[0].get("value","").strip() if design else ""
        if not raw:
            raw=one(dry,"dry conductivity").get("value","")
        lam=number(raw)
        need(lam>0,"Nonpositive thermal conductivity")
        total+=d/lam
    need(math.isfinite(total) and total>0,"Invalid thermal resistance")
    return 1./total

@dataclass(frozen=True)
class LayerLimit:
    layer: int
    maximum: float
    accumulation: float

@dataclass(frozen=True)
class RankContract:
    u_target: float
    limits: tuple[LayerLimit,...]

def rank_design(summary,u,thickness,c):
    need(math.isfinite(c.u_target) and c.u_target>0 and math.isfinite(u) and u>0,"Invalid U target/value")
    thickness=float(S.thickness(thickness))
    need(len({x.layer for x in c.limits})==len(c.limits),"Duplicate layer constraint")
    total=0.
    total+=max(0.,u/c.u_target-1)
    for lim in c.limits:  # ordered, preserving original floating-point summation
        need(type(lim.layer) is int and lim.layer>0,"Invalid constraint layer")
        need(math.isfinite(lim.maximum) and lim.maximum>0 and math.isfinite(lim.accumulation) and lim.accumulation>0,"Invalid moisture constraint")
        maximum=summary[f"Layer {lim.layer} maximum water content"]
        accumulation=summary[f"Layer {lim.layer} water accumulation"]
        need(math.isfinite(maximum) and math.isfinite(accumulation),"Nonfinite moisture result")
        total+=max(0.,maximum/lim.maximum-1.)
        total+=max(0.,accumulation/lim.accumulation-1.)
    need(math.isfinite(total),"Nonfinite total violation")
    return (0,thickness,u) if total==0. else (1,total,thickness)

def report(project,asc,version,export,rank,layer_index,thickness,*,surface_resistance_confirmed):
    _,_,case=N.checked_project(project,version,"OBJECTIVE_PROJECT")
    layers=case.findall("./Component/Layers/Layer")
    need(len(layers)==len(export.layer_water_columns),"Layer registry mismatch")
    need(type(layer_index) is int and 1<=layer_index<=len(layers),"Invalid target layer")
    need(S.validate_layer_thickness(layers[layer_index-1])==S.thickness(thickness),"Actual thickness differs from declared parameter")
    summary=water_summary(asc,export)
    u=u_value(project,version,surface_resistance_confirmed=surface_resistance_confirmed)
    r=rank_design(summary,u,thickness,rank)
    return dict(thickness_m=float(S.thickness(thickness)),u_value=u,water_content=summary,rank=list(r),
                feasible=r[0]==0,rows=len(export.timestamps),
                layer_water_unit="kg/m3",total_water_unit="kg/m2",
                mean_policy="arithmetic sample mean including initial row")
