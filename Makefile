# yard-twin — one-command entry points
ifeq ($(OS),Windows_NT)
PY ?= .venv/Scripts/python.exe
else
PY ?= .venv/bin/python
endif
.PHONY: setup phase1 discover qa annotate assemble reset-drafts clean-cache run build yard synth sim compare capacity layouts recon test

setup:            ## create venv + install pinned deps
	python3.11 -m venv .venv && .venv/bin/pip install -q --upgrade pip && .venv/bin/pip install -q -r requirements.txt

phase1: discover qa   ## full site discovery + QA images/report

discover:         ## imagery -> detection -> zones (box growth) -> slots/lanes -> data/yard_annotations.geojson
	$(PY) -m site_survey.discover

qa:               ## QA images + data/qa/site_report.json
	$(PY) -m site_survey.qa

annotate:         ## annotation editor at http://127.0.0.1:8010
	$(PY) -m annotator.server

assemble:         ## rebuild yard_annotations.geojson from drafts, keeping your edits
	$(PY) -m site_survey.assemble

reset-drafts:     ## DISCARD all edits and rebuild annotations from drafts
	$(PY) -m site_survey.assemble --force

clean-cache:      ## remove cached detections (tiles are kept)
	rm -rf data/detections/cache

run:              ## everything: API + live sim + 2D map + 3D view (:8020) and annotator (:8010)
	$(PY) run.py --build

build:            ## yard model, synthetic data, 30-day comparison, 3D scene (only what is missing)
	$(PY) -c "import run; run.build()"

yard:             ## lane graph + yard model + validation (data/twin/)
	$(PY) -m twin.yard_model

synth:            ## synthetic demand/stock/trucks (data/synthetic/)
	$(PY) -m sim.generate

compare:          ## 30-day optimised vs baseline -> reports/kpi_comparison.md
	$(PY) -m sim.simulate --compare

layouts:          ## optimised re-striping layouts -> data/layouts/
	$(PY) -m capacity.layout_optimizer

capacity: layouts ## utilisation sweep + reports/capacity.md + config capacity.*
	$(PY) -m capacity.effective

recon:            ## 3D scene -> data/3d/
	$(PY) -m recon.build --level L1

test:
	$(PY) -m pytest -q
