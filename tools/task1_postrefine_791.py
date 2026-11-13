"""Experimental Task1 budget-partitioned search from verified 775.582319-minute schedule.

Only candidate generation uses hand-tailored moves. Unmodified V2 event replay and
independent validator judge all improvements. Time scan capped at 70 seconds;
remaining time committed to non-greedy multi-action basin-hopping.
"""
from __future__ import annotations
from pathlib import Path
from collections import Counter
import dataclasses,random,math,time,sys,json,traceback
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT/"src"))
sys.dont_write_bytecode=True
from data_loader import load_problem
from traffic import load_raw_traffic
from event_replay import ReplayEngine,ControlEvent,SLEEP_MODE
from rules import Scenario
from solver import eligible
from independent_validator import validate_trace
from runtime_utils import read_events,events_csv
OUT=ROOT/"experiments/task1_791_postrefine/results";OUT.mkdir(parents=True,exist_ok=True)
SRC=ROOT/"experiments/task1_horizon_785/results/best_schedule.csv"
SEED=20261113791334; rng=random.Random(SEED)

def signature(v):return tuple(sorted((x.minute,x.action,x.mode,x.group,x.rru) for x in v))
def move(v,idx,new_min):
    a=list(v);a[idx]=dataclasses.replace(a[idx],minute=max(0,int(new_min)));return a

def main():
    clock=time.perf_counter()
    data=load_problem(ROOT/"data/current");tr=load_raw_traffic(ROOT/"data/current")
    engine=ReplayEngine(data,tr);scenario=Scenario(None)
    def replay(v):
        try:
            r=engine.replay(scenario,v)
            return r if eligible(r,v) else None
        except (AssertionError,ValueError,OverflowError):
            return None
    original=read_events(SRC);base=replay(original)
    assert base is not None and abs(base.duration_h*60-791.3345444802)<.005
    assert validate_trace(data,original,base)["pass"]
    best=base;best_ev=list(original)
    seen={signature(original)};archive={signature(original):(base.duration_h*60,list(original))}
    counts=Counter();improvements=[];first_stage=[]
    hard_stop=time.perf_counter()+360
    scan_stop=min(hard_stop,time.perf_counter()+85)
    def evaluate(v,tag):
        nonlocal best,best_ev
        if time.perf_counter()>=hard_stop or len(v)>29:return None
        k=signature(v)
        if k in seen:
            counts["duplicate"]+=1
            return None
        seen.add(k);counts["tested"]+=1
        r=replay(v)
        if r is None:
            counts["ineligible"]+=1;return None
        counts["feasible"]+=1;val=r.duration_h*60
        if val>710:
            archive[k]=(val,list(v))
            if len(archive)>440:
                selected=sorted(archive.items(),key=lambda kv:kv[1][0],reverse=True)
                archive.clear();types=set()
                for ky,(vval,ev) in selected:
                    shape=tuple(sorted((e.group,e.action,e.mode,e.minute//20) for e in ev if e.minute>0))
                    if shape in types and len(archive)>110:continue
                    types.add(shape);archive[ky]=(vval,ev)
                    if len(archive)>=280:break
        if val>best.duration_h*60+1e-8:
            a=validate_trace(data,v,r);assert a["pass"]
            best,best_ev=r,list(v)
            node=dict(minute=val,elapsed_seconds=time.perf_counter()-clock,actions=len(v),origin=tag)
            improvements.append(node)
            print("IMPROVED",json.dumps(node),flush=True)
            events_csv(OUT/"best_schedule.csv",v)
            (OUT/"best_replay.json").write_text(json.dumps(r.to_dict(),ensure_ascii=False,indent=2),encoding="utf8")
        return val
    # Short diagnostic time scan (hard 70s cap).
    for g in ["AC5","AC4","AR7","AE1","AM1","AD6","BC2","AP9","AA6","AP8","BM6","AO1","BA10"]:
        if time.perf_counter()>=scan_stop:break
        indices=[i for i,x in enumerate(best_ev) if x.group==g and x.minute>0]
        for i in indices:
            if time.perf_counter()>=scan_stop:break
            origtime=best_ev[i].minute
            for delta in [-35,-20,-10,-5,-3,-2,-1,1,2,3,5,10,20,35,50]:
                if time.perf_counter()>=scan_stop:break
                val=evaluate(move(best_ev,i,origtime+delta),"limited_scan:"+g)
                if val is not None and len(first_stage)<180:first_stage.append((g,origtime+delta,val))
    counts["scan_complete_elapsed_seconds"]=round(time.perf_counter()-clock,3)
    print("SCAN_END",dict(counts),flush=True)
    # Guaranteed non-greedy remainder. Some candidates are deliberately worse
    # but legal. This is not a production-algorithm modification.
    incumbent=(best.duration_h*60,list(best_ev))
    iterations=0
    def sample_archive():
        ordered=sorted(archive.values(),key=lambda x:x[0],reverse=True)
        if rng.random()<.38:
            selection=ordered[:min(12,len(ordered))]
        elif rng.random()<.6:
            selection=ordered[:min(70,len(ordered))]
        else:
            selection=ordered[:min(240,len(ordered))]
        chosen=rng.choice(selection)
        return (chosen[0],list(chosen[1]))
    all_modes=[(rr,row.group) for rr,row in engine.rrus.items() if row.carrier_shutdown]
    while time.perf_counter()<hard_stop:
        iterations+=1
        if iterations%115==1:
            incumbent=sample_archive();counts["restarts"]+=1
        current,events=incumbent
        proposal=list(events)
        u=rng.random()
        mutable=[i for i,x in enumerate(proposal) if x.minute>0]
        if u<.56:
            if mutable:
                count=rng.choices([1,2,3,4,5,6],[7,25,29,21,12,6])[0]
                chosen=rng.sample(mutable,min(count,len(mutable)))
                same=rng.random()<.27
                common=rng.choice([-130,-90,-60,-45,-30,-20,-10,10,20,30,45,60,90,130])
                for i in chosen:
                    drift=common if same else rng.choice([-150,-120,-90,-60,-40,-25,-15,-10,-5,-2,-1,1,2,5,10,15,25,40,60,90,120,150])
                    proposal=move(proposal,i,proposal[i].minute+drift)
            op="multi_time"
        elif u<.69:
            # Shift two late group wakes anticorrelated, regardless of whether
            # intermediate one-action moves improve objective.
            critical=["AC5","AC4","AR7","AE1","AM1","AD6","BC2","AA6","AP9","AP8"]
            groups=rng.sample(critical,2)
            ids=[next((i for i,x in enumerate(proposal) if x.group==g and x.action=="开启" and x.minute>0),None) for g in groups]
            if None not in ids:
                t=rng.choice([5,10,20,30,45,60,90,120])
                proposal=move(proposal,ids[0],proposal[ids[0]].minute+t)
                proposal=move(proposal,ids[1],proposal[ids[1]].minute-t)
            op="cross_source"
        elif u<.78:
            deletable=[i for i,x in enumerate(proposal) if x.minute>0]
            if deletable:proposal.pop(rng.choice(deletable))
            op="remove"
        elif u<.88:
            used={x.group for x in proposal if x.mode!="方式4"}
            candidates=[(g,m) for g,m in engine.preferred.items() if m is not None and g not in used]
            if candidates:
                g,m=rng.choice(candidates)
                proposal.append(ControlEvent(rng.choice([0,200,300,420,540,600,680,700,720,740,760,770]),"开启",SLEEP_MODE[m],g))
            op="add_group"
        elif u<.94:
            rr,g=rng.choice(all_modes)
            proposal.append(ControlEvent(rng.choice([0,360,480,600,700,730,750,760,770]),"关闭","方式4",g,rr))
            op="add_carrier_off"
        else:
            # Explicit late-source replacement at near-depletion times.
            targeted=[(g,m) for g,m in engine.preferred.items() if engine.group_source[g] in ("AA","AD","AC","AE","AM","AR","BC") and m is not None]
            if targeted:
                g,m=rng.choice(targeted)
                previously=[i for i,x in enumerate(proposal) if x.group==g and x.mode!="方式4"]
                if previously:
                    idx=previously[0]
                    proposal=move(proposal,idx,rng.choice([580,620,660,700,720,735,745,755,765]))
                else:
                    proposal.append(ControlEvent(rng.choice([620,660,700,720,735,745,755,765]),"开启",SLEEP_MODE[m],g))
            op="critical_replacement"
        value=evaluate(proposal,op)
        if value is None:continue
        temperature=3+15*(1-(iterations%115)/115)
        gain=value-current
        if gain>=0 or (gain>-85 and rng.random()<math.exp(gain/temperature)):
            if gain<0:counts["accepted_down"]+=1
            incumbent=(value,list(proposal))
        if iterations%400==0:
            print("PROGRESS",dict(best=best.duration_h*60,iterations=iterations,archive=len(archive),seconds=round(time.perf_counter()-clock,2)),flush=True)
    final=engine.replay(scenario,best_ev)
    audit=validate_trace(data,best_ev,final)
    assert audit["pass"] and eligible(final,best_ev)
    events_csv(OUT/"best_schedule.csv",best_ev)
    (OUT/"best_replay.json").write_text(json.dumps(final.to_dict(),ensure_ascii=False,indent=2),encoding="utf8")
    (OUT/"audit.json").write_text(json.dumps(audit,ensure_ascii=False,indent=2),encoding="utf8")
    valid=[x for x in final.trace if x["valid"]]
    report=dict(original_minutes=base.duration_h*60,best_minutes=final.duration_h*60,
        gain_minutes=(final.duration_h-base.duration_h)*60,actions=len(best_ev),run_seconds=time.perf_counter()-clock,
        scan_ceiling_seconds=85,scan_elapsed_seconds=counts["scan_complete_elapsed_seconds"],
        independent_pass=True,counts=dict(counts),iterations=iterations,improvements=improvements,
        min_coverage=min(x["coverage_grids"] for x in valid),
        min_working_sources=min(x["working_sources"] for x in valid),
        max_unserved_gb=max(x["unallocated_gb"] for x in valid),termination=final.reason)
    (OUT/"summary.json").write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding="utf8")
    print("FINAL",json.dumps({k:v for k,v in report.items() if k!="improvements"},ensure_ascii=False),flush=True)

if __name__=="__main__":
    try:main()
    except BaseException:traceback.print_exc();raise
