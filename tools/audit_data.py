"""独立检查原始CSV主键/单位及逐源标定；使用系数补全来源审计作补充依据。"""
from pathlib import Path
import csv,json,math,hashlib,sys
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'src'))
from data_loader import load_problem
from traffic import load_raw_traffic

def main():
    rows=lambda p:list(csv.DictReader(p.open(encoding='utf-8-sig')))
    (ROOT/'outputs/alignment_20261111').mkdir(parents=True,exist_ok=True)
    d=load_problem(ROOT/'data/current');t=load_raw_traffic(ROOT/'data/current')
    tables={p.name:rows(p) for p in (ROOT/'data/current').glob('*.csv')}
    keynames={'table_1_new_opt.csv':['基础覆盖区域'],'table_2.csv':['电源'],'table_3.csv':['GridX','GridY','基础覆盖区域'],'table_5.csv':['基础覆盖区域'],'table_6.csv':['RRU']}
    nulls={}
    for name,rs in tables.items():
        fields=keynames[name]
        if name=='table_6.csv' and 'RRU' not in rs[0]:fields=['发射硬件']
        keys=[tuple(q[k] for k in fields) for q in rs]
        assert len(set(keys))==len(keys) and all(all(k for k in key) for key in keys),name
        nulls[name]=sum(v is None or not str(v).strip() for q in rs for v in q.values())
    coeff={q['基础覆盖区域']:q for q in tables['table_5.csv']};maxerr=0
    for q in tables['table_1_new_opt.csv']:
        c=q['基础覆盖区域'];prb=float(q['avg_prb_utilization']);assert 0<=prb<=1
        maxerr=max(maxerr,abs(float(coeff[c]['数据量斜率'])*float(q['avg_traffic_gb'])+float(coeff[c]['截距'])-prb))
    assert maxerr<1e-7
    components=rows(ROOT/'provenance/20261111/table_2_cell_components.csv');rrus=d.unique_rru_rows();power={}
    assert {q['小区'] for q in components}=={r.cell for r in d.network_all}
    for source,ps in d.power_sources.items():
        intercept=math.fsum(d.rru_power_models[k].intercept_kw for k,row in rrus.items() if row.source==source)
        slopes=math.fsum(float(q['采用功耗斜率kW_per_PRB1'])*float(q['初始PRB比例']) for q in components if q['电源']==source)
        w=intercept+slopes;assert abs(ps.static_kw-w/4)<1e-10 and abs(ps.initial_kwh-5*w)<1e-9
        power[source]=dict(work_kw=w,static_kw=ps.static_kw,energy_kwh=ps.initial_kwh)
    result=dict(scope=dict(rru=len(rrus),sources=len(power),cells=len(d.network_all),grids=len(t.profiles)),traffic_gb=t.original_total_gb,nonbase_gb=t.original_nonbase_gb,grid_sum_gb=math.fsum(q.demand_gb for q in t.profiles.values()),initial_kwh=math.fsum(q.initial_kwh for q in d.power_sources.values()),static_kw=math.fsum(q.static_kw for q in d.power_sources.values()),reference_work_kw=math.fsum(q['work_kw'] for q in power.values()),prb_reconstruction_error=maxerr,per_source=power,empty_fields=nulls,empty_policy='Table6 contains optional empty slope slots; required mapped slots checked by loader/ReplayEngine')
    (ROOT/'outputs/alignment_20261111/DATA_AUDIT.json').write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf8')
    m=json.loads((ROOT/'manifest.json').read_text(encoding='utf8'));m['traffic_gb']=t.original_total_gb;m['nonbase_gb']=t.original_nonbase_gb;m['code_sha256']={str(p.relative_to(ROOT)).replace('\\','/'):hashlib.sha256(p.read_bytes()).hexdigest() for p in [ROOT/'main.py',*ROOT.joinpath('src').rglob('*.py')]};(ROOT/'manifest.json').write_text(json.dumps(m,ensure_ascii=False,indent=2),encoding='utf8')
    print(json.dumps({k:v for k,v in result.items() if k!='per_source'},ensure_ascii=False,indent=2))

if __name__=='__main__':main()
