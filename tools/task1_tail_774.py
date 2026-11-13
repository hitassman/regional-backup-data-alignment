"""Task1 exploratory post-774 min search; heuristic special-casing ONLY in proposals.
Scoring and improvement proof: unchanged V2 ReplayEngine, eligible, independent_validator.
"""
from __future__ import annotations
from pathlib import Path
import sys,time,random,json,math,dataclasses,traceback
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

OUT=ROOT/"experiments/task1_774_tail/results";OUT.mkdir(parents=True,exist_ok=True)
SRC=ROOT/"experiments/task1_771_hybrid/results/best_schedule.csv"
SEED=774126030;rng=random.Random(SEED)
def key(v):return tuple(sorted((e.minute,e.action,e.mode,e.group,e.rru) for e in v))
def alter(v,i,t):
    z=list(v);z[i]=dataclasses.replace(z[i],minute=max(0,int(t)));return z
def main():
    t0=time.perf_counter()
    data=load_problem(ROOT/"data/current")
    traffic=load_raw_traffic(ROOT/"data/current")
    eng=ReplayEngine(data,traffic);scenario=Scenario(None)
    def evaluate(ev):
        try:
            r=eng.replay(scenario,ev)
            return r if eligible(r,ev) else None
        except (ValueError,AssertionError,OverflowError):
            return None
    ev0=read_events(SRC);r0=evaluate(ev0)
    assert r0 is not None and abs(r0.duration_h*60-774.1260298632)<.001
    assert validate_trace(data,ev0,r0)["pass"]
    best=r0;bev=list(ev0)
    seen={key(bev)};stats=dict(evaluated=0,valid=0,downhill=0,restarts=0);improvements=[]
    archive={key(bev):(best.duration_h*60,list(bev))}
    DEADLINE=time.perf_counter()+570
    def test(ev,tag):
        nonlocal best,bev
        if time.perf_counter()>=DEADLINE or len(ev)>30:return None
        k=key(ev)
        if k in seen:return None
        seen.add(k);stats["evaluated"]+=1
        r=evaluate(ev)
        if r is None:return None
        stats["valid"]+=1;score=r.duration_h*60
        if score>730:
            archive[k]=(score,list(ev))
            if len(archive)>300:
                arr=sorted(archive.items(),key=lambda x:x[1][0],reverse=True)
                archive.clear();fp=set()
                for kk,(sc,ee) in arr:
                    mark=tuple(sorted((x.group,x.mode,x.action,x.minute//15) for x in ee if x.minute>0))
                    if mark in fp and len(archive)>80:continue
                    fp.add(mark);archive[kk]=(sc,ee)
                    if len(archive)>=180:break
        if score>best.duration_h*60+1e-8:
            assert validate_trace(data,ev,r)["pass"]
            best,bev=r,list(ev)
            row=dict(minutes=score,tag=tag,actions=len(ev),seconds=time.perf_counter()-t0)
            improvements.append(row);print("IMPROVED",json.dumps(row),flush=True)
            events_csv(OUT/"best_schedule.csv",bev)
            (OUT/"best_replay.json").write_text(json.dumps(r.to_dict(),ensure_ascii=False,indent=2),encoding="utf8")
        return score
    # 1. Deliberately shift terminal critical active sources through 0..790.
    critical=["AR1","AE3","AM1","AC5","AA6","AD6","BC2","AP9","AC3"]
    for g in critical:
        ids=[i for i,x in enumerate(bev) if x.group==g and x.minute>0 and x.action=="开启"]
        for i in ids:
            t=bev[i].minute
            samples=list(range(max(0,t-25),min(790,t+51),2))+list(range(max(0,t-150),min(790,t+151),15))
            for u in dict.fromkeys(samples):
                if time.perf_counter()>=DEADLINE:break
                test(alter(bev,i,u),"scan:"+g)
    # 2. Coordinated anticorrelated moves for bottleneck sources.
    combos=[("AR1","AE3"),("AR1","AM1"),("AR1","AC5"),("AR1","AA6"),("AD6","AM1"),("AE3","AC5"),("AM1","AC5"),("BC2","AP9"),("BC2","AR1")]
    offsets=[-45,-30,-20,-10,-5,5,10,20,30,45]
    for g1,g2 in combos:
        if time.perf_counter()>=DEADLINE:break
        i=next((j for j,x in enumerate(bev) if x.group==g1 and x.action=="开启" and x.minute>0),None)
        j=next((j for j,x in enumerate(bev) if x.group==g2 and x.action=="开启" and x.minute>0),None)
        if i is None or j is None:continue
        t1,t2=bev[i].minute,bev[j].minute
        for a in offsets:
            for b in offsets:
                if time.perf_counter()>=DEADLINE:break
                candidate=alter(alter(bev,i,t1+a),j,t2+b)
                test(candidate,"pair:"+g1+":"+g2)
    # 3. Source replacement: never wake group already once woken. Try near late
    # critical instants; source feasibility determined ONLY by original replay.
    used={x.group for x in bev if x.mode!="方式4"}
    group_source=eng.group_source
    eligible_groups=[(g,m,group_source[g]) for g,m in eng.preferred.items() if m is not None and g not in used]
    eligible_groups.sort(key=lambda e:(0 if e[2] in ("AD","AM","AE","AC","AA","AR") else 1,e[2],e[0]))
    for g,m,s in eligible_groups:
        if time.perf_counter()>=DEADLINE:break
        for u in [0,360,450,520,600,660,700,720,730,740,750,760,770,775,780]:
            if time.perf_counter()>=DEADLINE:break
            test(bev+[ControlEvent(u,"开启",SLEEP_MODE[m],g)],"replacement:"+s+":"+g+":"+str(u))
    # 4. Non-greedy large neighborhood: permit poor intermediary schedules, use
    # a mix of random restarts and multi-action coherent time translations.
    incumbent=(best.duration_h*60,list(bev))
    k=0
    while time.perf_counter()<DEADLINE:
        k+=1
        if k%135==1:
            stats["restarts"]+=1
            ranked=sorted(archive.values(),key=lambda q:q[0],reverse=True)
            pool=ranked[:min(len(ranked),rng.choice([15,40,100]))]
            incumbent=(lambda p:(p[0],list(p[1])))(rng.choice(pool))
        score,ev=incumbent
        new=list(ev)
        mode=rng.random()
        movable=[i for i,x in enumerate(new) if x.minute>0]
        if mode<.15 and len(movable)>=2:
            # translate entire selected subset together, maintaining relative schedules
            sh=rng.choice([-120,-90,-60,-40,-20,-10,10,20,40,60,90,120])
            for i in rng.sample(movable,min(len(movable),rng.randint(2,6))):
                new=alter(new,i,new[i].minute+sh)
            op="coherent_shift"
        elif mode<.24:
            # remove one wake or mode4-off then allow annealing and rebuilding.
            ids=[i for i,x in enumerate(new) if x.minute>0]
            if ids:new.pop(rng.choice(ids))
            op="drop"
        elif mode<.34:
            used={x.group for x in new if x.mode!="方式4"}
            possible=[(g,m) for g,m in eng.preferred.items() if m is not None and g not in used]
            if possible:
                g,m=rng.choice(possible);new.append(ControlEvent(rng.choice([0,200,300,420,540,600,680,710,730,750,770]),"开启",SLEEP_MODE[m],g))
            op="add"
        else:
            if movable:
                for i in rng.sample(movable,min(len(movable),rng.choices([1,2,3,4,5],[8,32,30,22,8])[0])):
                    sh=rng.choice([-150,-120,-90,-60,-40,-25,-15,-10,-5,-2,-1,1,2,5,10,15,25,40,60,90,120,150])
                    new=alter(new,i,new[i].minute+sh)
            op="multi"
        new_score=test(new,op)
        if new_score is None:continue
        temp=4+16*(1-(k%135)/135)
        diff=new_score-score
        if diff>=0 or (diff>-85 and rng.random()<math.exp(diff/temp)):
            if diff<0:stats["downhill"]+=1
            incumbent=new_score,list(new)
    final=eng.replay(scenario,bev)
    audit=validate_trace(data,bev,final)
    assert audit["pass"] and eligible(final,bev)
    events_csv(OUT/"best_schedule.csv",bev)
    (OUT/"best_replay.json").write_text(json.dumps(final.to_dict(),ensure_ascii=False,indent=2),encoding="utf8")
    (OUT/"audit.json").write_text(json.dumps(audit,ensure_ascii=False,indent=2),encoding="utf8")
    valid=[x for x in final.trace if x["valid"]]
    summary=dict(original_minutes=r0.duration_h*60,best_minutes=final.duration_h*60,gain_minutes=(final.duration_h-r0.duration_h)*60,
                 actions=len(bev),elapsed_seconds=time.perf_counter()-t0,independent_pass=True,stats=stats,
                 minimum_coverage=min(x["coverage_grids"] for x in valid),
                 minimum_working_sources=min(x["working_sources"] for x in valid),
                 maximum_unserved_gb=max(x["unallocated_gb"] for x in valid),
                 reason=final.reason,improvements=improvements)
    (OUT/"summary.json").write_text(json.dumps(summary,ensure_ascii=False,indent=2),encoding="utf8")
    print("FINAL",json.dumps({k:v for k,v in summary.items() if k!="improvements"}),flush=True)
if __name__=="__main__":
    try:main()
    except BaseException:traceback.print_exc();raise
