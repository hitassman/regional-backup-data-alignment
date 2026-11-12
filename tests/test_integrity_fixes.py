"""审计漏洞与严格信号门槛回归；修复前必须失败。"""
import unittest,copy,math
from dataclasses import replace
from pathlib import Path
from test_v2 import tiny,ROOT
from traffic import GridProfile,allocate
from rules import Scenario
from event_replay import ReplayEngine,ControlEvent,Snapshot
from independent_validator import validate_trace
from search.state import CaptureEngine,replay_states
from viewer_payload import build_payload
from task3 import evaluate_task3

class Integrity(unittest.TestCase):
    def test_zero_sampling_is_not_dynamic_fallback(self):
        import tempfile,csv
        from traffic import load_raw_traffic
        with tempfile.TemporaryDirectory(dir=ROOT/'outputs') as tmp:
            root=Path(tmp)
            with (root/'table_1_new_opt.csv').open('w',encoding='utf-8-sig',newline='') as f:
                w=csv.writer(f);w.writerow(['基础覆盖区域','是否基础层小区','avg_traffic_gb']);w.writerows([['a',1,0],['b',1,0],['n',0,10]])
            with (root/'table_3.csv').open('w',encoding='utf-8-sig',newline='') as f:
                w=csv.writer(f);w.writerow(['GridX','GridY','基础覆盖区域','基础覆盖区域数据量','基础覆盖区域信号强度'])
                for grid in [0,1]:
                    for c,rsrp in [('a',-100 if grid==0 else -99.999),('b',-100.001 if grid==0 else -99.999),('n',-80 if grid==0 else -90)]:w.writerow([grid,0,c,0,rsrp])
            t=load_raw_traffic(root)
            self.assertEqual([t.profiles[f'{i},0'].demand_gb for i in [0,1]],[5,5])
            self.assertEqual(t.profiles['0,0'].frozen_weight,{'a':0,'b':0})
            self.assertEqual(t.profiles['1,0'].frozen_weight,{'a':.5,'b':.5})
            a=allocate(t,{'a','b'})
            self.assertEqual(a.unallocated_gb,5)
            self.assertEqual(a.cell_traffic_gb,{'a':2.5,'b':2.5})
    def test_shifted_start_rejected(self):
        d,t=tiny(energy=1);r=ReplayEngine(d,t).replay(Scenario(None),[])
        p=copy.deepcopy(r.trace[0]);p.update(time_min=100,time_h=100/60)
        fake=replace(r,duration_h=100/60,reason=None,trace=[p],remaining_energy_kwh=p['energy_kwh'],depletion_events=[])
        from solver import eligible
        self.assertFalse(eligible(fake,[]))
        with self.assertRaises(AssertionError):validate_trace(d,[],fake)
    def test_valid_prefix_rejected(self):
        d,t=tiny(7,energy=1);ev=[ControlEvent(1,'关闭','方式4','g0','r0')]
        r=ReplayEngine(d,t).replay(Scenario(None),ev);trace=copy.deepcopy(r.trace[:2])
        fake=replace(r,duration_h=1/60,reason=None,trace=trace,remaining_energy_kwh=trace[-1]['energy_kwh'],depletion_events=[])
        from solver import eligible
        self.assertFalse(eligible(fake,ev))
        with self.assertRaises(AssertionError):validate_trace(d,ev,fake)
    def test_initial_energy_tampering(self):
        d,t=tiny();r=ReplayEngine(d,t).replay(Scenario(None),[]);r.trace[0]['energy_kwh']['p0']+=1
        with self.assertRaises(AssertionError):validate_trace(d,[],r)
    def test_coverage_strict(self):
        import numpy as np
        from search.joint_takeover import GridScreen
        d,t=tiny()
        for signal,expected in [(-100,0),(-99.999,1),(-100.001,0)]:
            p=t.profiles['0,0'];tt=replace(t,profiles={'0,0':replace(p,rsrp_by_cell={c:signal for c in p.frozen_weight})})
            self.assertEqual(allocate(tt,set(tt.decision_cells)).covered_grid_count,expected)
            d.grid_records=[replace(q,rsrp=signal) for q in d.grid_records]
            e=ReplayEngine(d,tt);r=e.replay(Scenario(None),[])
            self.assertEqual(r.trace[0]['coverage_grids'],expected)
            self.assertTrue(validate_trace(d,[],r)['pass'])
            screen=GridScreen(e)
            self.assertEqual(screen.screen(np.ones(len(screen.cells),dtype=bool),None).covered,expected)
    def test_coverage_621_622(self):
        d,t=tiny();e=ReplayEngine(d,t)
        for count,valid in [(621,False),(622,True)]:
            ps={str(i):GridProfile(1,{'c0':1},{'c0':-99.999 if i<count else -100},0) for i in range(731)}
            a=allocate(replace(t,profiles=ps),{'c0'})
            s=Snapshot(a.covered_grid_count,622,731,count/731,0,731,0,'',{}, {},6)
            self.assertEqual(e._failure(s,None) is None,valid)
            from data_loader import GridRecord
            d.grid_records=[GridRecord(str(i),0,0,'c0',-99.999 if i<count else -100,1) for i in range(731)]
            tt=replace(t,profiles=ps,original_total_gb=731,original_internal_base_gb=731)
            rr=ReplayEngine(d,tt).replay(Scenario(None),[])
            self.assertEqual(rr.trace[0]['valid'],valid)
            self.assertTrue(validate_trace(d,[],rr)['pass'])
    def test_viewer_allows_unserved(self):
        from data_loader import GridRecord
        from runtime_utils import events_csv
        d,t=tiny(7);d.rru_cells[-1]=replace(d.rru_cells[-1],power_off_count=1)
        d.grid_records=[GridRecord(str(i),0,0,f'c{i}',-80,10) for i in range(7)]
        t=replace(t,profiles={str(i):GridProfile(10,{f'c{i}':1},{f'c{i}':-80},0) for i in range(7)})
        e=CaptureEngine(d,t);r,states=replay_states(e,None,[],independent=True)
        out=ROOT/'outputs/integrity_20261112';out.mkdir(parents=True,exist_ok=True);events_csv(out/'empty.csv',[])
        payload=build_payload(e,t,r,states,[],None,out/'empty.csv',{'data':ROOT/'data/current'})
        self.assertEqual(payload['frames'][0]['suspended'],10)
        self.assertEqual(payload['meta']['rules']['rsrp_comparison'],'>')
        self.assertEqual(payload['meta']['data_manifest']['dataset_version'],'regional_20261111')
        for f in payload['flows']:
            self.assertAlmostEqual(sum(f['grid_traffic'])+sum(f['grid_suspended']),70)
    def test_viewer_online_zero_ineligible(self):
        from data_loader import GridRecord
        from runtime_utils import events_csv
        d,t=tiny(7)
        d.internal_non_base_cells={'n'}
        d.grid_records=[GridRecord(str(i),0,0,f'c{i}',-100 if i==0 else -80,0 if i==0 else 10) for i in range(7)]+[GridRecord('0',0,0,'n',-80,10)]
        t=replace(t,nonbase_cells=frozenset({'n'}),original_nonbase_gb=10,original_internal_base_gb=60,
                  profiles={str(i):GridProfile(10,{f'c{i}':0 if i==0 else 1},{f'c{i}':-100 if i==0 else -80},10 if i==0 else 0) for i in range(7)})
        e=CaptureEngine(d,t);r,states=replay_states(e,None,[],independent=True)
        out=ROOT/'outputs/integrity_20261112';out.mkdir(parents=True,exist_ok=True);events_csv(out/'empty.csv',[])
        p=build_payload(e,t,r,states,[],None,out/'empty.csv',{'data':ROOT/'data/current'})
        self.assertTrue(r.trace[0]['valid'])
        self.assertEqual(p['flows'][0]['grid_suspended'][0],10)
        self.assertEqual(p['flows'][0]['grid_traffic'][0],0)
    def test_trace_structure_tampering(self):
        d,t=tiny();original=ReplayEngine(d,t).replay(Scenario(None),[])
        for kind in ['duplicate','nan','status','demand','future_depletion','final_nan','alive','coverage_ratio','served','event_kind','horizon']:
            r=copy.deepcopy(original)
            if kind=='duplicate':r.trace[-1]['time_min']=0
            if kind=='nan':r.trace[0]['total_power_kw']=float('nan')
            if kind=='status':r.status='window_completed'
            if kind=='demand':r.initial_traffic_gb+=1
            if kind=='future_depletion':r.depletion_events.append({'source':'p1','time_min':10000})
            if kind=='final_nan':r.remaining_energy_kwh['p0']=float('nan')
            if kind=='alive':r.trace[0]['alive_sources']+=1
            if kind=='coverage_ratio':r.trace[0]['coverage_ratio']=0
            if kind=='served':r.trace[0]['served_gb']+=1
            if kind=='event_kind':r.trace[-1]['event_kind']='control'
            if kind=='horizon':r.horizon_h=12
            with self.subTest(kind=kind),self.assertRaises(AssertionError):validate_trace(d,[],r)
    def test_task3_ignores_future(self):
        d,t=tiny(energy=20)
        base=evaluate_task3(d,t,[])
        future=evaluate_task3(d,t,[ControlEvent(1300,'关闭','方式4','g0','r0')])
        self.assertEqual(base,future)
    def test_task3_boundary_depletion(self):
        d,t=tiny(energy=12)
        self.assertEqual(evaluate_task3(d,t,[])['status'],'not_feasible_found')
    def test_task3_boundary_control(self):
        d,t=tiny(energy=20)
        ev=[ControlEvent(720,'关闭','方式4','g0','r0')]
        self.assertEqual(evaluate_task3(d,t,ev)['status'],'not_feasible_found')
    def test_task3_boundary_still_six(self):
        d,t=tiny(7,energy=12)
        ans=evaluate_task3(d,t,[])
        self.assertEqual(ans['status'],'verified_feasible')
        self.assertAlmostEqual(ans['integral_ratio_hour'],1.2,7)
    def test_task3_boundary_control_valid(self):
        d,t=tiny(7,energy=20)
        ans=evaluate_task3(d,t,[ControlEvent(720,'关闭','方式4','g0','r0')])
        self.assertEqual(ans['status'],'verified_feasible')
        self.assertAlmostEqual(ans['integral_ratio_hour'],1.2,7)
    def test_task3_piecewise_integral(self):
        d,t=tiny(7,energy=100)
        ev=[ControlEvent(360,'关闭','方式4','g0','r0')]
        # First6h: max10%; next6h: max70/6 percent, using the same total70GB.
        self.assertAlmostEqual(evaluate_task3(d,t,ev)['integral_ratio_hour'],1.3,7)

if __name__=='__main__':unittest.main()
