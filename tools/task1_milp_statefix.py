"""V2 Task1 experimental horizon MILP with corrected alive-state semantics.

Changes versus older prototype:
- Survival at times[j] is constrained in BOTH directions by cumulative modeled expenditure.
- Work and grid coverage count sources that still survive at each stage END.
- Candidate schedule is never treated as feasible until untouched continuous-time replay
  and independent validator both pass.
The power surrogate can still differ from allocation-dependent real power.
"""
from __future__ import annotations
import os,sys,time,json,traceback,math
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
sys.dont_write_bytecode=True
sys.path.insert(0,str(ROOT/"src"))
from data_loader import load_problem
from traffic import load_raw_traffic
from event_replay import ReplayEngine,ControlEvent,SLEEP_MODE
from rules import Scenario
from solver import eligible
from independent_validator import validate_trace
from runtime_utils import events_csv,read_events
import highspy
OUT=ROOT/"experiments/task1_milp_statefix/results"
OUT.mkdir(parents=True,exist_ok=True)
BASE=ROOT/"experiments/task1_791_postrefine/results/best_schedule.csv"
I=highspy.HighsVarType.kInteger

def dump(name,obj):
    (OUT/name).write_text(json.dumps(obj,ensure_ascii=False,indent=2),encoding="utf8")

def main():
    clock=time.perf_counter()
    data=load_problem(ROOT/"data/current");traffic=load_raw_traffic(ROOT/"data/current")
    eng=ReplayEngine(data,traffic)
    orig=read_events(BASE)
    reference=eng.replay(Scenario(None),orig)
    assert eligible(reference,orig) and validate_trace(data,orig,reference)["pass"]
    assert abs(reference.duration_h*60-791.53619710248)<.01
    best=reference;best_ev=list(orig)
    models=[]
    # model candidate times and fixed horizon, test new schedules under physical replay.
    # Coefficients: upper=every online RRU uses full PRB power; estimated=convex
    # proxy between idle and full rated (NOT a provable sufficient condition).
    configs=[
        (790,[0,240,360,480,600,690,740,790],"upper",45),
        (795,[0,240,360,480,600,690,740,795],"upper",45),
        (800,[0,240,360,480,600,690,740,800],"upper",45),
        (795,[0,240,360,480,600,690,740,770,795],"upper",50),
        (800,[0,240,360,480,600,690,740,770,800],"upper",50),
        (800,[0,200,320,440,560,650,720,760,800],"upper",50),
    ]
    def make_model(T,times,kind,timeout):
        started=time.perf_counter()
        K=range(len(times)-1);total=lambda it:sum(it,h.expr())
        h=highspy.Highs()
        h.setOptionValue("output_flag",False)
        h.setOptionValue("threads",1)
        h.setOptionValue("time_limit",float(timeout))
        h.setOptionValue("mip_rel_gap",.04)
        src=list(data.power_sources)
        rated={r:eng.model[r].intercept_kw+sum(max(0,a) for a in eng.model[r].prb_slopes) for r in eng.rrus}
        # A positive model power rate is only a surrogate; simulator is authoritative.
        if kind=="estimated":
            rated={r:max(eng.model[r].intercept_kw,eng.model[r].carrier_off_kw)+.57*(rated[r]-max(eng.model[r].intercept_kw,eng.model[r].carrier_off_kw)) for r in eng.rrus}
        z={(s,j):h.addVariable(lb=0,ub=1,type=I) for s in src for j in range(len(times))}
        y={(g,k):h.addVariable(lb=1 if eng.preferred[g] is None else 0,ub=1,type=I,obj=.002) for g in eng.groups for k in K}
        x={(r,k):h.addVariable(lb=0,ub=1,type=I,obj=.00005) for r in eng.rrus for k in K}
        v={(r,k):h.addVariable(lb=0,ub=1,type=I) for r in eng.rrus for k in K}
        power={(s,k):h.expr()+data.power_sources[s].static_kw for s in src for k in K}
        for r,row in eng.rrus.items():
            m=eng.model[r]
            preferred=eng.preferred[row.group]
            sleep=0. if preferred is None else {"power_off":m.power_off_kw,"extreme_sleep":m.extreme_sleep_kw,"deep_sleep":m.deep_sleep_kw}[preferred]
            for k in K:
                yy=y[row.group,k]
                h.addConstr(x[r,k]<=yy)
                if not row.carrier_shutdown:h.addConstr(x[r,k]==yy)
                h.addConstr(v[r,k]<=x[r,k])
                h.addConstr(v[r,k]<=z[row.source,k+1])
                h.addConstr(v[r,k]>=x[r,k]+z[row.source,k+1]-1)
                power[row.source,k]+=sleep*(1-yy)+m.carrier_off_kw*(yy-x[r,k])+rated[r]*x[r,k]
                if k:
                    # no action on powered-off source once dropped from working set
                    h.addConstr(x[r,k]-x[r,k-1]<=z[row.source,k])
                    h.addConstr(x[r,k-1]-x[r,k]<=z[row.source,k])
        for g in eng.groups:
            s=eng.group_source[g]
            for k in K:
                if k:
                    h.addConstr(y[g,k]>=y[g,k-1])
                    h.addConstr(y[g,k]-y[g,k-1]<=z[s,k])
        # Truthful source state at each control grid point:
        # z[s,j]==1 iff modeled accumulated expenditure *before* times[j]
        # is strictly below E0. Unlike the previous one-way implication,
        # the model cannot label an energized source 'dead' at no cost.
        # Death within one interval is represented by the end-state z[s,k+1];
        # exact fractional depletion and revised dynamic traffic remain
        # exclusively determined by formal replay.
        for source,ps in data.power_sources.items():
            h.addConstr(z[source,0]==1)
            maximum_kw=ps.static_kw+sum(
                max(m.intercept_kw+sum(max(0,a) for a in m.prb_slopes),
                    m.power_off_kw,m.extreme_sleep_kw,m.deep_sleep_kw,m.carrier_off_kw)
                for rr,row in eng.rrus.items() if row.source==source
                for m in [eng.model[rr]])
            big_m=ps.initial_kwh+T/60*maximum_kw+2
            for j in range(1,len(times)):
                h.addConstr(z[source,j]<=z[source,j-1])
                spent=total((times[k+1]-times[k])/60*power[source,k] for k in range(j))
                h.addConstr(spent<=ps.initial_kwh-1e-7+big_m*(1-z[source,j]))
                h.addConstr(spent>=ps.initial_kwh-big_m*z[source,j])
        for k in K:
            w={s:h.addVariable(lb=0,ub=1,type=I) for s in src}
            for s in src:
                h.addConstr(w[s]<=z[s,k+1])
                h.addConstr(w[s]<=total(v[r,k] for r,row in eng.rrus.items() if row.source==s))
            h.addConstr(total(w.values())>=6)
            coverage=[]
            for grid,p in traffic.profiles.items():
                c=h.addVariable(lb=0,ub=1,type=I)
                coverage.append(c)
                covered={eng.cell_rru[cell] for cell,sig in p.rsrp_by_cell.items() if sig>-100}
                h.addConstr(c<=total(v[r,k] for r in covered))
            h.addConstr(total(coverage)>=622)
        build=time.perf_counter()-started
        h.run();info=h.getInfo();status=h.modelStatusToString(h.getModelStatus())
        row=dict(target_minutes=T,kind=kind,model_fix="two_way_survival_and_end_stage_coverage",control_times=times[:-1],solver_status=status,
                 build_seconds=build,solve_seconds=time.perf_counter()-started-build,
                 model_objective=(info.objective_function_value if math.isfinite(info.objective_function_value) else None),
                 model_interpretation="Upper is conservative proxy; estimated is a heuristic proxy. No model status alone certifies formal feasibility.")
        if not h.getSolution().value_valid:
            row["candidate"]="unavailable"
            return row,None
        controls=[]
        woke={g:eng.preferred[g] is None for g in eng.groups}
        off=set()
        for k in K:
            when=times[k]
            # wake group controls then Mode 4; never issue controls to dead sources
            for g in eng.groups:
                if h.val(y[g,k])>.5 and not woke[g]:
                    controls.append(ControlEvent(when,"开启",SLEEP_MODE[eng.preferred[g]],g))
                    woke[g]=True
            for r,rr in eng.rrus.items():
                if not rr.carrier_shutdown or not woke[rr.group]:continue
                want_on=h.val(x[r,k])>.5
                if not want_on and r not in off:
                    controls.append(ControlEvent(when,"关闭","方式4",rr.group,r))
                    off.add(r)
                if want_on and r in off:
                    controls.append(ControlEvent(when,"开启","方式4",rr.group,r))
                    off.remove(r)
        row["actions"]=len(controls)
        try:
            result=eng.replay(Scenario(None),controls)
            row["replay_minutes"]=result.duration_h*60
            row["reason"]=result.reason
            row["eligible"]=eligible(result,controls)
            if row["eligible"]:
                audit=validate_trace(data,controls,result)
                row["independent_pass"]=audit["pass"]
                if audit["pass"]:
                    events_csv(OUT/f'candidate_{T}_{kind}_{len(times)}.csv',controls)
            return row,(controls,result) if row.get("independent_pass") else None
        except (ValueError,AssertionError) as exc:
            row["candidate_error"]=str(exc)
            return row,None
    for t,grid,kind,limit in configs:
        print("MODEL",t,kind,len(grid),flush=True)
        row,candidate=make_model(t,grid,kind,limit)
        models.append(row);dump("model_attempts.json",models)
        print("MODEL_DONE",json.dumps({k:v for k,v in row.items() if k not in ("model_interpretation",)},ensure_ascii=False),flush=True)
        if candidate and candidate[1].duration_h>best.duration_h+1e-9:
            controls,result=candidate
            assert validate_trace(data,controls,result)["pass"]
            best,best_ev=result,controls
            events_csv(OUT/"best_schedule.csv",best_ev)
            dump("best_replay.json",best.to_dict())
            dump("best_audit.json",validate_trace(data,best_ev,best))
            print("IMPROVED",best.duration_h*60,flush=True)
    events_csv(OUT/"best_schedule.csv",best_ev)
    dump("best_replay.json",best.to_dict())
    audit=validate_trace(data,best_ev,best);assert audit["pass"]
    dump("best_audit.json",audit)
    dump("summary.json",dict(original_minutes=reference.duration_h*60,
      best_minutes=best.duration_h*60,gain_minutes=(best.duration_h-reference.duration_h)*60,
      independently_verified=True,actions=len(best_ev),attempts=models,
      elapsed_seconds=time.perf_counter()-clock,
      conclusion="MILP candidate construction under original physics; model infeasibility does not prove formal infeasibility."))
    print("FINAL",best.duration_h*60,flush=True)

if __name__=="__main__":
    try:main()
    except BaseException:
        traceback.print_exc()
        raise
