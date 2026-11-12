"""离线交互页面导出：接收V2数据、日程与容量约束；调用viewer_payload取得真实回放数据，嵌入单个HTML，不访问历史缓存。浏览器脚本只负责展示，不参与求解判定。"""

from pathlib import Path
import json
from search.state import CaptureEngine, replay_states
from viewer_payload import build_payload

ROOT = Path(__file__).resolve().parents[1]


def export(data, traffic, events, cap, schedule, out):
    """导出可离线打开的HTML。
    输入V2数据、日程、容量档、来源路径及HTML目标；返回页面数据。先调用build_payload，再将JSON与交互代码写入单文件；展示不参与可行性判断。"""
    engine = CaptureEngine(data, traffic)
    result, states = replay_states(engine, cap, events, independent=True)
    payload = build_payload(
        engine, traffic, result, states, events, cap, schedule, {"data": ROOT / "data/current"}
    )
    payload["meta"]["minimum_working_sources"] = 6
    payload["meta"]["power_prb_clip_percent"] = 100
    for point in payload["exact_events"]:
        if not point["valid"]:
            point["label"] = "首次失效：" + result.reason
    page = """<!doctype html><meta charset="utf-8"><title>区域备电 V2</title>
<style>body{font:16px system-ui;background:#eff4f7;color:#183447;margin:30px}section{background:white;border-radius:12px;padding:20px;margin:16px 0}table{border-collapse:collapse;width:100%}td,th{text-align:right;padding:5px;border-bottom:1px solid #ddd}input{width:100%}b{font-size:23px}</style>
<h1>区域备电优化 · V2 · 仅内部设备</h1><p id="meta"></p><section><b id="stats"></b><input id="slider" type="range" min="0"><select id="events"></select><p id="failure"></p></section>
<section><svg id="grid" viewBox="0 0 620 350" style="width:100%;max-height:350px"></svg></section>
<section><h2>电源剩余电量与功率</h2><table id="powers"></table></section><section><h2>在线基础小区 PRB（容量使用原始值；功耗截断100%）</h2><table id="prb"></table></section>
<script id="evaluationData" type="application/json">PAYLOAD</script><script>
const D=JSON.parse(document.getElementById('evaluationData').textContent),$=id=>document.getElementById(id);
$('meta').textContent=D.grids.length+' Grid / '+D.hardware.length+' RRU / '+D.powers.length+'电源 · '+D.meta.total_initial_traffic_gb.toFixed(6)+' GB · 容量'+(D.meta.prb_cap_percent??'无上限')+'% · 时长'+D.meta.duration_min.toFixed(6)+'分钟';
$('slider').max=D.frames.length-1;
D.exact_events.forEach(e=>{const o=document.createElement('option');o.value=e.frame_index;o.textContent=e.minute.toFixed(6)+'分 '+e.label;$('events').appendChild(o)});
let index=0;function setTime(i){index=+i;const f=D.frames[index],flow=D.flows[f.flow];$('slider').value=index;
$('stats').textContent=f.t.toFixed(6)+' 分钟 · 覆盖 '+f.good+'/'+D.grids.length+' · 工作电源 '+f.working+' · 已承载 '+(f.total-f.suspended).toFixed(6)+' GB · 未承载 '+f.suspended.toFixed(6)+' GB · 总需求 '+f.total.toFixed(6)+' GB';
$('failure').textContent=f.alive?'连续有效':'首次失效：'+f.reason;
$('powers').innerHTML='<tr><th>电源</th><th>kWh</th><th>kW</th></tr>'+D.powers.map((p,i)=>'<tr><td>'+p+'</td><td>'+f.energy[i].toFixed(6)+'</td><td>'+f.rates[i].toFixed(6)+'</td></tr>').join('');
$('prb').innerHTML='<tr><th>小区</th><th>GB</th><th>原始PRB%</th><th>功耗PRB%</th></tr>'+D.cells.map((c,i)=>{if(!flow.active[i])return '';const v=Math.max(0,D.cell_prb_slope[i]*flow.traffic[i]+D.cell_prb_intercept[i]);return '<tr><td>'+c+'</td><td>'+flow.traffic[i].toFixed(4)+'</td><td>'+v.toFixed(3)+'</td><td>'+Math.min(100,v).toFixed(3)+'</td></tr>'}).join('');
$('grid').innerHTML=D.grids.map((g,i)=>'<rect x="'+((i%31)*20)+'" y="'+(Math.floor(i/31)*14)+'" width="18" height="12" fill="'+(flow.coverage[i]==='1'?'#218b75':'#d85750')+'"/>').join('');}
$('slider').oninput=e=>setTime(e.target.value);$('events').onchange=e=>setTime(e.target.value);setTime(0);window.evaluator={data:D,setTime,getState:()=>({index,frame:D.frames[index]})};</script>"""
    Path(out).write_text(
        page.replace(
            "PAYLOAD",
            json.dumps(payload, ensure_ascii=False, separators=(",", ":")).replace(
                "</", "<\\/"
            ),
        ),
        encoding="utf8",
    )
    Path(out).with_suffix(".audit.json").write_text(
        json.dumps(
            dict(
                version="V2",
                duration_min=result.duration_h * 60,
                frames=len(payload["frames"]),
                events=len(payload["exact_events"]),
                scope=payload["meta"]["scope"],
            ),
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf8",
    )
    return payload
