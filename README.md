# statement-pipeline (public snapshot)

Template-agnostic validation and mapping core plus a **local statement app** (PDF → AV import workbooks) and **tax-lot Excel registry** (custodian layouts → AV tax lot master).

This repository contains **no client statements, golden PDFs, or AV snapshot exports**. Configure your own client under `clients/` (see `clients/generic/` and `clients/demo_client/`).

## Quick start

```bash
uv sync
uv run pytest -q -m "not slow"
uv run statement-app
```

## Documentation

- [docs/HANDOVER.md](docs/HANDOVER.md) — one-page operator handover
- [docs/GUIDE.md](docs/GUIDE.md) — orientation for this public tree
- [docs/app_design.md](docs/app_design.md) — statement vs tax-lot flows

## License

Use and adapt under your own terms; upstream is a private development repository.
