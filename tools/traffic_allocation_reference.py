"""V2 流量分配的独立参考实现（可复用到现有求解器）。

输入：各 Grid 的固定真实业务量（GB）、初始化后冻结的各接收小区流量权重（GB）、
      Table3 原始 RSRP（dBm）、当前在线的基础小区集合。
输出：各 (Grid, 小区) 实际业务量（GB）和未承载业务量（GB）。

规则：正权重优先；在线权重全零时最大 RSRP 优先，仅并列最强者均分；
      无接收者则记为未承载业务。每次从头重算，绝不使用上一次状态的流量作基数。

本模块不会更改 RSRP>=-100dBm 的覆盖判定，也不会额外限制接收资格。
"""
from math import fsum, isclose

def allocate_one_grid(demand_gb, receivers):
    """计算一个 Grid 的分配。

    :param demand_gb: 本 Grid 固定真实需求 GB，必须非负。
    :param receivers: 当前在线的 [(cell_id, frozen_weight_gb, rsrp_dbm), ...]；
                      全部为关联关系内的内部基础小区，可含零权重。
    :return: (按小区的流量字典, 未承载GB)。
    """
    if demand_gb < 0:raise ValueError('Grid demand must be nonnegative')
    if not receivers:return {}, demand_gb
    if len({c for c,_,_ in receivers}) != len(receivers):raise ValueError('duplicate cell receiver')
    if any(w < 0 for _,w,_ in receivers):raise ValueError('negative frozen weight')
    positive=fsum(w for _,w,_ in receivers if w>0)
    if positive>0:
        return {c:demand_gb*(w/positive) if w>0 else 0. for c,w,_ in receivers}, 0.
    # Only if ALL online frozen weights are zero do we use RSRP tie-breaker.
    eligible=[(c,w,r) for c,w,r in receivers if r > -100]
    if not eligible:return {c:0. for c,_,_ in receivers}, demand_gb
    best=max(rsrp for _,_,rsrp in eligible)
    winners={c for c,_,rsrp in receivers if rsrp==best}
    each=demand_gb/len(winners)
    return {c:each if c in winners else 0. for c,_,_ in receivers}, 0.

def allocate_all_grids(grid_demand, receivers_by_grid, online_cells):
    """给定在线集合重算全部 Grid；不改变冻结权重和 Grid 总量。"""
    online=set(online_cells);by_grid={};unserved=0.
    for grid,demand in grid_demand.items():
        candidates=(x for x in receivers_by_grid[grid] if x[0] in online)
        q,not_served=allocate_one_grid(demand,list(candidates))
        if demand and not isclose(fsum(q.values())+not_served,demand,rel_tol=0,abs_tol=1e-8):
            raise ArithmeticError(f'Grid {grid} business not conserved')
        by_grid[grid]=q;unserved+=not_served
    return by_grid,unserved
