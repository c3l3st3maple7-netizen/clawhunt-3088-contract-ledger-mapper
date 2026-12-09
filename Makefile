PYTHON ?= python3
DATABASE_URL ?= postgresql+psycopg://postgres:poc_local_pw@127.0.0.1:55655/qa_3088
AS_OF ?= 2026-12-09

.PHONY: install sample check migrate gate clean

install:
	$(PYTHON) -m pip install -r requirements-dev.txt

# Offline reproduction: no database, no network, no clock.
sample:
	sha256sum -c SHA256SUMS
	CONTRACT_LEDGER_AS_OF=$(AS_OF) $(PYTHON) -m crm.importers.contract_ledger samples/contract_ledger_40.csv \
		--companies samples/companies.csv --staff samples/staff.csv --as-of $(AS_OF) --out build/sample.json
	cmp build/sample.json samples/expected_result.json && echo "sample.json == expected_result.json"

check:
	$(PYTHON) -m ruff check --force-exclude crm tests
	$(PYTHON) -m mypy crm tests

migrate:
	DATABASE_URL=$(DATABASE_URL) $(PYTHON) -m alembic upgrade head
	DATABASE_URL=$(DATABASE_URL) $(PYTHON) -m alembic check

# Full gate: starts PostgreSQL 16, migrates an empty schema, lint, types, tests.
gate:
	DATABASE_URL=$(DATABASE_URL) CONTRACT_LEDGER_AS_OF=$(AS_OF) sh scripts/test.sh

clean:
	rm -rf build .pytest_cache .mypy_cache .ruff_cache
