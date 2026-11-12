"""任务3精确审计：固定12小时，积分最大PRB比例，单位ratio·hour。

此模块只评价完整日程，不冒充已实现任务3最小化搜索。
"""
from search.state import CaptureEngine,replay_states
from independent_validator import prepare_reference_grid_index,_evaluate_independent

def evaluate_task3(data,traffic,events):
    """完整回放且独立复核后积分[0,12h]；提前失效则返回无可行结果。"""
    # Closed window [0,720]: process controls/depletion at720 before feasibility.
    events = [e for e in events if e.minute <= 720]
    result,states=replay_states(CaptureEngine(data,traffic),None,events,independent=True,stop_minute=720)
    if result.status != "window_completed" or result.events_applied!=len(events):
        return dict(status='not_feasible_found',termination=result.reason,minutes=result.duration_h*60,integral_ratio_hour=None,independent_pass=True)
    integral=reference=0.
    index=prepare_reference_grid_index(data)
    for i,s in enumerate(states):
        if s.minute>=720:break
        end=min(720,states[i+1].minute if i+1<len(states) else 720)
        dt=(end-s.minute)/60
        integral+=s.snapshot.max_prb_percent/100*dt
        ref=_evaluate_independent(data,index,s.groups,s.off,set(data.power_sources)-s.alive,s.outage)
        reference+=ref['max_prb']/100*dt
    assert abs(integral-reference)<1e-7
    return dict(status='verified_feasible',minutes=720,integral_ratio_hour=integral,independent_integral_ratio_hour=reference,independent_pass=True)
