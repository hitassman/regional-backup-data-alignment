"""V2 Task1 experimental refinement from independently verified 738.440578 min schedule.
No changes to production rules, source data, replay or independent validator.
"""
from __future__ import annotations
import json, random, time, sys, traceback, dataclasses, math
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/"src"))
sys.dont_write_bytecode=True
from traffic import load_raw_traffic
from data_loader import load_problem
from event_replay import ReplayEngine,ControlEvent,SLEEP_MODE
from rules import Scenario
from runtime_utils import events_csv,read_events
from independent_validator import validate_trace
from solver import eligible

SRC=ROOT/"experiments/task1_725_refine/results/best_schedule.csv"
OUT=ROOT/"experiments/task1_738_refine/results"
OUT.mkdir(parents=True,exist_ok=True)
rng=random.Random(738440578)
def identity(ev): return tuple(sorted((e.minute,e.action,e.mode,e.group,e.rru) for e in ev))
def change(ev, idx, when):
    out=list(ev);out[idx]=dataclasses.replace(out[idx],minute=max(0,int(when)));return out
def run():
    t0=time.perf_counter()
    data=load_problem(ROOT/"data/current");traffic=load_raw_traffic(ROOT/"data/current")
    engine=ReplayEngine(data,traffic)
    events=read_events(SRC)
    def evaluate(ev):
        try:
            r=engine.replay(Scenario(None),ev)
            if eligible(r,ev):return r
        except (ValueError,AssertionError,OverflowError):
            pass
        return None
    base=evaluate(events)
    assert base is not None and abs(base.duration_h*60-738.440578)<0.01,"Baseline mismatch"
    assert validate_trace(data,events,base)["pass"]
    best,bev=base,events
    seen={identity(bev)};count=0;valid=0
    improvements=[];probes=[]
    deadline=time.perf_counter()+420
    def test(v,description):
        nonlocal best,bev,count,valid
        if time.perf_counter()>=deadline:return False
        if len(v)>24:return False
        key=identity(v)
        if key in seen:return False
        seen.add(key);count+=1
        r=evaluate(v)
        if r:valid+=1
        if len(probes)<170 and (description.startswith("AE") or description.startswith("AR") or description.startswith("joint")):
            probes.append(dict(desc=description,minutes=r.duration_h*60 if r else None))
        if r and r.duration_h>best.duration_h+1e-9:
            audit=validate_trace(data,v,r)
            assert audit["pass"]
            best,bev=r,list(v)
            row=dict(description=description,minutes=r.duration_h*60,actions=len(v),elapsed_seconds=time.perf_counter()-t0)
            improvements.append(row)
            events_csv(OUT/"best_schedule.csv",bev)
            (OUT/"best_replay.json").write_text(json.dumps(r.to_dict(),ensure_ascii=False,indent=2),encoding="utf8")
            print("IMPROVED",json.dumps(row,ensure_ascii=False),flush=True)
            return True
        return False
    def locate(v,mode,group,action="开启",rru=None):
        return next((i for i,x in enumerate(v) if x.group==group and x.mode==mode and x.action==action and (rru is None or x.rru==rru)),None)
    # Phase 1: exhaustive time sweeps of AE3 (540), AR1 (650), AP9_1 (502)
    for group,mode,rru,tag in [("AE3","方式2",None,"AE"),("AR1","方式1",None,"AR"),("AP9","方式4","AP9_1","AP")]:
        idx=locate(bev,mode,group,rru=rru)
        if idx is None:continue
        options=sorted(set(list(range(470,741,5))+list(range(520,741))+[0,240,360,420,450,480,500]))
        for minute in options:
            if time.perf_counter()>=deadline:break
            test(change(bev,idx,minute),f"{tag}:{minute}")
    # Phase 2: pairwise linked shifts of AE and AR, even if neither individually improves.
    # Adjust both using the CURRENT best in a single candidate, including moves across active/depletion events.
    pairs=[(a,b) for a in [500,520,540,555,570,585,595,600,603,610,620,635,650,675,690,700,710,720,730] for b in [540,560,580,600,620,635,650,665,680,700,710,720,730]]
    pairs.sort(key=lambda t:(abs(t[0]-600)+abs(t[1]-630),t))
    for ae,ar in pairs:
        if time.perf_counter()>=deadline:break
        i=locate(bev,"方式2","AE3");j=locate(bev,"方式1","AR1")
        if i is None or j is None:break
        v=change(bev,i,ae);v=change(v,j,ar)
        test(v,f"joint:AE={ae}:AR={ar}")
    # Phase 3: coordinate descent of all late actions from current best.
    focus=[("AE3","方式2",None),("AR1","方式1",None),("AP9","方式4","AP9_1"),("BC2","方式3",None),("AA6","方式1",None),("AC5","方式2",None),("AD6","方式4","AD6_1"),("AM1","方式4","AM1_1"),("AO3","方式4","AO3_1")]
    deltas=[-90,-60,-45,-30,-20,-15,-10,-5,-2,-1,1,2,5,10,15,20,30,45,60,90]
    for sweep in range(3):
        if time.perf_counter()>=deadline:break
        for group,mode,rru in focus:
            indices=[i for i,x in enumerate(bev) if x.group==group and x.mode==mode and (rru is None or x.rru==rru)]
            for idx in indices:
                original=bev[idx].minute
                for d in deltas:
                    if time.perf_counter()>=deadline:break
                    test(change(bev,idx,original+d),f"coordinate:{sweep}:{group}:{original+d}")
    # Phase 4: targeted group add, removing a few group-wake actions.
    for group,mode,rru in focus[:6]:
        if time.perf_counter()>=deadline:break
        idx=locate(bev,mode,group,rru=rru)
        if idx is not None:test([x for i,x in enumerate(bev) if i!=idx],f"drop:{group}")
    currentgroups={x.group for x in bev if x.mode!="方式4"}
    candidates=[(g,m) for g,m in engine.preferred.items() if m is not None and g not in currentgroups]
    rng.shuffle(candidates)
    for group,mode in candidates:
        if time.perf_counter()>=deadline:break
        for minute in [0,240,360,420,480,540,570,600,620,640,660,680,700,715,725,735]:
            if time.perf_counter()>=deadline:break
            test(bev+[ControlEvent(minute,"开启",SLEEP_MODE[mode],group)],f"add:{group}:{minute}")
    # Phase 5: multi-coordinate plateaus, occasionally 3 actions
    mutable=lambda ev:[i for i,x in enumerate(ev) if x.minute>0 and x.mode!="方式4" or (x.group=="AP9" and x.rru=="AP9_1")]
    while time.perf_counter()<deadline:
        ids=mutable(bev)
        if len(ids)<2:break
        j=rng.choice([2,2,3]);v=list(bev)
        for idx in rng.sample(ids,min(j,len(ids))):
            delta=rng.choice([-90,-60,-30,-15,-5,-1,1,5,15,30,60,90])
            v=change(v,idx,v[idx].minute+delta)
        test(v,"multi")
    final=engine.replay(Scenario(None),bev)
    audit=validate_trace(data,bev,final)
    assert audit["pass"] and eligible(final,bev)
    events_csv(OUT/"best_schedule.csv",bev)
    (OUT/"best_replay.json").write_text(json.dumps(final.to_dict(),ensure_ascii=False,indent=2),encoding="utf8")
    (OUT/"audit.json").write_text(json.dumps(audit,ensure_ascii=False,indent=2),encoding="utf8")
    validtrace=[p for p in final.trace if p["valid"]]
    result=dict(model="V2 2.1.1",original_minutes=base.duration_h*60,best_minutes=final.duration_h*60,improvement_minutes=(final.duration_h-base.duration_h)*60,attempts=count,valid_candidates=valid,elapsed_seconds=time.perf_counter()-t0,independent_pass=True,actions=len(bev),new_record=final.duration_h>base.duration_h+1e-9,minimum_covered=min(p["coverage_grids"] for p in validtrace),minimum_working_sources=min(p["working_sources"] for p in validtrace),maximum_unallocated_gb=max(p["unallocated_gb"] for p in validtrace),termination=final.reason,improvements=improvements,probes=probes)
    (OUT/"summary.json").write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding="utf8")
    print("FINAL",json.dumps({k:v for k,v in result.items() if k not in ("improvements","probes")},ensure_ascii=False),flush=True)
if __name__=="__main__":
    try:run()
    except BaseException:
        traceback.print_exc()
        raise
