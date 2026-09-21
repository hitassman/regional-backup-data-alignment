"""Evaluate a schedule with two engines and build a standalone offline viewer."""
import argparse
from dataclasses import asdict,replace
import hashlib,json,subprocess,sys,time,math,csv
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
sys.dont_write_bytecode=True
sys.path[:0]=[str(ROOT/'src'),str(ROOT/'.python_packages')]
from backup_optimizer.model_engine import build_scenario,read_schedule_csv,simulate,SimulationConfig,result_to_csv
from backup_optimizer.shared_alignment import load_shared_scenario
from backup_optimizer.meeting_thresholds import load_meeting_scenario, THRESHOLDS
from backup_optimizer.independent_replay import MatrixReplay,compare_replays
from backup_optimizer.prb_metrics import flow_prb_metrics


def code_commit():
    packaged=ROOT/'portable_manifest.json'
    if packaged.exists():return json.loads(packaged.read_bytes()).get('source_commit','portable-export')
    try:return subprocess.check_output(['git','rev-parse','HEAD'],cwd=ROOT,text=True,stderr=subprocess.DEVNULL).strip()
    except (OSError,subprocess.CalledProcessError):return 'unversioned-local-copy'


def main():
    from prepare_snapshot_data import ensure_snapshot_data
    ensure_snapshot_data(ROOT)
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--schedule',type=Path,required=True,help='Canonical time_min,hardware,state CSV from write_schedule_csv')
    p.add_argument('--output-dir',type=Path,required=True)
    p.add_argument('--dataset',choices=['shared','original','meeting'],default='shared')
    p.add_argument('--threshold',type=int,choices=THRESHOLDS,help='Required for meeting dataset: unified good/receive/release RSRP')
    p.add_argument('--weights',choices=['original','current'],help='Explicit override, recorded in the report')
    p.add_argument('--horizon',type=int,default=1200)
    p.add_argument('--energy-overlay',type=Path,help='Explicit experimental energy overlay JSON; preserved in provenance')
    args=p.parse_args()
    if args.horizon<0: p.error('horizon must be nonnegative')
    started=time.perf_counter()
    initialization=None
    if args.dataset=='meeting':
        if args.threshold is None:p.error('--dataset meeting requires --threshold')
        s,initialization=load_meeting_scenario(ROOT,args.threshold)
    else:
        if args.threshold is not None:p.error('--threshold applies only to --dataset meeting')
        s=load_shared_scenario(ROOT) if args.dataset=='shared' else build_scenario(ROOT/'data/unified_2026-09-07/raw',ROOT)
    if args.weights: s=replace(s,migration_weight_basis=args.weights)
    energy_overlay=None
    if args.energy_overlay:
        overlay=json.loads(args.energy_overlay.read_text(encoding='utf-8'))
        for name,digest in overlay.get('raw_hashes',{}).items():
            if Path(name).name!=name or hashlib.sha256((s.data_dir/name).read_bytes()).hexdigest()!=digest:
                raise ValueError('Energy overlay base data hash mismatch')
        energy=dict(s.power_initial_kwh)
        for power,change in overlay['energy_changes'].items():
            if power not in energy or float(change['before_kwh'])!=energy[power]:raise ValueError('Energy overlay base value mismatch')
            value=float(change['after_kwh'])
            if not math.isfinite(value) or value<=0:raise ValueError('Energy must be finite and positive')
            energy[power]=value
        s=replace(s,power_initial_kwh=energy)
        energy_overlay=dict(name=args.energy_overlay.name,sha256=hashlib.sha256(args.energy_overlay.read_bytes()).hexdigest(),changes=overlay['energy_changes'])
    schedule=read_schedule_csv(args.schedule)
    reference=simulate(s,schedule,SimulationConfig(horizon_hours=args.horizon/60))
    replay=MatrixReplay(s)
    frames=[]; flows=[]; flow_key=None
    def observe(d):
        nonlocal flow_key
        key=d['active'].tobytes()
        if flow_key!=key:
            flow_key=key
            flows.append(dict(traffic=d['traffic'].tolist(),active=d['active'].astype(int).tolist(),
                              coverage=''.join(map(str,d['coverage'].astype(int).tolist())),
                              grid_traffic=d['grid_traffic'].tolist(),grid_suspended=d['grid_suspended'].tolist()))
        row=d['row']
        frames.append(dict(t=row.time_min,good=row.good_grids,working=row.working_powers,
            alive=row.alive,reason=row.failure_reason,suspended=row.suspended_traffic,
            total=row.total_current_traffic,energy=d['remaining'].tolist(),rates=d['rates'].tolist(),
            states=d['states'].tolist(),hardware_rates=d['hardware_rates'].tolist(),flow=len(flows)-1))
    independent,stats=replay.run(schedule,args.horizon,on_snapshot=observe)
    agreement=compare_replays(reference,independent)
    good_cells=[[replay.ci[c] for c,signal in s.grid_rsrp.get(g,{}).items() if signal>=s.rsrp_threshold] for g in replay.grids]
    metadata=dict(rule_version='shared-2026-09-16-v1' if args.dataset=='shared' and s.migration_weight_basis=='current' else 'custom-or-historical',dataset=s.input_paths.dataset_version+(' / 实验电量' if energy_overlay else ''),energy_overlay=energy_overlay,schedule_name=args.schedule.name,
        schedule_sha256=hashlib.sha256(args.schedule.read_bytes()).hexdigest(),
        data_manifest=json.loads(s.input_paths.manifest.read_text(encoding='utf-8-sig')),
        code_commit=code_commit(),
        evaluator_sources={str(f.relative_to(ROOT)):hashlib.sha256(f.read_bytes()).hexdigest() for f in [Path(__file__),ROOT/'src/backup_optimizer/model_engine.py',ROOT/'src/backup_optimizer/independent_replay.py',ROOT/'src/backup_optimizer/shared_alignment.py',ROOT/'src/backup_optimizer/evaluator_view.html',ROOT/'src/backup_optimizer/evaluator_presentation.html']},
        rules=dict(coverage_target=.85,min_working_powers=6,step_minutes=1,rsrp_dbm=s.rsrp_threshold,
                   migration_rsrp_dbm=s.migration_rsrp_threshold if s.migration_rsrp_threshold is not None else s.rsrp_threshold,
                   sleep_switch_rule='meeting_20260821_item11_initial_or_terminal',
                   release_weak_holdings=s.release_weak_holdings,migration_weights=s.migration_weight_basis,
                   prb_capacity_hard_limit=False,stop_at_first_failure=True,suspended_traffic_allowed=True),
        last_feasible_minute=max((r.time_min for r in reference.timeline if r.alive),default=None),
        first_failure_minute=reference.timeline[-1].time_min if not reference.timeline[-1].alive else None,
        horizon=args.horizon,agreement=agreement,stats=stats,
        qualification='This is schedule feasibility evaluation, not an optimality certificate. Unspecified upstream dynamic rules use the recorded trial assumptions.')
    if initialization is not None:
        metadata['rule_version']=initialization['rule_version'] if not args.weights or args.weights=='current' else 'custom-meeting-weights'
        metadata['dataset']='shared_2026-09-14 + original base0 demand / unified RSRP '+str(args.threshold)+(' / experimental energy' if energy_overlay else '')
        metadata['initialization']=initialization
        metadata['rules']['nonbase_initial_migration']=True
        metadata['rules']['initial_suspended_GB']=sum(s.initial_suspended_by_grid.values())
        for name in ('meeting_thresholds.py','data_loader.py'):
            source=ROOT/'src/backup_optimizer'/name
            metadata['evaluator_sources'][str(source.relative_to(ROOT))]=hashlib.sha256(source.read_bytes()).hexdigest()
    data=dict(meta=metadata,frames=frames,flows=flows,grids=[list(g) for g in replay.grids],good_cells=good_cells,
        powers=replay.powers,initial_energy=replay.energy.tolist(),hardware=replay.hardware,
        hardware_power=replay.hp.tolist(),hardware_group=[s.hardware_specs[h].group for h in replay.hardware],
        cells=replay.cells,cell_hardware=replay.cell_hw.tolist(),cell_prb_slope=replay.prb_slope.tolist(),
        cell_prb_intercept=replay.prb_intercept.tolist(),shutdown=[s.shutdown_time_h.get(c) for c in replay.cells],
        actions=sorted(schedule.snapshots()))
    data['prb_metrics']=flow_prb_metrics(data)
    metric_source=ROOT/'src/backup_optimizer/prb_metrics.py'
    metadata['evaluator_sources'][str(metric_source.relative_to(ROOT))]=hashlib.sha256(metric_source.read_bytes()).hexdigest()
    metadata['prb_metric_scope']='Active optimization cells only; raw percentages; unweighted mean; P95 linear interpolation at 0.95*(n-1); strictly >100 counted; missing values excluded.'
    out=args.output_dir;out.mkdir(parents=True,exist_ok=True)
    with (out/'prb_timeline.csv').open('w',encoding='utf-8-sig',newline='') as handle:
        fields=['time_min','active_cells','mean_raw_percent','max_raw_percent','p95_raw_percent','over_100_cells','over_100_fraction']
        writer=csv.DictWriter(handle,fieldnames=fields);writer.writeheader()
        writer.writerows(dict(time_min=f['t'],**data['prb_metrics'][f['flow']]) for f in frames)
    payload=json.dumps(data,ensure_ascii=False,separators=(',',':'),allow_nan=False)
    template=(ROOT/'src/backup_optimizer/evaluator_view.html').read_text(encoding='utf-8')
    presentation=(ROOT/'src/backup_optimizer/evaluator_presentation.html').read_text(encoding='utf-8')
    html=template.replace('__PRESENTATION_VIEW__',presentation).replace('__EVALUATION_DATA__',payload.replace('<','\\u003c'))
    (out/'评估器.html').write_text(html,encoding='utf-8')
    (out/'evaluation.json').write_text(payload,encoding='utf-8')
    (out/'timeline.csv').write_text(result_to_csv(reference),encoding='utf-8')
    metadata['evaluation_seconds']=time.perf_counter()-started
    (out/'validation.json').write_text(json.dumps(metadata,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps(dict(output=str(out.resolve()),frames=len(frames),flow_snapshots=len(flows),html_bytes=len(html.encode('utf-8')),last_feasible=metadata['last_feasible_minute'],first_failure=metadata['first_failure_minute'],agreement=agreement),ensure_ascii=False))

if __name__=='__main__': main()
