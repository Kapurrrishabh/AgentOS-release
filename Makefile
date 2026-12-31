PYTHON := .venv/bin/python

.PHONY: test lint docs doctor cli wheel release

test:
	cd backend && $(PYTHON) -m pytest -q

lint:
	cd backend && $(PYTHON) -m ruff check app

docs:
	cd backend && $(PYTHON) ../scripts/generate_cli_docs.py
	cd backend && $(PYTHON) ../scripts/generate_settings_docs.py

doctor:
	cd backend && $(PYTHON) -m app doctor

cli:
	cd backend && $(PYTHON) -m app --help

# The same source always gives the same file. `make release` also runs all checks.
wheel:
	cd backend && $(PYTHON) ../scripts/release.py --build-only

release:
	cd backend && $(PYTHON) ../scripts/release.py --check all $(if $(PREVIOUS),--previous $(PREVIOUS))
