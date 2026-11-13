"""Task1 experiment: action cleanup, energy-bottleneck-guided moves, and annealed multi-edit search.
All scoring uses unchanged V2 replay. Any record is independently validated.
"""
from __future__ import annotations
import sys,time,random,json,dataclasses,math,traceback
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT/"src"));sys.dont_write_bytecode=True
from data_loader import load_problem
from traffic import load_raw_traffic
from event_replay import ReplayEngine, ControlEvent,SLEEP_MODE
from rules import Scenario
from solver import eligible
from independent_validator import validate_trace
from runtime_utils import events_csv,read_events

OUT=ROOT/"experiments/task1_771_hybrid/results";OUT.mkdir(parents=True,exist_ok=True)
SRC=ROOT/"experiments/task1_766_ablation/results/best_schedule.csv"
SEED=771114098
rng=random.Random(SEED)
def key(v):return tuple(sorted((x.minute,x.action,x.mode,x.group,x.rru) for x in v))
def alter(v,i,t):
    z=list(v);z[i]=dataclasses.replace(z[i],minute=max(0,int(t)));return z
def main():
    t0=time.perf_counter()
    data=load_problem(ROOT/"data/current");traffic=load_raw_traffic(ROOT/"data/current")
    engine=ReplayEngine(data,traffic)
    def score(v):
        try:
            result=engine.replay(Scenario(None),v)
            return result if eligible(result,v) else None
        except (ValueError,AssertionError,OverflowError):return None
    original=read_events(SRC);old=score(original)
    assert old is not None and abs(old.duration_h*60-771.114098)<.02
    assert validate_trace(data,original,old)["pass"]
    best,best_ev=old,list(original)
    seen={key(best_ev)};counts=dict(tested=0,complete=0,rejected=0,accepted_down=0,restarts=0)
    improvements=[];ablations=[];archive=[(best.duration_h*60,list(best_ev))]
    deadline=time.perf_counter()+540
    def run(v,tag,accept_archive=False):
        nonlocal best,best_ev
        if time.perf_counter()>=deadline or len(v)>30:return None
        kval=key(v)
        if kval in seen:return None
        seen.add(kval);counts["tested"]+=1
        result=score(v)
        if result is None:
            counts["rejected"]+=1;return None
        counts["complete"]+=1
        minutes=result.duration_h*60
        if accept_archive and minutes>710:
            archive.append((minutes,list(v)))
            if len(archive)>500:
                archive.sort(key=lambda x:x[0],reverse=True)
                archive[:]=archive[:300]
        if minutes>best.duration_h*60+1e-8:
            assert validate_trace(data,v,result)["pass"]
            best,best_ev=result,list(v)
            entry=dict(tag=tag,minutes=minutes,actions=len(v),elapsed=time.perf_counter()-t0)
            improvements.append(entry)
            print("NEW_BEST",json.dumps(entry),flush=True)
            events_csv(OUT/"best_schedule.csv",v)
            (OUT/"best_replay.json").write_text(json.dumps(result.to_dict(),ensure_ascii=False,indent=2),encoding="utf8")
        return (minutes,v)
    # A: try removing each action in the new 771-minute schedule
    for i,e in enumerate(original):
        a=[x for j,x in enumerate(original) if j!=i]
        r=run(a,"single_ablation",True)
        ablations.append(dict(index=i,minute=e.minute,action=e.action,group=e.group,rru=e.rru,duration_min=r[0] if r else None))
    # Repeated elimination when it does not lose any duration
    simplified=list(original)
    while time.perf_counter()<deadline:
        removable=None
        for i,e in enumerate(simplified):
            v=[x for j,x in enumerate(simplified) if i!=j]
            r=run(v,"cleanup",True)
            if r and r[0]>=old.duration_h*60-1e-6:
                removable=(r[0],v);break
        if removable is None:break
        simplified=removable[1]
        print("CLEANED",len(simplified),removable[0],flush=True)
    if len(simplified)<len(original):
        archive.append((old.duration_h*60,list(simplified)))
    # B: targeted coordinated edits around key sources; explore 2-coordinate moves.
    critical=["AR1","AE3","AC5","AM1","AD6","BC2","AA6","AP9"]
    offsets=[-90,-60,-40,-25,-15,-10,-5,-3,-1,1,3,5,10,15,25,40,60,90]
    for group in critical:
        if time.perf_counter()>=deadline:break
        ids=[i for i,x in enumerate(best_ev) if x.group==group and x.minute>0]
        for i in ids:
            base=best_ev[i].minute
            for sh in offsets:
                run(alter(best_ev,i,base+sh),"coordinate:"+group,True)
    # Move several critical controls in opposite directions, preserving alternative basins.
    pair_targets=[("AR1","AE3"),("AR1","AC5"),("AR1","AD6"),("AE3","AM1"),("AC5","AD6"),("BC2","AM1"),("AA6","AC5")]
    for ga,gb in pair_targets:
        if time.perf_counter()>=deadline:break
        ia=next((i for i,x in enumerate(best_ev) if x.group==ga and x.minute>0),None)
        ib=next((i for i,x in enumerate(best_ev) if x.group==gb and x.minute>0),None)
        if ia is None or ib is None:continue
        ta=best_ev[ia].minute;tb=best_ev[ib].minute
        for da in [-40,-20,-10,-5,5,10,20,40]:
            for db in [-40,-20,-10,-5,5,10,20,40]:
                if time.perf_counter()>=deadline:break
                v=alter(best_ev,ia,ta+da);v=alter(v,ib,tb+db)
                run(v,"pair:"+ga+":"+gb,True)
    # C: stochastic basin hopping; incumbents may be worse than the best, but never
    # replace best unless independently certified.
    current=(best.duration_h*60,list(best_ev))
    iteration=0
    while time.perf_counter()<deadline:
        iteration+=1
        if iteration%125==1:
            counts["restarts"]+=1
            if archive:
                selected=sorted(archive,key=lambda x:x[0],reverse=True)[:min(110,len(archive))]
                current=(lambda a:(a[0],list(a[1])))(rng.choice(selected))
        value,events=current
        candidate=list(events)
        mode=rng.random()
        if mode<.12:
            # Eliminate actions, potentially allowing later rebuild.
            ids=[i for i,x in enumerate(candidate) if x.minute>0]
            if ids:candidate.pop(rng.choice(ids))
            tag="drop"
        elif mode<.20:
            # One new group wake, especially late.
            present={x.group for x in candidate if x.mode!="方式4"}
            options=[(g,m) for g,m in engine.preferred.items() if m is not None and g not in present]
            if options:
                g,m=rng.choice(options)
                candidate.append(ControlEvent(rng.choice([0,240,360,480,540,600,670,700,720,740,760]),"开启",SLEEP_MODE[m],g))
            tag="add_group"
        elif mode<.25:
            opts=[(r,row.group) for r,row in engine.rrus.items() if row.carrier_shutdown]
            if opts:
                rr,g=rng.choice(opts)
                candidate.append(ControlEvent(rng.choice([300,480,600,700,740,760]),"关闭","方式4",g,rr))
            tag="close"
        else:
            ids=[i for i,x in enumerate(candidate) if x.minute>0]
            if ids:
                num=rng.choices([1,2,3,4,5],[10,30,33,22,5])[0]
                for i in rng.sample(ids,min(num,len(ids))):
                    delta=rng.choice([-120,-90,-60,-40,-30,-20,-10,-5,-2,-1,1,2,5,10,20,30,40,60,90,120])
                    candidate=alter(candidate,i,candidate[i].minute+delta)
            tag="multi_shift"
        response=run(candidate,tag,True)
        if response:
            newscore,v=response
            temp=3+13*(1-(iteration%125)/125)
            difference=newscore-value
            if difference>=0 or (difference>-70 and rng.random()<math.exp(difference/temp)):
                if difference<0:counts["accepted_down"]+=1
                current=(newscore,list(v))
    final=engine.replay(Scenario(None),best_ev);audit=validate_trace(data,best_ev,final)
    assert audit["pass"] and eligible(final,best_ev)
    events_csv(OUT/"best_schedule.csv",best_ev)
    (OUT/"best_replay.json").write_text(json.dumps(final.to_dict(),ensure_ascii=False,indent=2),encoding="utf8")
    (OUT/"audit.json").write_text(json.dumps(audit,ensure_ascii=False,indent=2),encoding="utf8")
    good=[q for q in final.trace if q["valid"]]
    summary=dict(start_minutes=old.duration_h*60,best_minutes=final.duration_h*60,gain_minutes=(final.duration_h-old.duration_h)*60,
        actions=len(best_ev),elapsed_seconds=time.perf_counter()-t0,independent_pass=True,
        min_coverage=min(q["coverage_grids"] for q in good),min_working_sources=min(q["working_sources"] for q in good),
        max_unserved_gb=max(q["unallocated_gb"] for q in good),reason=final.reason,counts=counts,
        cleaned_actions=len(simplified),ablations=ablations,improvements=improvements)
    (OUT/"summary.json").write_text(json.dumps(summary,ensure_ascii=False,indent=2),encoding="utf8")
    print("FINAL",json.dumps({k:v for k,v in summary.items() if k not in ("ablations","improvements")},ensure_ascii=False),flush=True)
if __name__=="__main__":
    try:main()
    except BaseException:traceback.print_exc();raise
