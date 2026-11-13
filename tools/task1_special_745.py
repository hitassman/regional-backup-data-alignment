"""Isolated, experiment-only V2 Task1 optimization from verified 745-minute schedule.

Device-specific perturbations allowed here, but never override official physics or validator.
"""
from __future__ import annotations
import sys,time,random,json,math,traceback,dataclasses,csv
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/"src"))
sys.dont_write_bytecode=True
from data_loader import load_problem
from traffic import load_raw_traffic
from event_replay import ReplayEngine,ControlEvent,SLEEP_MODE
from rules import Scenario
from solver import eligible
from independent_validator import validate_trace
from runtime_utils import events_csv,read_events

SRC=ROOT/"experiments/task1_738_refine/results/best_schedule.csv"
OUT=ROOT/"experiments/task1_745_special/results"
OUT.mkdir(parents=True,exist_ok=True)
rng=random.Random(745391677)
def identity(ev):return tuple(sorted((x.minute,x.action,x.mode,x.group,x.rru) for x in ev))
def update(ev, i, minute):
    v=list(ev);v[i]=dataclasses.replace(v[i],minute=max(0,int(minute)));return v
def main():
    started=time.perf_counter()
    d=load_problem(ROOT/"data/current");tr=load_raw_traffic(ROOT/"data/current")
    engine=ReplayEngine(d,tr);original=read_events(SRC)
    def evaluate(ev):
        try:
            r=engine.replay(Scenario(None),ev)
            return r if eligible(r,ev) else None
        except (ValueError,AssertionError,OverflowError):return None
    r=evaluate(original)
    assert r is not None and abs(r.duration_h*60-745.391677)<.02
    assert validate_trace(d,original,r)["pass"]
    best=r;best_ev=list(original)
    seen={identity(best_ev)}
    attempts=0;valid=0;improvements=[];scores=[]
    hard_end=time.perf_counter()+560
    def test(ev,tag):
        nonlocal attempts,valid,best,best_ev
        if time.perf_counter()>=hard_end:return False
        key=identity(ev)
        if key in seen:return False
        seen.add(key);attempts+=1
        rr=evaluate(ev)
        if rr:valid+=1
        if tag.startswith("probe") and len(scores)<700:
            scores.append(dict(tag=tag,minutes=rr.duration_h*60 if rr else None))
        if rr is None or rr.duration_h<=best.duration_h+1e-9:return False
        audit=validate_trace(d,ev,rr);assert audit["pass"]
        best=rr;best_ev=list(ev)
        row=dict(tag=tag,minutes=rr.duration_h*60,actions=len(ev),at_seconds=time.perf_counter()-started)
        improvements.append(row)
        events_csv(OUT/"best_schedule.csv",best_ev)
        (OUT/"best_replay.json").write_text(json.dumps(rr.to_dict(),ensure_ascii=False,indent=2),encoding="utf8")
        print("IMPROVED",json.dumps(row,ensure_ascii=False),flush=True)
        return True
    def find(ev,group,mode=None,action=None,rru=None):
        return next((i for i,x in enumerate(ev) if x.group==group and (mode is None or x.mode==mode) and (action is None or x.action==action) and (rru is None or x.rru==rru)),None)
    # Step 1: fine time sweeps for the tight 4 sources + AP/BC
    targets=[("AE3","方式2",None),("AC5","方式2",None),("AM1","方式4","AM1_1"),("AR1","方式1",None),("AP9","方式4","AP9_1"),("BC2","方式3",None)]
    for group,mode,rru in targets:
        i=find(best_ev,group,mode,"开启",rru)
        if i is None:continue
        base=best_ev[i].minute
        seq=list(range(max(0,base-20),min(750,base+40)))
        seq+=list(range(max(0,base-100),min(750,base+100),5))
        for tm in dict.fromkeys(seq):
            if time.perf_counter()>=hard_end:break
            test(update(best_ev,i,tm),f"probe:{group}:{tm}")
    # Step 2: local pairwise coordination; explore important 1..25 minute tradeoffs.
    for a,b in [(0,1),(0,2),(0,3),(1,2),(1,3),(2,3),(3,4),(2,4),(4,5),(0,4)]:
        if time.perf_counter()>=hard_end:break
        ga,ma,ra=targets[a];gb,mb,rb=targets[b]
        idx_a=find(best_ev,ga,ma,"开启",ra);idx_b=find(best_ev,gb,mb,"开启",rb)
        if idx_a is None or idx_b is None:continue
        ca=best_ev[idx_a].minute;cb=best_ev[idx_b].minute
        for da in [-30,-20,-10,-5,-2,-1,1,2,5,10,20,30]:
            for db in [-30,-20,-10,-5,-2,-1,1,2,5,10,20,30]:
                if time.perf_counter()>=hard_end:break
                v=update(best_ev,idx_a,ca+da);v=update(v,idx_b,cb+db)
                test(v,f"pair:{ga}:{da}:{gb}:{db}")
    # Step 3: try removing or postponing current wake actions and selectively closing mode-4 RRU.
    groups_awake={x.group for x in best_ev if x.mode!="方式4"}
    all_mode4=[(rr,row.group) for rr,row in engine.rrus.items() if row.carrier_shutdown]
    rng.shuffle(all_mode4)
    for rr,group in all_mode4:
        if time.perf_counter()>=hard_end:break
        # If initially enabled, turning it off late may prolong a source at cost of reallocation.
        if any(x.rru==rr and x.action=="关闭" for x in best_ev):continue
        for minute in [360,420,480,540,600,650,680,700,715,725,730,735,740]:
            if time.perf_counter()>=hard_end:break
            test(best_ev+[ControlEvent(minute,"关闭","方式4",group,rr)],f"mode4_off:{rr}:{minute}")
    # Step 4: low overhead after a good incumbent—perturb 2-4 actions while preserving integer minutes.
    while time.perf_counter()<hard_end:
        candidates=[i for i,x in enumerate(best_ev) if x.minute>0]
        if not candidates:break
        idxs=rng.sample(candidates,min(len(candidates),rng.choice([2,2,3,4])))
        ev=list(best_ev)
        for idx in idxs:
            delta=rng.choice([-60,-30,-20,-15,-10,-5,-2,-1,1,2,5,10,15,20,30,60])
            ev=update(ev,idx,ev[idx].minute+delta)
        test(ev,"random_joint")
    final=engine.replay(Scenario(None),best_ev);audit=validate_trace(d,best_ev,final)
    assert audit["pass"] and eligible(final,best_ev)
    events_csv(OUT/"best_schedule.csv",best_ev)
    (OUT/"best_replay.json").write_text(json.dumps(final.to_dict(),ensure_ascii=False,indent=2),encoding="utf8")
    (OUT/"audit.json").write_text(json.dumps(audit,ensure_ascii=False,indent=2),encoding="utf8")
    validtrace=[q for q in final.trace if q["valid"]]
    summary=dict(original_minutes=r.duration_h*60,best_minutes=final.duration_h*60,delta_minutes=(final.duration_h-r.duration_h)*60,trials=attempts,valid_candidates=valid,elapsed_seconds=time.perf_counter()-started,independent_pass=True,events=len(best_ev),minimum_coverage=min(q["coverage_grids"] for q in validtrace),minimum_working_sources=min(q["working_sources"] for q in validtrace),maximum_unallocated_gb=max(q["unallocated_gb"] for q in validtrace),reason=final.reason,improvements=improvements,probes=scores)
    (OUT/"summary.json").write_text(json.dumps(summary,ensure_ascii=False,indent=2),encoding="utf8")
    print("FINAL",json.dumps({k:v for k,v in summary.items() if k not in ("improvements","probes")},ensure_ascii=False),flush=True)
if __name__=="__main__":
    try:main()
    except BaseException:
        traceback.print_exc();raise
