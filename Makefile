.PHONY: materialize-lfs sync test-fast test

materialize-lfs:
	./scripts/materialize-lfs.sh

sync:
	uv sync

test-fast:
	uv run pytest -q

test: materialize-lfs
	uv run pytest -q -m slow