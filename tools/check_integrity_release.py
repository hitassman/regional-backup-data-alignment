"""生成本轮全唤醒构造基线，独立回放四设置并逐帧核验；不是性能优化实验。"""
from pathlib import Path
import sys,json,hashlib,math
ROOT=Path(__file__).resolve().parents[1]
sys.dont_write_bytecode=True
sys.path.insert(0,str(ROOT/'src'))
from data_loader import load_problem
from traffic import load_raw_traffic
from event_replay import ReplayEngine
from rules import Scenario
from independent_validator import validate_trace
from runtime_utils import events_csv,atomic
from viewer import export

def main():
    out=ROOT/'outputs/integrity_20261112';out.mkdir(parents=True,exist_ok=True)
    data=load_problem(ROOT/'data/current');traffic=load_raw_traffic(ROOT/'data/current')
    before=json.loads((out/'before_replays.json').read_text(encoding='utf8')) if (out/'before_replays.json').exists() else []
    rows=[]
    for name,cap,old in [('task1',None,'smoke_task1_10'),('task2_200',200,'smoke200'),('task2_250',250,'smoke250'),('task2_300',300,'smoke300')]:
        folder=out/name;folder.mkdir(exist_ok=True)
        engine=ReplayEngine(data,traffic)
        events=engine.all_work_events()  # Fresh constructor; do not read historical schedules.
        events_csv(folder/'schedule.csv',events)
        r=engine.replay(Scenario(cap),events);audit=validate_trace(data,events,r)
        assert r.trace[0]['valid'] and r.events_applied==len(events) and audit['pass']
        atomic(folder/'replay_result.json',r.to_dict());atomic(folder/'independent_audit.json',audit)
        payload=export(data,traffic,events,cap,folder/'schedule.csv',folder/'replay.html')
        for f in payload['frames']:
            flow=payload['flows'][f['flow']]
            assert math.isclose(sum(flow['grid_suspended']),f['suspended'],abs_tol=1e-7)
            assert math.isclose(sum(flow['grid_traffic'])+f['suspended'],traffic.original_total_gb,abs_tol=1e-7)
        prior=next((v for v in before if v['case']==old),None)
        row=dict(case=name,cap=cap,minutes=r.duration_h*60,reason=r.reason,actions=len(events),independent_pass=audit['pass'],frames=len(payload['frames']),max_unserved_gb=max(f['suspended'] for f in payload['frames']),before_minutes=prior['minutes'] if prior else None,delta_minutes=r.duration_h*60-prior['minutes'] if prior else None,kind='fresh all-work construction, not optimization benchmark')
        atomic(folder/'summary.json',row);rows.append(row)
    atomic(out/'replay_comparison.json',rows)
    hashes={str(p.relative_to(ROOT)).replace('\\','/'):hashlib.sha256(p.read_bytes()).hexdigest() for p in [ROOT/'main.py',*sorted((ROOT/'src').rglob('*.py')),*sorted((ROOT/'data/current').glob('*.csv'))]}
    atomic(out/'after_hashes.json',hashes)
    oldhash=json.loads((out/'before_hashes.json').read_text(encoding='utf8')) if (out/'before_hashes.json').exists() else {}
    for name,h in oldhash.items():
        if name.replace('\\','/').startswith('data/current/'):
            assert hashes[name.replace('\\','/')]==h,'Frozen input changed'
    print(json.dumps(rows,ensure_ascii=False,indent=2))

if __name__=='__main__':main()
