#!/usr/bin/env python3
"""Rebuild table_6_uncontrolled_load.csv from uncontrolled_load_audit.csv."""
import csv
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent
AUDIT = ROOT / "uncontrolled_load_audit.csv"
OUTPUT = ROOT / "table_6_uncontrolled_load.csv"
fixed = defaultdict(float)
rru_cells = defaultdict(int)
carrier_rows = []

with AUDIT.open(encoding="utf-8-sig", newline="") as f:
    for row in csv.DictReader(f):
        kind = row["组件类型"]
        source, rru = row["电源"], row["发射硬件"]
        power = float(row["功耗贡献_kW"])
        if kind in {"uncontrolled_rru_intercept", "uncontrolled_rru_cell"}:
            fixed[(source, rru)] += power
            if kind == "uncontrolled_rru_cell":
                rru_cells[(source, rru)] += 1
        elif kind == "uncontrolled_carrier":
            carrier_rows.append({
                "电源": source, "发射硬件": rru, "组件类型": kind,
                "小区编号": row["小区编号"], "工作功耗_kW": f"{power:.12f}",
                "备注": "由逐项审计重建；父 RRU 工作时计入，休眠/载波关断时不计",
            })
        else:
            raise ValueError(f"Unknown audit component type: {kind}")

rows = []
for (source, rru), power in sorted(fixed.items()):
    rows.append({
        "电源": source, "发射硬件": rru, "组件类型": "uncontrolled_rru",
        "小区编号": "", "工作功耗_kW": f"{power:.12f}",
        "备注": f"由逐项审计重建；整台 RRU 固定工作，截距只计一次；小区数={rru_cells[(source, rru)]}",
    })
rows.extend(carrier_rows)
rows.sort(key=lambda r: (r["电源"], r["发射硬件"], r["组件类型"], r["小区编号"]))
with OUTPUT.open("w", encoding="utf-8-sig", newline="") as f:
    writer = csv.DictWriter(f, fieldnames=["电源", "发射硬件", "组件类型", "小区编号", "工作功耗_kW", "备注"])
    writer.writeheader()
    writer.writerows(rows)
print(f"Wrote {len(rows)} overlay rows to {OUTPUT}")
