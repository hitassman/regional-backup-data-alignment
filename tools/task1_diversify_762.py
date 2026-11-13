"""Task1 diversification search, V2.1.1 rules unchanged.

Different from greedy coordinate descent: multiple verified starts, annealed acceptance of
worse-but-feasible solutions, and paired/macro wake edits. Device-specific candidate proposals
are experiment-only; every claimed best is validated independently.
"""
from __future__ import annotations
import json,math,random,sys,time,traceback,dataclasses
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

OUT=ROOT/"experiments/task1_diversify_762/results"
OUT.mkdir(parents=True,exist_ok=True)
SOURCES=[
 "experiments/task1_725_refine/results/best_schedule.csv",
 "experiments/task1_738_refine/results/best_schedule.csv",
 "experiments/task1_745_special/results/best_schedule.csv",
]
LAST="experiments/task1_762_special/results/best_schedule.csv"
SEED=2026111302
rng=random.Random(SEED)

def key(ev):
    return tuple(sorted((e.minute,e.action,e.mode,e.group,e.rru) for e in ev))
def mutate_time(events,idx,t):
    v=list(events);v[idx]=dataclasses.replace(v[idx],minute=max(0,int(t)));return v

def main():
    initial_time=time.perf_counter()
    data=load_problem(ROOT/"data/current")
    traffic=load_raw_traffic(ROOT/"data/current")
    engine=ReplayEngine(data,traffic)
    scenario=Scenario(None)
    def replay(v):
        try:
            r=engine.replay(scenario,v)
            if eligible(r,v):return r
        except (ValueError,AssertionError,OverflowError):
            return None
        return None
    pool=[]
    for path in SOURCES+[LAST]:
        v=read_events(ROOT/path)
        r=replay(v)
        assert r is not None and validate_trace(data,v,r)["pass"],path
        pool.append((r.duration_h*60,list(v),path))
    pool.sort(key=lambda x:x[0],reverse=True)
    assert abs(pool[0][0]-762.691256)<.01
    best,best_ev=pool[0][0],list(pool[0][1])
    archive={key(v):(score,list(v)) for score,v,_ in pool}
    seen=set(archive)
    stats=dict(trials=0,valid=0,illegal=0,accepted_down=0,improvements=0,restarts=0)
    improvements=[]
    deadline=time.perf_counter()+630
    def record(v,r,source):
        nonlocal best,best_ev
        score=r.duration_h*60
        if score<=best+1e-8:return
        audit=validate_trace(data,v,r)
        if not audit["pass"]:raise AssertionError("Independent validator rejected candidate")
        best,best_ev=score,list(v)
        row=dict(minutes=score,seconds=time.perf_counter()-initial_time,actions=len(v),operator=source)
        improvements.append(row);stats["improvements"]+=1
        events_csv(OUT/"best_schedule.csv",v)
        (OUT/"best_replay.json").write_text(json.dumps(r.to_dict(),ensure_ascii=False,indent=2),encoding="utf8")
        print("NEW_BEST",json.dumps(row,ensure_ascii=False),flush=True)
    def observe(v,op):
        if len(v)>26:return None
        z=key(v)
        if z in seen:return None
        seen.add(z);stats["trials"]+=1
        r=replay(v)
        if r is None:
            stats["illegal"]+=1
            return None
        stats["valid"]+=1
        score=r.duration_h*60
        if score>=680:
            archive[z]=(score,list(v))
            if len(archive)>360:
                # Prune by score and diversity of wake time bins; always retain best.
                ordered=sorted(archive.items(),key=lambda kv:kv[1][0],reverse=True)
                archive.clear()
                fingerprint=set()
                for kk,(ss,vv) in ordered:
                    bucket=tuple(sorted((e.group,e.mode,(e.minute//20)) for e in vv if e.minute>0))
                    if bucket in fingerprint and len(archive)>100:continue
                    archive[kk]=(ss,vv);fingerprint.add(bucket)
                    if len(archive)>=230:break
        if score>best+1e-8:record(v,r,op)
        return (score,v)
    def active_candidates(ev):
        return [i for i,e in enumerate(ev) if e.minute>0]
    def propose(ev):
        action=rng.random()
        vv=list(ev)
        op=""
        if action<.47:
            ids=active_candidates(vv)
            if not ids:return vv,"noop"
            j=rng.choice(ids)
            magnitude=rng.choice([1,2,3,5,10,15,20,30,40,50,60,90,120,160,200])
            shift=magnitude*rng.choice([-1,1])
            vv=mutate_time(vv,j,vv[j].minute+shift)
            op="shift_one"
        elif action<.77:
            ids=active_candidates(vv)
            if len(ids)<2:return vv,"noop"
            for j in rng.sample(ids,min(len(ids),rng.choice([2,2,3,4]))):
                shift=rng.choice([-150,-120,-90,-60,-45,-30,-20,-10,-5,5,10,20,30,45,60,90,120,150])
                vv=mutate_time(vv,j,vv[j].minute+shift)
            op="shift_many"
        elif action<.89:
            present={e.group for e in vv if e.mode!="方式4"}
            eligible_groups=[(g,m) for g,m in engine.preferred.items() if m is not None and g not in present]
            if not eligible_groups:return vv,"noop"
            g,m=rng.choice(eligible_groups)
            minute=rng.choice([0,60,180,240,300,360,420,480,540,600,650,680,700,720,740,760])
            vv.append(ControlEvent(minute,"开启",SLEEP_MODE[m],g))
            op="add_wake"
        elif action<.94:
            ids=[i for i,e in enumerate(vv) if e.mode!="方式4"]
            if not ids:return vv,"noop"
            del vv[rng.choice(ids)]
            op="drop_wake"
        else:
            # Special-case a late Mode4 closure, but only as an experiment proposal.
            rr,group=rng.choice([(rr,row.group) for rr,row in engine.rrus.items() if row.carrier_shutdown])
            tm=rng.choice([0,240,360,420,480,540,600,660,700,720,740,755])
            vv.append(ControlEvent(tm,"关闭","方式4",group,rr))
            op="close_rru"
        return vv,op
    current=pool[0][0];cev=list(pool[0][1])
    iteration=0;last_improve=0
    while time.perf_counter()<deadline:
        iteration+=1
        elapsed=time.perf_counter()-initial_time
        # Periodic basin hops, using previous strong/structurally different solutions.
        if iteration%170==1:
            stats["restarts"]+=1
            ranked=sorted(archive.values(),key=lambda v:v[0],reverse=True)
            if rng.random()<.55:
                current,cev=rng.choice(ranked[:min(40,len(ranked))])
            else:
                current,cev=rng.choice(ranked[:min(180,len(ranked))])
            cev=list(cev)
        candidate,operator=propose(cev)
        result=observe(candidate,operator)
        if result is None:continue
        score,v=result
        # Cooling schedule restarts every 170 moves; allow temporary worsening.
        temperature=1.5+12*(1-(iteration%170)/170)
        gain=score-current
        accept=gain>=0 or (gain>-90 and rng.random()<math.exp(gain/temperature))
        if accept:
            if gain<0:stats["accepted_down"]+=1
            current,cev=score,list(v)
        if iteration%600==0:
            print("PROGRESS",json.dumps(dict(iterations=iteration,best=best,current=current,archive=len(archive),elapsed=elapsed)),flush=True)
    final=engine.replay(scenario,best_ev);audit=validate_trace(data,best_ev,final)
    assert audit["pass"] and eligible(final,best_ev)
    events_csv(OUT/"best_schedule.csv",best_ev)
    (OUT/"best_replay.json").write_text(json.dumps(final.to_dict(),ensure_ascii=False,indent=2),encoding="utf8")
    (OUT/"audit.json").write_text(json.dumps(audit,ensure_ascii=False,indent=2),encoding="utf8")
    valid_trace=[x for x in final.trace if x["valid"]]
    summary=dict(original_minutes=pool[0][0],best_minutes=final.duration_h*60,gain_minutes=final.duration_h*60-pool[0][0],
                 actions=len(best_ev),independent_pass=True,elapsed_seconds=time.perf_counter()-initial_time,
                 min_covered=min(x["coverage_grids"] for x in valid_trace),min_working_sources=min(x["working_sources"] for x in valid_trace),
                 termination=final.reason,stats=stats,improvements=improvements,
                 method="annealed multi-start diversified device-wake local search with independent replay and validator")
    (OUT/"summary.json").write_text(json.dumps(summary,ensure_ascii=False,indent=2),encoding="utf8")
    print("FINAL",json.dumps({k:v for k,v in summary.items() if k!="improvements"},ensure_ascii=False),flush=True)
if __name__=="__main__":
    try:main()
    except BaseException:traceback.print_exc();raise
