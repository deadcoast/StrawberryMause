UV ?= uv

.PHONY: sync lint test build capture validate playback examples pacer

sync:
	$(UV) sync --locked

lint:
	$(UV) run --no-sync ruff check src scripts tests

test:
	$(UV) run --no-sync pytest

build:
	$(UV) build
	npm run build

capture:
	$(UV) run --no-sync python scripts/capture_pipeline.py --capture real --out out.maus.json

validate:
	$(UV) run --no-sync python scripts/maus_validate.py out.maus.json

playback:
	$(UV) run --no-sync python scripts/maus_playback.py out.maus.json

examples:
	$(UV) run --no-sync python scripts/capture_pipeline.py --capture stub --out examples/out.maus.json

pacer:
	$(UV) run --no-sync python scripts/pacer.py validate
