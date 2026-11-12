"""One-off independent Task1 improvement experiment; NOT production code."""
from __future__ import annotations
import json, math, random, sys, time, traceback
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/"src"))
from data_loader import load_problem
from traffic import load_raw_traffic
from event_replay import ReplayEngine, ControlEvent
from rules import Scenario
from solver import eligible, solve
from independent_validator import validate_trace
from runtime_utils import events_csv, read_events

DEST=ROOT/"reports"/"task1_experiment_20261112"
DEST.mkdir(parents=True,exist_ok=True)
scenario=Scenario(None)

def evaluate(engine,ev):
    try:
        r=engine.replay(scenario,ev)
        if eligible(r,ev):
            return r
    except (ValueError,AssertionError,OverflowError):
        return None
    return None

def main():
    clock=time.perf_counter()
    baseline_path=DEST/"baseline"
    baseline_path.mkdir(exist_ok=True)
    baseline=solve(None,60,baseline_path)
    best_ev=read_events(baseline_path/"schedule.csv")
    data=load_problem(ROOT/"data/current")
    traffic=load_raw_traffic(ROOT/"data/current")
    engine=ReplayEngine(data,traffic)
    best=evaluate(engine,best_ev)
    log=[]
    if best is None:
        raise RuntimeError("No valid baseline after 60 seconds")
    validate_trace(data,best_ev,best)
    log.append(dict(kind="baseline",minutes=best.duration_h*60,at=time.perf_counter()-clock,actions=len(best_ev)))
    random.seed(20261112)
    end=time.perf_counter()+250
    trials=0
    improvements=0
    stagnation=0
    groups={e.group for e in best_ev if e.mode!="方式4"}
    available={g:m for g,m in engine.preferred.items() if m is not None}
    allgroups=list(available)
    phase=0
    while time.perf_counter()<end:
        trials+=1
        old=best_ev
        duration=best.duration_h*60
        # Focus on a wide variety of time shifts, adding/removing group wakes,
        # occasionally joint edits, and altering mode4 only when already in schedule.
        ev=list(old)
        touched=0
        for _ in range(1 if random.random()<0.83 else 2):
            if random.random()<0.83 and ev:
                j=random.randrange(len(ev))
                event=ev[j]
                if event.mode=="方式4":
                    continue
                if random.random()<0.04:
                    ev.pop(j);touched+=1
                else:
                    candidate_times=[0,1,5,10,20,30,45,60,90,120,180,240,300,360,420,480,540,600,660,700]
                    candidate_times += [max(0,int(duration)-delta) for delta in (1,2,5,10,15,30,45,60,90,120,180,240,300)]
                    candidate_times += [max(0,event.minute + delta) for delta in (-120,-60,-30,-15,-5,-1,1,5,15,30,60,120)]
                    tm=int(random.choice(candidate_times))
                    if tm != event.minute:
                        ev[j]=ControlEvent(tm,event.action,event.mode,event.group,event.rru);touched+=1
            else:
                newgs={e.group for e in ev if e.mode!="方式4"}
                choices=[g for g in allgroups if g not in newgs]
                if choices:
                    g=random.choice(choices)
                    tm=random.choice([0,30,60,120,180,240,360,max(0,int(duration)-60),max(0,int(duration)-180)])
                    from event_replay import SLEEP_MODE
                    ev.append(ControlEvent(int(tm),"开启",SLEEP_MODE[available[g]],g))
                    touched+=1
        if not touched:
            continue
        ev.sort(key=lambda e:(e.minute,e.mode,e.group,e.rru))
        r=evaluate(engine,ev)
        if r is not None and r.duration_h>best.duration_h+1e-8:
            if validate_trace(data,ev,r).get("pass"):
                best,best_ev=r,ev
                improvements+=1
                stagnation=0
                log.append(dict(kind="improvement",minutes=best.duration_h*60,at=time.perf_counter()-clock,actions=len(best_ev),trial=trials))
                events_csv(DEST/"best_schedule.csv",best_ev)
                (DEST/"best_result.json").write_text(json.dumps(best.to_dict(),ensure_ascii=False,indent=2),encoding="utf8")
                print("IMPROVED",best.duration_h*60,"at",time.perf_counter()-clock,flush=True)
        else:
            stagnation+=1
        if trials%100==0:print("TRIALS",trials,"best",best.duration_h*60,flush=True)
    final=engine.replay(scenario,best_ev)
    audit=validate_trace(data,best_ev,final)
    events_csv(DEST/"best_schedule.csv",best_ev)
    (DEST/"best_result.json").write_text(json.dumps(final.to_dict(),ensure_ascii=False,indent=2),encoding="utf8")
    summary=dict(baseline=baseline,improvements=improvements,trials=trials,elapsed_seconds=time.perf_counter()-clock,best_minutes=final.duration_h*60,reason=final.reason,independent_pass=audit["pass"],previous_known_best_minutes=725.775355,beats_previous=final.duration_h*60>725.775355,log=log)
    (DEST/"summary.json").write_text(json.dumps(summary,ensure_ascii=False,indent=2),encoding="utf8")
    print("FINAL",json.dumps({k:v for k,v in summary.items() if k not in ("baseline","log")},ensure_ascii=False),flush=True)
if __name__=="__main__":
    try:main()
    except BaseException:
        traceback.print_exc()
        raise
