"""Simulator-feedback Task1 search on independently audited 790-minute MILP basins.

Not a claim of an exact MILP encoding of load migration. It repairs actual first
V2 replay failures using their depletion times and power-source bottlenecks,
while exploring different initial/group wake structures. Every record is checked
with unmodified independent_validator before acceptance.
"""
from __future__ import annotations
from pathlib import Path
import sys,math,json,time,random,dataclasses,traceback
from collections import Counter
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT/"src"));sys.dont_write_bytecode=True
from data_loader import load_problem
from traffic import load_raw_traffic
from event_replay import ReplayEngine,ControlEvent,SLEEP_MODE
from rules import Scenario
from solver import eligible
from independent_validator import validate_trace
from runtime_utils import read_events,events_csv
OUT=ROOT/"experiments/task1_feedback_794/results";OUT.mkdir(parents=True,exist_ok=True)
SEED=202611138009
rng=random.Random(SEED)
SOURCES=[
 "experiments/task1_feedback_search/results/best_schedule.csv",
 "experiments/task1_milp_statefix/results/candidate_790_upper_8.csv",
 "experiments/task1_horizon_785/results/best_schedule.csv",
 "experiments/task1_horizon_milp/results/best_schedule.csv",
]
def sig(v):return tuple(sorted((e.minute,e.action,e.mode,e.group,e.rru) for e in v))
def mv(v,i,t):
    out=list(v);out[i]=dataclasses.replace(out[i],minute=max(0,int(t)));return out
def write(name,obj):(OUT/name).write_text(json.dumps(obj,ensure_ascii=False,indent=2),encoding="utf8")
def main():
    clock=time.perf_counter()
    d=load_problem(ROOT/"data/current");t=load_raw_traffic(ROOT/"data/current")
    eng=ReplayEngine(d,t);scenario=Scenario(None)
    def replay(ev):
        try:
            r=eng.replay(scenario,ev)
            return r if eligible(r,ev) else None
        except (ValueError,AssertionError,OverflowError):
            return None
    pool=[]
    for p in SOURCES:
        ev=read_events(ROOT/p);r=replay(ev)
        assert r is not None and validate_trace(d,ev,r)["pass"],p
        pool.append((r.duration_h*60,list(ev),p))
    pool.sort(reverse=True,key=lambda x:x[0])
    best_r=eng.replay(scenario,pool[0][1]);best_ev=list(pool[0][1])
    assert abs(best_r.duration_h*60-794.03929201062)<.005
    archive={sig(ev):(score,list(ev)) for score,ev,_ in pool}
    seen=set(archive)
    improvements=[];stats=Counter()
    failures=[]
    deadline=time.perf_counter()+390
    priority=["AR","AC","AE","AD","AM","BC","AP","AA"]
    def evaluate(v,op):
        nonlocal best_r,best_ev
        if time.perf_counter()>deadline or len(v)>34:return None
        k=sig(v)
        if k in seen:return None
        seen.add(k);stats["evaluated"]+=1
        result=replay(v)
        if result is None:
            stats["ineligible"]+=1;return None
        score=result.duration_h*60;stats["eligible"]+=1
        if score>720:
            archive[k]=(score,list(v))
            if len(archive)>430:
                ranking=sorted(archive.items(),key=lambda x:x[1][0],reverse=True)
                archive.clear();fp=set()
                for kk,(sc,ee) in ranking:
                    shape=tuple(sorted((e.group,e.action,e.mode,e.minute//20) for e in ee if e.minute>0))
                    if shape in fp and len(archive)>90:continue
                    archive[kk]=(sc,ee);fp.add(shape)
                    if len(archive)>=270:break
        if score>best_r.duration_h*60+1e-8:
            audit=validate_trace(d,v,result)
            assert audit["pass"]
            best_r,best_ev=result,list(v)
            item=dict(time_min=score,actions=len(v),operator=op,elapsed_seconds=time.perf_counter()-clock)
            improvements.append(item)
            print("NEW_BEST",json.dumps(item),flush=True)
            events_csv(OUT/"best_schedule.csv",v);write("best_replay.json",result.to_dict())
        if len(failures)<200 and stats["evaluated"]%13==0:
            failures.append(dict(candidate_score=score,last_reason=result.reason,
                                 depleted_source=result.depletion_events[-1]["source"] if result.depletion_events else None,
                                 operator=op))
        return score
    def feedback_move(v,r):
        # Correctly identify the last (natural depletion) source. Proposals only;
        # never pretend to alter or postpone the actual depletion in the oracle.
        last=r.depletion_events[-1] if r.depletion_events else None
        if not last:return list(v),"feedback_no_depletion"
        source=last["source"]
        critical=min(r.duration_h*60,800)
        out=list(v)
        on=[i for i,e in enumerate(out) if e.action=="开启" and
            eng.group_source[e.group]==source and e.minute>0 and e.minute<critical]
        if on:
            i=rng.choice(on)
            # Delay a source's optional work to spare battery.
            return mv(out,i,out[i].minute+rng.choice([1,2,5,10,15,25,40,60,90])),"feedback_save:"+source
        # May shift upstream load away from dying source: wake a second source
        # with an eligible still sleeping group (all decisions remain checked).
        used={e.group for e in out if e.mode!="方式4"}
        others=[(g,m) for g,m in eng.preferred.items() if m is not None and
                g not in used and eng.group_source[g] not in (source,)]
        if others:
            g,m=rng.choice(others)
            return out+[ControlEvent(rng.choice([240,360,480,540,600,650,690,720,740,760]),"开启",SLEEP_MODE[m],g)],"feedback_takeover:"+source
        return out,"feedback_no_move"
    # Phase A: targeted single and double minute changes from structural MILP basins.
    for seedscore,seed,path in pool[:2]:
        if time.perf_counter()>=deadline:break
        for group in ("AR7","AC5","AE1","AM1","AC4","AD6","AP9","BC2","AA6","AP8","BE3","AO1","BA10","BM6"):
            ids=[i for i,x in enumerate(seed) if x.group==group and x.minute>0]
            for i in ids:
                for dt in [-100,-60,-40,-20,-10,-5,-2,-1,1,2,5,10,20,40,60,100]:
                    if time.perf_counter()>deadline:break
                    evaluate(mv(seed,i,seed[i].minute+dt),"target:"+group)
    # Phase B: replay-guided stochastic jumps / cross-source pair moves / structural diversity.
    iteration=0;inc=(pool[0][0],list(pool[0][1]))
    while time.perf_counter()<deadline:
        iteration+=1
        if iteration%95==1:
            stats["restarts"]+=1
            top=sorted(archive.values(),reverse=True,key=lambda x:x[0])
            origin=rng.choice(top[:min(len(top),rng.choice([12,50,180]))])
            inc=origin[0],list(origin[1])
        current,events=inc
        v=list(events)
        u=rng.random()
        mutable=[i for i,x in enumerate(v) if x.minute>0]
        if u<.32:
            r=replay(v)
            if r is None:continue
            v,op=feedback_move(v,r)
        elif u<.7:
            if mutable:
                for i in rng.sample(mutable,min(len(mutable),rng.choice([2,2,3,4,5]))):
                    dt=rng.choice([-120,-80,-50,-30,-20,-10,-5,-2,2,5,10,20,30,50,80,120])
                    v=mv(v,i,v[i].minute+dt)
            op="multi_structural"
        elif u<.79:
            ids=[i for i,e in enumerate(v) if e.minute>0 and e.action=="开启"]
            if ids:v.pop(rng.choice(ids))
            op="drop_wake"
        elif u<.88:
            used={e.group for e in v if e.mode!="方式4"}
            opts=[(g,m) for g,m in eng.preferred.items() if m is not None and g not in used]
            if opts:
                g,m=rng.choice(opts)
                v.append(ControlEvent(rng.choice([0,240,360,420,480,540,600,690,740]),"开启",SLEEP_MODE[m],g))
            op="add_wake"
        elif u<.96:
            ids=[i for i,e in enumerate(v) if e.rru and e.minute>0]
            if ids:
                i=rng.choice(ids);v=mv(v,i,v[i].minute+rng.choice([-70,-40,-20,-10,10,20,40,70]))
            op="mode4_retime"
        else:
            ids=[i for i,e in enumerate(v) if e.minute>0 and e.action=="开启"]
            if len(ids)>1:
                i,j=rng.sample(ids,2);delta=rng.choice([10,20,30,60,90])
                v=mv(v,i,v[i].minute+delta);v=mv(v,j,v[j].minute-delta)
            op="cross_source"
        score=evaluate(v,op)
        if score is None:continue
        gain=score-current
        temp=4+14*(1-(iteration%95)/95)
        if gain>=0 or (gain>-85 and rng.random()<math.exp(gain/temp)):
            if gain<0:stats["downhill"]+=1
            inc=score,list(v)
    final=eng.replay(scenario,best_ev)
    audit=validate_trace(d,best_ev,final)
    assert eligible(final,best_ev) and audit["pass"]
    events_csv(OUT/"best_schedule.csv",best_ev);write("best_replay.json",final.to_dict());write("audit.json",audit)
    valid=[x for x in final.trace if x["valid"]]
    summary=dict(start_minutes=pool[0][0],best_minutes=final.duration_h*60,
                 gain_minutes=final.duration_h*60-pool[0][0],actions=len(best_ev),
                 elapsed_seconds=time.perf_counter()-clock,counts=dict(stats),
                 iteration=iteration,improvements=improvements,starting_basins=pool.__len__(),
                 independently_verified=True,min_coverage=min(x["coverage_grids"] for x in valid),
                 min_working_sources=min(x["working_sources"] for x in valid),
                 final_reason=final.reason)
    write("summary.json",summary);write("failure_samples.json",failures)
    print("FINAL",json.dumps({k:v for k,v in summary.items() if k not in ("improvements",)}),flush=True)
if __name__=="__main__":
    try:main()
    except BaseException:traceback.print_exc();raise
