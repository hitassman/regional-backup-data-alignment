"""Experiment-only Task1 local search starting at independently verified 762.691256 minutes.
All candidates are checked by unchanged V2.1.1 replay and independent validator on improvement.
"""
from __future__ import annotations
from pathlib import Path
import sys,time,random,json,dataclasses,traceback,math
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT/"src"));sys.dont_write_bytecode=True
from data_loader import load_problem
from traffic import load_raw_traffic
from event_replay import ReplayEngine,ControlEvent,SLEEP_MODE
from rules import Scenario
from runtime_utils import read_events,events_csv
from solver import eligible
from independent_validator import validate_trace

SEED=762691256; rng=random.Random(SEED)
SRC=ROOT/"experiments/task1_745_special/results/best_schedule.csv"
OUT=ROOT/"experiments/task1_762_special/results";OUT.mkdir(parents=True,exist_ok=True)
def key(ev):return tuple(sorted((x.minute,x.action,x.mode,x.group,x.rru) for x in ev))
def changed(ev,idx,t):
    a=list(ev);a[idx]=dataclasses.replace(a[idx],minute=max(0,int(t)));return a
def main():
    begin=time.perf_counter()
    data=load_problem(ROOT/"data/current");traffic=load_raw_traffic(ROOT/"data/current");engine=ReplayEngine(data,traffic)
    def evaluate(ev):
        try:
            r=engine.replay(Scenario(None),ev)
            if eligible(r,ev):return r
        except (ValueError,AssertionError,OverflowError):pass
        return None
    initial=read_events(SRC);start=evaluate(initial)
    assert start is not None and abs(start.duration_h*60-762.691256)<.02
    assert validate_trace(data,initial,start)["pass"]
    incumbent=list(initial);best=start;seen={key(initial)}
    trials=0;valid=0;improvements=[];probe=[]
    deadline=time.perf_counter()+660
    def test(candidate,tag):
        nonlocal incumbent,best,trials,valid
        if time.perf_counter()>=deadline:return False
        if len(candidate)>30:return False
        k=key(candidate)
        if k in seen:return False
        seen.add(k);trials+=1
        r=evaluate(candidate)
        if r:valid+=1
        if tag.startswith("tail") and len(probe)<300:
            probe.append(dict(tag=tag,minutes=r.duration_h*60 if r else None))
        if r and r.duration_h>best.duration_h+1e-9:
            audit=validate_trace(data,candidate,r);assert audit["pass"]
            incumbent=list(candidate);best=r
            ent=dict(tag=tag,minutes=r.duration_h*60,actions=len(candidate),seconds=time.perf_counter()-begin)
            improvements.append(ent);print("BEST",json.dumps(ent),flush=True)
            events_csv(OUT/"best_schedule.csv",incumbent)
            (OUT/"best_replay.json").write_text(json.dumps(r.to_dict(),ensure_ascii=False,indent=2),encoding="utf8")
            return True
        return False
    def index(g,mode=None,action="开启",rru=None):
        return next((i for i,x in enumerate(incumbent) if x.group==g and (mode is None or x.mode==mode) and x.action==action and (rru is None or x.rru==rru)),None)
    # Phase A: targeted 1-minute sweeps around all nonzero-time controls, focus tight sources.
    critical=[("AM1","方式4","AM1_1"),("BC2","方式3",None),("AR1","方式1",None),("AE3","方式2",None),("AC5","方式2",None),("AP9","方式4","AP9_1"),("AA6","方式1",None),("AD6","方式4","AD6_1"),("AO3","方式4","AO3_1")]
    for g,m,rr in critical:
        ix=index(g,m,rru=rr)
        if ix is None:continue
        t=incumbent[ix].minute
        for n in dict.fromkeys(list(range(max(0,t-35),min(780,t+55)))+list(range(max(0,t-150),min(780,t+150),10))):
            if time.perf_counter()>=deadline:break
            test(changed(incumbent,ix,n),"single:"+g+":"+str(n))
    # Phase B: targeted mode4 reclosure; strongest if it leaves coverage and 6 working sources.
    all_mode4=[(rr,row.group,row.source) for rr,row in engine.rrus.items() if row.carrier_shutdown]
    ordered=sorted(all_mode4,key=lambda x:(0 if x[2] in ("AM","BC","AR","AC","AE","AP") else 1,x[2],x[0]))
    for rr,g,s in ordered:
        if time.perf_counter()>=deadline:break
        for n in [540,600,650,680,700,715,720,722,730,735,740,745,750,755,760,765,770]:
            if time.perf_counter()>=deadline:break
            # Must be currently on at target time; avoid illegal repeated off.
            ev_at=sorted((v for v in incumbent if v.mode=="方式4" and v.rru==rr and v.minute<=n),key=lambda v:v.minute)
            if ev_at and ev_at[-1].action=="关闭":continue
            if not ev_at and engine.preferred[g] is not None:
                woke=any(v.group==g and v.mode!="方式4" and v.minute<=n for v in incumbent)
                if not woke:continue
            test(incumbent+[ControlEvent(n,"关闭","方式4",g,rr)],f"tail:off:{s}:{rr}:{n}")
    # Phase C: late replacement via other sleeping groups
    awake={v.group for v in incumbent if v.mode!="方式4"}
    available=[(g,m) for g,m in engine.preferred.items() if m is not None and g not in awake]
    rng.shuffle(available)
    for g,m in available:
        if time.perf_counter()>=deadline:break
        for n in [360,480,540,600,650,680,700,715,720,725,730,735,740,745,750,760]:
            if time.perf_counter()>=deadline:break
            test(incumbent+[ControlEvent(n,"开启",SLEEP_MODE[m],g)],f"tail:add:{g}:{n}")
    # Phase D: structured coordinated moves, including big jumps to escape small local basin.
    def mutable(v):
        return [i for i,x in enumerate(v) if x.minute>0]
    delta_sets=[[-120,-90,-60,-45,-30,-20,-15,-10,-5,-3,-2,-1,1,2,3,5,10,15,20,30,45,60,90,120],[-35,-20,-15,-10,-5,-3,-2,-1,1,2,3,5,10,15,20,35]]
    iterations=0
    while time.perf_counter()<deadline:
        iterations+=1
        ev=list(incumbent)
        ids=mutable(ev)
        if not ids:break
        count=rng.choices([1,2,3,4,5],[5,36,35,18,6])[0]
        for i in rng.sample(ids,min(count,len(ids))):
            d=rng.choice(delta_sets[0 if rng.random()<.22 else 1])
            ev=changed(ev,i,ev[i].minute+d)
        test(ev,"multi:"+str(count))
        # also scan occasional move against a frozen baseline to avoid path dependence
        if iterations%150==0:
            ev=list(initial)
            ids=mutable(ev)
            for i in rng.sample(ids,min(4,len(ids))):
                ev=changed(ev,i,ev[i].minute+rng.randint(-160,160))
            test(ev,"restart")
    final=engine.replay(Scenario(None),incumbent)
    audit=validate_trace(data,incumbent,final)
    assert audit["pass"] and eligible(final,incumbent)
    events_csv(OUT/"best_schedule.csv",incumbent)
    (OUT/"best_replay.json").write_text(json.dumps(final.to_dict(),ensure_ascii=False,indent=2),encoding="utf8")
    (OUT/"audit.json").write_text(json.dumps(audit,ensure_ascii=False,indent=2),encoding="utf8")
    good=[q for q in final.trace if q["valid"]]
    summary=dict(seed=SEED,original_minutes=start.duration_h*60,best_minutes=final.duration_h*60,delta_minutes=(final.duration_h-start.duration_h)*60,trials=trials,valid_candidates=valid,elapsed_seconds=time.perf_counter()-begin,independent_pass=True,actions=len(incumbent),minimum_coverage=min(q["coverage_grids"] for q in good),minimum_working_sources=min(q["working_sources"] for q in good),maximum_unallocated_gb=max(q["unallocated_gb"] for q in good),reason=final.reason,improvements=improvements,tail_probes=probe)
    (OUT/"summary.json").write_text(json.dumps(summary,ensure_ascii=False,indent=2),encoding="utf8")
    print("FINAL",json.dumps({k:v for k,v in summary.items() if k not in ("improvements","tail_probes")}),flush=True)
if __name__=="__main__":
    try:main()
    except BaseException:traceback.print_exc();raise
