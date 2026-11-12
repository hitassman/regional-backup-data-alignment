"""新规则的边界、真实数据及搜索/回放/Viewer全链路回归。"""
from pathlib import Path
import sys,unittest,math,random
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'src'))
from traffic import GridProfile,RawTrafficDataset,allocate,load_raw_traffic
from data_loader import load_problem,WORK
from event_replay import ReplayEngine
from independent_validator import validate_trace
from rules import Scenario

class Rsrp(unittest.TestCase):
    def test_task3_integral(self):
        from test_v2 import tiny
        from task3 import evaluate_task3
        d,t=tiny(energy=100)
        ans=evaluate_task3(d,t,[])
        self.assertEqual(ans['status'],'verified_feasible')
        self.assertAlmostEqual(ans['integral_ratio_hour'],1.2,7)
    def test_task3_early_failure(self):
        from test_v2 import tiny
        from task3 import evaluate_task3
        d,t=tiny()
        self.assertEqual(evaluate_task3(d,t,[])['status'],'not_feasible_found')
    def dataset(self,weights,signals):
        return RawTrafficDataset({'g':GridProfile(12,weights,signals,0)},frozenset(weights),frozenset(),frozenset(),12,0,12,0,len(weights))
    def test_positive(self):
        a=allocate(self.dataset({'a':1,'b':3,'c':0},{'a':-120,'b':-110,'c':-80}),{'a','b','c'})
        self.assertEqual(a.cell_traffic_gb,{'a':3,'b':9,'c':0})
    def test_unique_strongest(self):
        a=allocate(self.dataset({'a':0,'b':0},{'a':-80,'b':-90}),{'a','b'})
        self.assertEqual(a.cell_traffic_gb,{'a':12,'b':0})
    def test_tied_strongest(self):
        a=allocate(self.dataset({'a':0,'b':0},{'a':-80,'b':-80}),{'a','b'})
        self.assertEqual(a.cell_traffic_gb,{'a':6,'b':6})
    def test_threshold_exact(self):
        for rsrp in (-100,-100.1):
            a=allocate(self.dataset({'a':0},{'a':rsrp}),{'a'})
            self.assertEqual(a.unallocated_gb,12)
            # 20261112用户修订：覆盖也严格>-100；两者均不得贡献覆盖。
            self.assertEqual(a.covered_grid_count,0)
        a=allocate(self.dataset({'a':0},{'a':-99.9}),{'a'})
        self.assertEqual(a.cell_traffic_gb,{'a':12})
    def test_empty(self):
        self.assertEqual(allocate(self.dataset({'a':0},{'a':-80}),set()).unallocated_gb,12)
    def test_toggle(self):
        d=self.dataset({'a':0,'b':0},{'a':-80,'b':-90})
        previous=None
        for on in ({'a','b'},{'b'},set(),{'a'},{'a','b'},{'b'},{'a','b'}):
            a=allocate(d,on)
            self.assertEqual(sum(a.cell_traffic_gb.values())+a.unallocated_gb,12)
            if on=={'a','b'}:
                if previous:self.assertEqual(previous,a)
                previous=a
    def test_real_screen_independent(self):
        import numpy as np
        from search.joint_takeover import GridScreen
        d=load_problem(ROOT/'data/current');t=load_raw_traffic(ROOT/'data/current');e=ReplayEngine(d,t);screen=GridScreen(e)
        rng=random.Random(11)
        for _ in range(8):
            cells={c for c in screen.cells if rng.random()<.25}
            a=allocate(t,cells);mask=np.array([c in cells for c in screen.cells]);v=screen.screen(mask,250)
            self.assertAlmostEqual(v.uncovered_gb,a.unallocated_gb,7)
            expected=max((max(0,d.prb_coefficients[c].slope*q+d.prb_coefficients[c].intercept) for c,q in a.cell_traffic_gb.items()),default=0)
            # Zero-allocation online cells still have an intercept.
            expected=max((max(0,d.prb_coefficients[c].slope*a.cell_traffic_gb.get(c,0)+d.prb_coefficients[c].intercept) for c in cells),default=0)
            self.assertAlmostEqual(v.max_prb,expected,7)
        for cap in (None,200,250,300):
            r=e.replay(Scenario(cap),e.all_work_events())
            self.assertTrue(validate_trace(d,e.all_work_events(),r)['pass'])
    def test_viewer(self):
        from viewer import export
        d=load_problem(ROOT/'data/current');t=load_raw_traffic(ROOT/'data/current');e=ReplayEngine(d,t)
        out=ROOT/'outputs/integrity_20261112/reference_viewer';out.mkdir(parents=True,exist_ok=True)
        from runtime_utils import events_csv
        events_csv(out/'generated.csv',e.all_work_events())
        p=export(d,t,e.all_work_events(),None,out/'generated.csv',out/'replay.html')
        self.assertAlmostEqual(p['meta']['total_initial_traffic_gb'],sum(d.initial_traffic_by_cell.values()),7)
    def test_table5_ratio_adapter(self):
        import csv
        d=load_problem(ROOT/'data/current')
        with (ROOT/'data/current/table_5.csv').open(encoding='utf-8-sig') as f:
            for row in csv.DictReader(f):
                c=row['基础覆盖区域']
                if c in d.decision_cells:
                    self.assertAlmostEqual(d.prb_coefficients[c].slope/100,float(row['数据量斜率']))
                    self.assertAlmostEqual(d.prb_coefficients[c].intercept/100,float(row['截距']))
    def test_zero_screen_threshold(self):
        import numpy as np
        from test_v2 import tiny
        from search.joint_takeover import GridScreen
        from dataclasses import replace
        d,t=tiny()
        cells=sorted(d.decision_cells)
        t=replace(t,profiles={'0,0':GridProfile(60,{c:0 for c in cells},{c:r for c,r in zip(cells,[-100,-100.1,-99.9,-80,-80,-90])},0)})
        screen=GridScreen(ReplayEngine(d,t))
        for on in ({cells[0]},set(cells),{cells[0],cells[1]},{cells[2]}):
            a=allocate(t,on);v=screen.screen(np.array([c in on for c in screen.cells]),250)
            self.assertAlmostEqual(v.uncovered_gb,a.unallocated_gb)
            self.assertAlmostEqual(v.max_prb,max(a.cell_traffic_gb.values(),default=0))

if __name__=='__main__':unittest.main()
