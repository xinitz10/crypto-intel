.PHONY: check lint format typecheck contracts test audit

check: lint typecheck contracts test

lint:
	uv run ruff check .
	uv run ruff format --check .

format:
	uv run ruff format .
	uv run ruff check --fix .

typecheck:
	uv run pyright

contracts:
	uv run lint-imports

test:
	uv run pytest --cov --cov-report=term-missing

audit:
	uv export --frozen --no-hashes --no-emit-project --output-file requirements-audit.txt
	uv run pip-audit --strict -r requirements-audit.txt
