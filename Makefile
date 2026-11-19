.PHONY: check test coverage

check:
	uv run ruff check kvmd_mcp tests
	uv run mypy --strict kvmd_mcp

test:
	uv run pytest -q

coverage:
	uv run pytest --cov=kvmd_mcp --cov-report=term-missing --cov-fail-under=85 -v
