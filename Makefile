.PHONY: check test

check:
	uv run ruff check kvmd_mcp tests
	uv run mypy --strict kvmd_mcp

test:
	uv run pytest -q
