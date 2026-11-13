"""Task1 766-minute candidate ablation and handover study, experiment-only.
Keep formal V2.1.1 physics and independent checker unchanged.
"""
from __future__ import annotations
import json,sys,time,random,dataclasses,math,traceback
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
from runtime_utils import read_events,events_csv
OUT=ROOT/"experiments/task1_766_ablation/results"
OUT.mkdir(parents=True,exist_ok=True)
BASE=ROOT/"experiments/task1_diversify_762/results/best_schedule.csv"
rng=random.Random(766186930)
def signature(ev):return tuple(sorted((v.minute,v.action,v.mode,v.group,v.rru) for v in ev))
def shift(v,i,t):
    r=list(v);r[i]=dataclasses.replace(r[i],minute=max(0,int(t)));return r
def main():
    start=time.perf_counter()
    d=load_problem(ROOT/"data/current")
    tr=load_raw_traffic(ROOT/"data/current")
    engine=ReplayEngine(d,tr)
    scenario=Scenario(None)
    def evaluate(v):
        try:
            r=engine.replay(scenario,v)
            return r if eligible(r,v) else None
        except (ValueError,AssertionError,OverflowError):
            return None
    origin=read_events(BASE)
    initial=evaluate(origin)
    assert initial is not None and abs(initial.duration_h*60-766.1869299462)<0.01
    assert validate_trace(d,origin,initial)["pass"]
    best=initial;best_ev=list(origin)
    seen={signature(origin)}
    attempts=0;valid=0
    ablations=[];improvements=[];nearby=[]
    cutoff=time.perf_counter()+540
    def test(v,label,save_probe=False):
        nonlocal best,best_ev,attempts,valid
        if time.perf_counter()>cutoff:return None
        s=signature(v)
        if s in seen:return None
        seen.add(s);attempts+=1
        r=evaluate(v)
        if r:valid+=1
        if save_probe and len(nearby)<700:nearby.append(dict(label=label,minutes=r.duration_h*60 if r else None))
        if r and r.duration_h>best.duration_h+1e-9:
            audit=validate_trace(d,v,r)
            assert audit["pass"]
            best,best_ev=r,list(v)
            row=dict(label=label,minutes=r.duration_h*60,actions=len(v),elapsed=time.perf_counter()-start)
            improvements.append(row)
            events_csv(OUT/"best_schedule.csv",best_ev)
            (OUT/"best_replay.json").write_text(json.dumps(r.to_dict(),ensure_ascii=False,indent=2),encoding="utf8")
            print("BEST",json.dumps(row,ensure_ascii=False),flush=True)
        return r
    # 1. Ablate each of 21 controls, preserve genuine event semantics in replay.
    for i,event in enumerate(origin):
        candidate=[e for j,e in enumerate(origin) if i!=j]
        r=test(candidate,"ablate:"+str(i),save_probe=True)
        ablations.append(dict(index=i,minute=event.minute,action=event.action,mode=event.mode,group=event.group,rru=event.rru,minutes=r.duration_h*60 if r else None,changed_from_baseline=(r.duration_h*60-initial.duration_h*60) if r else None))
    (OUT/"ablation.json").write_text(json.dumps(ablations,ensure_ascii=False,indent=2),encoding="utf8")
    # 2. Remove sets of weakly useful controls together: non-monotone interactions may matter.
    order=sorted([i for i,a in enumerate(ablations) if a["minutes"] is not None],
                  key=lambda i:ablations[i]["minutes"],reverse=True)
    for i in order[:13]:
        for j in order[:13]:
            if j<=i:continue
            test([e for idx,e in enumerate(origin) if idx not in (i,j)],f"double_ablate:{i}:{j}",True)
    # 3. Coordinate refinements around the best (not constrained to same # events).
    for sweep in range(4):
        if time.perf_counter()>cutoff:break
        for i in range(len(best_ev)):
            if time.perf_counter()>cutoff:break
            v=best_ev[i]
            if v.minute==0:continue
            for shift_by in [-90,-60,-40,-25,-15,-10,-5,-2,-1,1,2,5,10,15,25,40,60,90]:
                test(shift(best_ev,i,v.minute+shift_by),f"coordinate:{sweep}:{i}:{shift_by}")
    # 4. Switch-on/off candidates for legal carrier shutdown near late depleted sources.
    source_rank=["AD","AM","AC","BC","AR","AE","AA","AP"]
    rrulist=[(r,row.group,row.source) for r,row in engine.rrus.items() if row.carrier_shutdown]
    rrulist.sort(key=lambda q:(source_rank.index(q[2]) if q[2] in source_rank else 99,q[0]))
    for rr,g,s in rrulist:
        if time.perf_counter()>cutoff:break
        for tm in [480,540,600,650,690,700,715,720,725,735,745,750,755,760,765,770,775,780]:
            if time.perf_counter()>cutoff:break
            prior=sorted([x for x in best_ev if x.rru==rr and x.mode=="方式4" and x.minute<=tm],key=lambda x:x.minute)
            if prior and prior[-1].action=="关闭":continue
            # no group activation in history means group never wakes
            mode=engine.preferred[g]
            if mode is not None and not any(x.group==g and x.mode!="方式4" and x.action=="开启" and x.minute<=tm for x in best_ev):
                continue
            test(best_ev+[ControlEvent(tm,"关闭","方式4",g,rr)],f"carrier_cut:{s}:{rr}:{tm}",True)
    # 5. Add a once-wake group to maintain source count at late critical time.
    active={x.group for x in best_ev if x.mode!="方式4"}
    available=[(g,m) for g,m in engine.preferred.items() if m is not None and g not in active]
    rng.shuffle(available)
    for g,m in available:
        if time.perf_counter()>cutoff:break
        for t in [360,480,540,600,650,690,700,710,720,730,740,750,760,770]:
            if time.perf_counter()>cutoff:break
            test(best_ev+[ControlEvent(t,"开启",SLEEP_MODE[m],g)],f"extra_source:{g}:{t}")
    # 6. Local multi-edit moves; plateau acceptance is not required because past
    # diversification produced the fresh starting point.
    while time.perf_counter()<cutoff:
        v=list(best_ev)
        movable=[i for i,x in enumerate(v) if x.minute>0]
        if not movable:break
        for i in rng.sample(movable,min(len(movable),rng.choice([2,3,4]))):
            v=shift(v,i,v[i].minute+rng.choice([-100,-60,-30,-20,-10,-5,-2,2,5,10,20,30,60,100]))
        test(v,"multi_tail")
    final=engine.replay(scenario,best_ev);audit=validate_trace(d,best_ev,final)
    assert audit["pass"] and eligible(final,best_ev)
    events_csv(OUT/"best_schedule.csv",best_ev)
    (OUT/"best_replay.json").write_text(json.dumps(final.to_dict(),ensure_ascii=False,indent=2),encoding="utf8")
    (OUT/"audit.json").write_text(json.dumps(audit,ensure_ascii=False,indent=2),encoding="utf8")
    q=[x for x in final.trace if x["valid"]]
    summary=dict(start_minutes=initial.duration_h*60,best_minutes=final.duration_h*60,
        gain_minutes=(final.duration_h-initial.duration_h)*60,actions=len(best_ev),
        trials=attempts,valid_candidates=valid,elapsed_seconds=time.perf_counter()-start,
        minimum_covered=min(x["coverage_grids"] for x in q),
        minimum_working_sources=min(x["working_sources"] for x in q),
        maximum_unserved_gb=max(x["unallocated_gb"] for x in q),
        independent_pass=True,termination=final.reason,improvements=improvements,ablations=ablations)
    (OUT/"summary.json").write_text(json.dumps(summary,ensure_ascii=False,indent=2),encoding="utf8")
    (OUT/"probes.json").write_text(json.dumps(nearby,ensure_ascii=False,indent=2),encoding="utf8")
    print("FINAL",json.dumps({k:v for k,v in summary.items() if k not in ("ablations","improvements")},ensure_ascii=False),flush=True)
if __name__=="__main__":
    try:main()
    except BaseException:traceback.print_exc();raise
