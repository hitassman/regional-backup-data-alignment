"""V2 Task1 tail-horizon MILP from EXACT state at minute 600.

Experimental candidate generator only. It fixes controls through minute 600 to
the certified 791.536197-minute baseline, uses true surviving source energies
at 600, and prohibits phantom source deaths with two-way energy inequalities.
Checks coverage and working-source count at each stage END. Every submitted
record must pass unchanged V2 ReplayEngine and independent_validator.
"""
from __future__ import annotations
from pathlib import Path
import sys,math,json,time,traceback
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT/"src"));sys.dont_write_bytecode=True
from data_loader import load_problem,WORK
from traffic import load_raw_traffic
from event_replay import ReplayEngine,ControlEvent,SLEEP_MODE
from rules import Scenario,power_prb_fraction
from independent_validator import validate_trace
from runtime_utils import read_events,events_csv
from solver import eligible
import highspy
OUT=ROOT/"experiments/task1_milp_tailfix/results";OUT.mkdir(parents=True,exist_ok=True)
SRC=ROOT/"experiments/task1_791_postrefine/results/best_schedule.csv"
INTEGER=highspy.HighsVarType.kInteger
def save(path,v): (OUT/path).write_text(json.dumps(v,ensure_ascii=False,indent=2),encoding="utf8")
def main():
    clock=time.perf_counter()
    d=load_problem(ROOT/"data/current");traffic=load_raw_traffic(ROOT/"data/current")
    eng=ReplayEngine(d,traffic);original=read_events(SRC)
    base=eng.replay(Scenario(None),original)
    assert eligible(base,original) and abs(base.duration_h*60-791.53619710248)<.01
    assert validate_trace(d,original,base)["pass"]
    t0=600
    snap=next(x for x in base.trace if abs(x["time_min"]-t0)<1e-8)
    alive0={s for s,e in snap["energy_kwh"].items() if e>1e-9}
    energy0=dict(snap["energy_kwh"])
    # Fix the exact successful prefix. No new actions at/before minute 600.
    prefix=sorted([e for e in original if e.minute<=t0],key=lambda e:(e.minute,e.mode,e.group,e.rru))
    group0={g:eng.preferred[g] is None for g in eng.groups}
    off0=set()
    for e in prefix:
        if e.mode!="方式4":group0[e.group]=True
    for e in prefix:
        if e.mode=="方式4":
            if e.action=="关闭":off0.add(e.rru)
            else:off0.discard(e.rru)
    assert len(alive0)==9
    all_alive=set(d.power_sources)
    full=eng._snapshot({g:WORK for g in eng.groups},set(),all_alive,set())
    def dynamic_power(r,prb):
        m=eng.model[r]
        return m.intercept_kw+sum(sl*power_prb_fraction(prb.get(cell,0.0)) for cell,sl in zip(m.slope_cells,m.prb_slopes))
    peak={r:eng.model[r].intercept_kw+sum(max(0,a) for a in eng.model[r].prb_slopes) for r in eng.rrus}
    fallback={r:dynamic_power(r,full.prb_by_cell) for r in eng.rrus}
    def estimate_rates(times,alpha):
        # Source-grounded stage baseline: never read next-step optimization
        # decisions to determine costs. Inactive RRU receives full-network
        # hypothetical PRB, active uses exact reference allocation.
        rates={}
        for k in range(len(times)-1):
            t=times[k]
            prev=max((x for x in base.trace if x["time_min"]<=t+1e-8),key=lambda x:x["time_min"])
            alive={s for s,e in prev["energy_kwh"].items() if e>1e-9}
            states={g:eng.preferred[g] or WORK for g in eng.groups}
            off=set()
            for e in original:
                if e.minute>t:continue
                if e.mode!="方式4":states[e.group]=WORK
                elif e.action=="关闭":off.add(e.rru)
                else:off.discard(e.rru)
            sn=eng._snapshot(states,off,alive,set())
            for r,row in eng.rrus.items():
                active=states[row.group]==WORK and r not in off and row.source in alive
                observed=dynamic_power(r,sn.prb_by_cell) if active else fallback[r]
                fixed=max(eng.model[r].intercept_kw,eng.model[r].carrier_off_kw)
                rates[r,k]=max(fixed, fixed+alpha*(observed-fixed))
        return rates
    models=[]
    best=base;best_events=list(original)
    configs=[
        (795,[600,690,740,760,780,795],1.0,45),
        (800,[600,690,740,760,780,800],1.0,45),
        (800,[600,690,740,760,780,800],.95,45),
        (805,[600,690,740,760,780,805],1.0,45),
        (800,[600,660,700,740,760,780,800],.98,45),
        (810,[600,660,700,740,760,780,810],.95,45),
    ]
    for T,times,alpha,limit in configs:
        started=time.perf_counter();K=range(len(times)-1);N=len(times)
        rates=estimate_rates(times,alpha)
        h=highspy.Highs();h.setOptionValue("output_flag",False);h.setOptionValue("threads",1)
        h.setOptionValue("time_limit",float(limit));h.setOptionValue("mip_rel_gap",.015)
        S=list(d.power_sources)
        total=lambda vals:sum(vals,h.expr())
        z={(s,j):h.addVariable(lb=0,ub=1,type=INTEGER) for s in S for j in range(N)}
        y={(g,k):h.addVariable(lb=0,ub=1,type=INTEGER,obj=.001) for g in eng.groups for k in K}
        x={(r,k):h.addVariable(lb=0,ub=1,type=INTEGER,obj=.0001) for r in eng.rrus for k in K}
        v={(r,k):h.addVariable(lb=0,ub=1,type=INTEGER) for r in eng.rrus for k in K}
        power={(s,k):h.expr()+d.power_sources[s].static_kw for s in S for k in K}
        for g in eng.groups:
            h.addConstr(y[g,0]==(1 if group0[g] else 0))
            src=eng.group_source[g]
            for k in K:
                if k:
                    h.addConstr(y[g,k]>=y[g,k-1])
                    h.addConstr(y[g,k]-y[g,k-1]<=z[src,k])
        for r,row in eng.rrus.items():
            m=eng.model[r];mode=eng.preferred[row.group]
            sleep=0.0 if mode is None else {"power_off":m.power_off_kw,"extreme_sleep":m.extreme_sleep_kw,"deep_sleep":m.deep_sleep_kw}[mode]
            h.addConstr(x[r,0]==(1 if group0[row.group] and r not in off0 else 0))
            for k in K:
                h.addConstr(x[r,k]<=y[row.group,k])
                if not row.carrier_shutdown:h.addConstr(x[r,k]==y[row.group,k])
                if k:
                    h.addConstr(x[r,k]-x[r,k-1]<=z[row.source,k])
                    h.addConstr(x[r,k-1]-x[r,k]<=z[row.source,k])
                h.addConstr(v[r,k]<=x[r,k])
                h.addConstr(v[r,k]<=z[row.source,k+1])
                h.addConstr(v[r,k]>=x[r,k]+z[row.source,k+1]-1)
                power[row.source,k]+=sleep*(1-y[row.group,k])+m.carrier_off_kw*(y[row.group,k]-x[r,k])+rates[r,k]*x[r,k]
        for s in S:
            E=max(0.,energy0[s])
            h.addConstr(z[s,0]==(1 if s in alive0 else 0))
            mmax=d.power_sources[s].static_kw+sum(
                max(peak[r],mod.carrier_off_kw,mod.power_off_kw,mod.deep_sleep_kw,mod.extreme_sleep_kw)
                for r,row in eng.rrus.items() if row.source==s for mod in [eng.model[r]])
            big_m=E+(T-t0)/60*mmax+2
            for j in range(1,N):
                h.addConstr(z[s,j]<=z[s,j-1])
                spent=total((times[k+1]-times[k])/60*power[s,k] for k in range(j))
                h.addConstr(spent<=E-1e-7+big_m*(1-z[s,j]))
                h.addConstr(spent>=E-big_m*z[s,j])
        for k in K:
            w={s:h.addVariable(lb=0,ub=1,type=INTEGER) for s in S}
            for s in S:
                h.addConstr(w[s]<=z[s,k+1])
                h.addConstr(w[s]<=total(v[r,k] for r,row in eng.rrus.items() if row.source==s))
            h.addConstr(total(w.values())>=6)
            coverage=[]
            for profile in traffic.profiles.values():
                eligible_rrus={eng.cell_rru[cell] for cell,db in profile.rsrp_by_cell.items() if db>-100}
                c=h.addVariable(lb=0,ub=1,type=INTEGER)
                h.addConstr(c<=total(v[r,k] for r in eligible_rrus))
                coverage.append(c)
            h.addConstr(total(coverage)>=622)
        h.run();info=h.getInfo()
        status=h.modelStatusToString(h.getModelStatus())
        row=dict(target=T,alpha=alpha,stage_grid=times,status=status,
                 wall_seconds=time.perf_counter()-started,
                 objective=(info.objective_function_value if math.isfinite(info.objective_function_value) else None))
        if h.getSolution().value_valid:
            events=list(prefix)
            for k in range(1,len(K)):
                t=times[k]
                for g in eng.groups:
                    if h.val(y[g,k])>.5 and h.val(y[g,k-1])<.5:
                        events.append(ControlEvent(t,"开启",SLEEP_MODE[eng.preferred[g]],g))
                for r,rr in eng.rrus.items():
                    if not rr.carrier_shutdown:continue
                    xprev=h.val(x[r,k-1])>.5
                    xcurr=h.val(x[r,k])>.5
                    newly_woken=(h.val(y[rr.group,k-1])<.5 and h.val(y[rr.group,k])>.5)
                    # Group wake may leave a carrier-shutdown-capable RRU off.
                    # This requires an explicit simultaneous mode-4 close even
                    # though x was 0 while the group was sleeping.
                    if newly_woken and not xcurr:
                        events.append(ControlEvent(t,"关闭","方式4",rr.group,r))
                    elif xprev!=xcurr:
                        events.append(ControlEvent(t,"开启" if xcurr else "关闭","方式4",rr.group,r))
            row["controls"]=len(events)
            try:
                res=eng.replay(Scenario(None),events)
                row["replay_minutes"]=res.duration_h*60
                row["replay_reason"]=res.reason
                row["eligible"]=eligible(res,events)
                if row["eligible"]:
                    audit=validate_trace(d,events,res)
                    row["independent_pass"]=audit["pass"]
                    if audit["pass"]:
                        events_csv(OUT/f"candidate_{T}_{int(alpha*100)}_{len(times)}.csv",events)
                        if res.duration_h>best.duration_h+1e-9:
                            best=res;best_events=events
                            print("IMPROVEMENT",best.duration_h*60,flush=True)
            except (ValueError,AssertionError) as exc:
                row["replay_error"]=str(exc)
        else:row["candidate"]="none"
        models.append(row)
        save("attempts.json",models)
        print("ATTEMPT",json.dumps(row,ensure_ascii=False),flush=True)
    assert eligible(best,best_events)
    aud=validate_trace(d,best_events,best);assert aud["pass"]
    events_csv(OUT/"best_schedule.csv",best_events)
    save("best_replay.json",best.to_dict());save("audit.json",aud)
    save("summary.json",dict(original_minutes=base.duration_h*60,best_minutes=best.duration_h*60,
         gain_minutes=(best.duration_h-base.duration_h)*60,actions=len(best_events),
         initial_alive_sources=sorted(alive0),
         initial_energy_kwh={s:energy0[s] for s in sorted(alive0)},
         model="fixed verified prefix through minute 600; two-way source energy and end-interval coverage",
         independent_pass=True,elapsed_seconds=time.perf_counter()-clock,attempts=models))
    print("FINAL",best.duration_h*60,flush=True)
if __name__=="__main__":
    try:main()
    except BaseException:traceback.print_exc();raise
