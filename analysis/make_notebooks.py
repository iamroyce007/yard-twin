"""Builds and executes analysis/yard_analysis.ipynb and analysis/accuracy_and_capacity.ipynb.

  python analysis/make_notebooks.py
"""
from pathlib import Path

import nbformat as nbf
from nbconvert.preprocessors import ExecutePreprocessor

HERE = Path(__file__).resolve().parent
SETUP = """import json, sys, os
from pathlib import Path
ROOT = Path.cwd().parent if Path.cwd().name == 'analysis' else Path.cwd()
sys.path.insert(0, str(ROOT)); os.chdir(ROOT)
import numpy as np, pandas as pd, matplotlib.pyplot as plt
pd.set_option('display.width', 160)
DATA = ROOT / 'data'"""

YARD = [
    ("md", "# Yard analysis\nLayout, graph, synthetic demand and the 30-day optimised vs baseline simulation. "
           "Every number here is regenerated from `data/` (run `python run.py --build` first)."),
    ("code", SETUP),
    ("md", "## 1. Layout and graph"),
    ("code", """from twin.yard_model import load
y = load()
r = y.report
print(f"slots {r['slots']:,}, usable {r['reachable']:,}, overlap-dropped {r['overlap_dropped']}, unreachable {len(r['unreachable'])}")
print('graph', {k: r['graph'][k] for k in list(r['graph'])[:6]})
pd.DataFrame(r['capacity']['by_zone']).T.sort_values('total', ascending=False).head(12)"""),
    ("code", """fig, ax = plt.subplots(1, 2, figsize=(13, 4.5))
xy = y.slot_xy; d = y.dist_to_obl_m
sc = ax[0].scatter(xy[:, 0], xy[:, 1], c=np.where(np.isfinite(d), d, np.nan), s=1, cmap='viridis'); plt.colorbar(sc, ax=ax[0], label='drive distance to nearest OBL bay (m)')
ax[0].set_title('Slots by distance to OBL'); ax[0].set_aspect('equal'); ax[0].axis('off')
nb = np.array([len(b) for b in y.blockers])
ax[1].hist(nb, bins=np.arange(0, nb.max() + 2) - .5); ax[1].set_yscale('log'); ax[1].set_title('Slots blocking access (per slot)'); ax[1].set_xlabel('blockers')
plt.tight_layout()"""),
    ("md", "## 2. Synthetic data"),
    ("code", """from sim.generate import read
meta = json.loads((DATA / 'synthetic' / 'meta.json').read_text())
print(json.dumps(meta['counts']), '| mean dwell', meta['mean_dwell_days'], 'days')
arr = pd.DataFrame(read('arrivals')); arr['day'] = pd.to_datetime(arr.vds_entry_ts).dt.floor('D')
tr = pd.DataFrame(read('trucks')); tr['hour'] = pd.to_datetime(tr.truck_in_ts).dt.hour
fig, ax = plt.subplots(1, 3, figsize=(14, 3.5))
arr.groupby('day').size().plot(ax=ax[0], title='VDS arrivals per day')
tr.groupby('hour').size().plot.bar(ax=ax[1], title='Truck arrivals by hour (30 days)')
arr.body_type.value_counts().plot.pie(ax=ax[2], autopct='%.0f%%', title='Body mix'); ax[2].set_ylabel('')
plt.tight_layout()"""),
    ("md", "## 3. Optimised vs baseline (30 days)\nBaseline = random slot, FIFO pick, first free bay, round-robin drivers. "
           "`baseline_nearest` is the spec's nearest-VIN rule, which breaks FIFO."),
    ("code", """from engines import kpis
K = {n: json.loads((DATA / 'sim' / f'kpis_{n}.json').read_text()) for n in ('optimised', 'baseline', 'baseline_nearest')}
pd.DataFrame(kpis.compare(K['optimised'], K['baseline']))"""),
    ("code", """rec = {n: json.loads((DATA / 'sim' / f'records_{n}.json').read_text()) for n in ('optimised', 'baseline')}
fig, ax = plt.subplots(1, 2, figsize=(13, 4))
for n, c in (('optimised', '#2f6db3'), ('baseline', '#aaaaaa')):
    tat = np.array([(t['t_out'] - t['t_in']) / 60 for t in rec[n]['trucks']])
    ax[0].hist(tat, bins=80, range=(20, 140), alpha=.6, color=c, label=f"{n} (mean {tat.mean():.1f})")
    d = np.array([p['distance_m'] for p in rec[n]['picks']])
    ax[1].hist(d, bins=80, range=(0, 5000), alpha=.6, color=c, label=f"{n} (mean {d.mean():.0f} m)")
ax[0].set_title('Truck turnaround (min)'); ax[1].set_title('Pickup distance per car (m)')
for a in ax: a.legend()
plt.tight_layout()"""),
    ("code", """snap = pd.DataFrame([dict(day=s['t'] / 86400, **{t: o['utilisation'] for t, o in s['occupancy'].items()}) for s in rec['optimised']['snapshots']])
snap.set_index('day').plot(title='Utilisation by slot type (optimised run)', figsize=(8, 3), ylim=(0.5, 1))"""),
    ("md", "## 4. Findings\n- Optimised beats the FIFO baseline on TAT, pickup distance and relocations (table above).\n"
           "- The nearest-VIN baseline is faster but ships younger cars first (FIFO violations, ageing stock).\n"
           "- Picking is the largest share of TAT; bay waiting is small at 3 bays x 4 positions (assumption, see docs/ASSUMPTIONS.md)."),
]

ACC = [
    ("md", "# Accuracy and capacity\nImagery quality, detection, slot confidence and the capacity models. "
           "Ground-truth tiles are sampled but **not yet reviewed**, so detector precision/recall are not reported."),
    ("code", SETUP),
    ("md", "## 1. Imagery sources"),
    ("code", """ic = json.loads((DATA / 'qa' / 'imagery_compare.json').read_text())
pd.DataFrame(ic['rows'])[['source', 'zoom', 'gsd_cm', 'real_test_tiles', 'lap_var', 'hf_energy']].dropna(subset=['lap_var'])"""),
    ("code", """md = json.loads((DATA / 'detections' / 'multidate' / 'summary.json').read_text())
v = pd.DataFrame([dict(date=x['capture_date'], cars=x['cars_in_zones'], residual_m=(x.get('registration') or {}).get('residual_m', 0)) for x in md['versions']]).sort_values('date')
fig, ax = plt.subplots(figsize=(9, 3)); ax.bar(v.date, v.cars); ax.set_title('Cars detected in zones per Wayback date'); plt.xticks(rotation=45)
ax2 = ax.twinx(); ax2.plot(v.date, v.residual_m, 'r.-'); ax2.set_ylabel('registration residual (m)', color='r'); plt.tight_layout(); v"""),
    ("md", "Registration residual ~2 m on older dates (target < 1 m) is the main limit on multi-date evidence; see docs/IMAGERY.md."),
    ("md", "## 2. Slots: confidence"),
    ("code", """sr = json.loads((DATA / 'qa' / 'slot_refine.json').read_text())
print(sr['by_status'])
pz = pd.DataFrame(sr['per_zone']).set_index('zone_id')
pz[['slots', 'confirmed', 'probable', 'unverified']].sort_values('slots', ascending=False).head(15).plot.barh(stacked=True, y=['confirmed', 'probable', 'unverified'], figsize=(8, 5), title='Slot confidence by zone (top 15)')"""),
    ("md", "## 3. Capacity"),
    ("code", """cap = json.loads((DATA / 'capacity' / 'capacity.json').read_text())
pd.Series(cap['summary'])"""),
    ("code", """sw = pd.DataFrame(cap['sweep']).set_index('fill')
ax = sw[['tat_mean', 'tat_p90']].plot(marker='o', figsize=(8, 3.5), title='TAT vs starting fill')
ax.axvline(cap['effective']['fill'], color='g'); sw[['relocations', 'yard_full']]"""),
    ("code", """pd.DataFrame({k: dict(v['all_type'], planned=v['planned_types'], mix=v['demand_mix'], after_access_loss=v['demand_mix_after_access_loss']) for k, v in cap['layout'].items()}).T"""),
    ("code", "pd.Series(cap['throughput'])"),
    ("code", "pd.DataFrame(cap['days_to_full']['scenarios']).T"),
    ("md", "## 4. Targets not met (and why)\n"
           "| Target | Status | Cause |\n|---|---|---|\n"
           "| Car detection F1 >= 0.95 | not measurable yet | ground-truth tiles need human review (data/groundtruth) |\n"
           "| Confirmed + probable slots >= 90 % | ~53 % | 0.58 m GSD; painted lines only visible on few dates; ~2 m cross-date misregistration |\n"
           "| Co-registration < 1 m | ~2 m | single-translation and affine models tried; no tie points of sufficient density |\n"
           "A drone survey (docs/DRONE_SURVEY.md) removes the resolution limit."),
]


def build(path: Path, cells):
    nb = nbf.v4.new_notebook()
    nb.cells = [nbf.v4.new_markdown_cell(s) if k == "md" else nbf.v4.new_code_cell(s) for k, s in cells]
    nb.metadata["kernelspec"] = dict(name="python3", display_name="Python 3", language="python")
    ExecutePreprocessor(timeout=600, kernel_name="python3").preprocess(nb, {"metadata": {"path": str(HERE)}})
    nbf.write(nb, path)
    print("wrote", path)


if __name__ == "__main__":
    build(HERE / "yard_analysis.ipynb", YARD)
    build(HERE / "accuracy_and_capacity.ipynb", ACC)
