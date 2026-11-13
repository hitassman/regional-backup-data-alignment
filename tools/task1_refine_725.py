"""One-off refinement around the user-supplied independently verified 725.775-minute schedule.
Never alters V2 physics, data or production solver. Deterministic, bounded experiment.
"""
from pathlib import Path
import sys, time, json, random, dataclasses, traceback
sys.dont_write_bytecode=True
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/"src"))
from traffic import load_raw_traffic
from data_loader import load_problem
from rules import Scenario
from event_replay import ReplayEngine,ControlEvent,SLEEP_MODE
from runtime_utils import read_events,events_csv
from independent_validator import validate_trace
from solver import eligible

OUT=ROOT/"experiments/task1_725_refine/results"
OUT.mkdir(parents=True,exist_ok=True)
def safe_eval(engine,ev):
    try:
        r=engine.replay(Scenario(None),ev)
        return r if eligible(r,ev) else None
    except (ValueError,AssertionError,OverflowError):
        return None

def k(ev):return tuple(sorted((e.minute,e.action,e.mode,e.group,e.rru) for e in ev))
def change(ev,i,t):
    v=list(ev);v[i]=dataclasses.replace(v[i],minute=max(0,int(t)));return v
def main():
    clock=time.perf_counter();data=load_problem(ROOT/"data/current")
    traffic=load_raw_traffic(ROOT/"data/current")
    e=ReplayEngine(data,traffic)
    start=read_events(ROOT/"experiments/task1_725_refine/schedule_725.csv")
    base=safe_eval(e,start)
    if base is None:raise RuntimeError("User 725-minute original schedule is not valid in current GitHub V2 model; do not search mismatched rules.")
    assert validate_trace(data,start,base)["pass"]
    expected=725.775355
    if abs(base.duration_h*60-expected)>.01:
        raise AssertionError("Original schedule minutes mismatch: "+str(base.duration_h*60))
    print("BASELINE_VERIFIED",base.duration_h*60,flush=True)
    seen={k(start)}
    current=list(start);best=base;attempts=0;improvements=[];probes=[]
    deadline=time.perf_counter()+330
    def check(ev,tag):
        nonlocal attempts,best,current
        if time.perf_counter()>=deadline:return False
        z=k(ev)
        if z in seen:return False
        seen.add(z);attempts+=1
        r=safe_eval(e,ev)
        if r is not None and r.duration_h>best.duration_h+1e-9:
            a=validate_trace(data,ev,r)
            if not a["pass"]:raise AssertionError("Failed independent validator")
            best=r;current=list(ev)
            row=dict(tag=tag,minutes=r.duration_h*60,events=len(ev),elapsed=time.perf_counter()-clock)
            improvements.append(row)
            print("IMPROVED",row,flush=True)
            events_csv(OUT/"best_schedule.csv",current)
            (OUT/"best_replay.json").write_text(json.dumps(r.to_dict(),ensure_ascii=False,indent=2),encoding="utf8")
            return True
        if len(probes)<100 and tag.startswith("AP"):
            probes.append(dict(tag=tag,minutes=r.duration_h*60 if r else None,reason=r.reason if r else "ineligible_or_illegal"))
        return False
    # Step 1, local one-action perturbations; AP9_1 and other late critical controls.
    ordered=[13,12,10,9,8,7,11,6,0,1,2,3,4,5]
    minute_candidates=[0,60,120,180,240,300,330,340,350,355,359,360,361,365,370,380,390,400,420,440,450,460,470,475,479,480,481,485,490,495,500,510,520,530,540,555,570,600,620,640,660,680,700,710,719,720]
    for i in ordered:
        for tm in minute_candidates:
            if time.perf_counter()>=deadline:break
            if i<6 and tm!=0:continue  # these are initial shield decisions
            check(change(current,i,tm),f"one:{i}:{tm}" if i!=13 else f"AP:{tm}")
    # Step 2, sequential coordinate descent with controlled time shifts.
    shifts=[-120,-90,-60,-45,-30,-20,-15,-10,-5,-2,-1,1,2,5,10,15,20,30,45,60,90,120]
    passes=0
    while time.perf_counter()<deadline and passes<8:
        passes+=1;changed=False
        for i in ordered[:8]:
            if i>=len(current):continue
            original=current[i].minute
            for sh in shifts:
                if time.perf_counter()>=deadline:break
                if check(change(current,i,original+sh),f"coordinate:{passes}:{i}:{sh}"):changed=True
        if not changed:break
    # Step 3, add one legal waking group at or before death; these actions
    # represent previously sleeping groups and will be validated for chronology.
    existing={x.group for x in current if x.mode!='方式4'}
    groups=[(g,m) for g,m in e.preferred.items() if m is not None and g not in existing]
    rng=random.Random(725775)
    rng.shuffle(groups)
    for g,m in groups:
        if time.perf_counter()>=deadline:break
        for tm in [0,120,240,360,420,480,540,600,650,680,700,710,720]:
            if time.perf_counter()>=deadline:break
            ev=current+[ControlEvent(tm,'开启',SLEEP_MODE[m],g)]
            check(ev,f"add_group:{g}:{tm}")
    # Step 4, random coordinated perturbations; high-probability no actual effect
    # but tests simple 2/3 control moves, not a newly invented search algorithm.
    while time.perf_counter()<deadline:
        ev=list(current)
        indices=rng.sample([6,7,8,9,10,11,12,13],rng.choice([2,2,3]))
        for i in indices:
            tm=ev[i].minute+rng.choice([-90,-60,-30,-15,-10,-5,-1,1,5,10,15,30,60,90])
            ev=change(ev,i,tm)
        check(ev,f"multi:{indices}")
    final=e.replay(Scenario(None),current)
    audit=validate_trace(data,current,final)
    if not (audit["pass"] and eligible(final,current)):raise AssertionError("Final invalid")
    events_csv(OUT/"best_schedule.csv",current)
    (OUT/"best_replay.json").write_text(json.dumps(final.to_dict(),ensure_ascii=False,indent=2),encoding="utf8")
    (OUT/"audit.json").write_text(json.dumps(audit,ensure_ascii=False,indent=2),encoding="utf8")
    summary=dict(original_minutes=base.duration_h*60,best_minutes=final.duration_h*60,improvement_minutes=(final.duration_h-base.duration_h)*60,attempts=attempts,elapsed_seconds=time.perf_counter()-clock,independent_pass=True,actions=len(current),new_record=final.duration_h>base.duration_h+1e-9,improvements=improvements,ap_probes=probes,model="V2 2.1.1",method="single-action/coordinate/add-group/multi-action local perturbation")
    (OUT/"summary.json").write_text(json.dumps(summary,ensure_ascii=False,indent=2),encoding="utf8")
    print("SUMMARY",json.dumps({a:b for a,b in summary.items() if a not in ("improvements","ap_probes")},ensure_ascii=False),flush=True)
if __name__=="__main__":
    try:main()
    except BaseException:
        traceback.print_exc()
        raise
