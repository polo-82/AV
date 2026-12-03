"""Local-only FastAPI upload UI for statement-app."""

from __future__ import annotations

import os
import uuid
from pathlib import Path

from fastapi import FastAPI, File, Form, UploadFile
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from statement_pipeline.app.run import run_statement
from statement_pipeline.app.run_tax_lot import run_tax_lot
from statement_pipeline.app.types import StatementRunRequest, TaxLotRunRequest

HOST = "127.0.0.1"
PORT = int(os.environ.get("STATEMENT_APP_PORT", "8765"))
STATEMENT_RUNS: dict[str, object] = {}
TAX_LOT_RUNS: dict[str, object] = {}

app = FastAPI(title="Statement App", docs_url=None, redoc_url=None)

_NAV = """<nav style="margin-bottom:1.25rem">
  <a href="/">Statement (PDF)</a> · <a href="/tax-lot">Tax-lot master (Excel)</a>
</nav>"""

_STYLE = """
  body { font-family: system-ui, sans-serif; max-width: 640px; margin: 2rem auto; padding: 0 1rem; }
  label { display: block; margin-top: 1rem; }
  button { margin-top: 1.25rem; padding: 0.5rem 1rem; }
  .hint { color: #444; font-size: 0.95rem; }
"""

_STATEMENT_UPLOAD_HTML = f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8"/>
  <title>Statement pipeline — local upload</title>
  <style>{_STYLE}</style>
</head>
<body>
  {_NAV}
  <h1>Statement upload</h1>
  <p class="hint">Runs locally only. Data stays on this machine (Tesseract OCR when needed).</p>
  <form action="/run" method="post" enctype="multipart/form-data">
    <label>Statement file (PDF)
      <input type="file" name="file" accept=".pdf,.PDF" required />
    </label>
    <label>Client config (optional, e.g. <code>demo_client</code>)
      <input type="text" name="client_id" placeholder="demo_client" />
    </label>
    <button type="submit">Run pipeline</button>
  </form>
</body>
</html>"""

_TAX_LOT_UPLOAD_HTML = f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8"/>
  <title>Tax-lot master — Excel upload</title>
  <style>{_STYLE}</style>
</head>
<body>
  {_NAV}
  <h1>Tax-lot master</h1>
  <p class="hint">Upload a custodian holdings / tax-lot <strong>Excel</strong> export. Output is
  <code>tax_lot_master.xlsx</code> plus a Tie-Out sheet (residuals are never plugged).</p>
  <form action="/tax-lot/run" method="post" enctype="multipart/form-data">
    <label>Tax-lot file (Excel)
      <input type="file" name="file" accept=".xlsx,.xlsm,.xls" required />
    </label>
    <button type="submit">Build tax-lot master</button>
  </form>
</body>
</html>"""


def _statement_results_html(run_id: str, result) -> str:
    runs_root = result.output_dir.parent
    links = []
    for name, path in sorted(result.artifacts.items()):
        if path.is_file():
            rel = path.relative_to(runs_root)
            href = f"/files/{rel.as_posix()}"
            links.append(f'<li><strong>{name}</strong>: <a href="{href}">{path.name}</a></li>')
    info_msgs = getattr(result, "info", []) or []
    notes = "<ul>" + "".join(f"<li>{i}</li>" for i in info_msgs) + "</ul>"
    warn = "<ul>" + "".join(f"<li>{w}</li>" for w in result.warnings) + "</ul>"
    err = "<ul>" + "".join(f"<li>{e}</li>" for e in result.errors) + "</ul>"
    zip_link = ""
    if result.zip_path and result.zip_path.is_file():
        rel = result.zip_path.relative_to(runs_root)
        zip_link = f'<p><a href="/files/{rel.as_posix()}">Download outputs.zip</a></p>'
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"/><title>Statement results</title>
<style>body {{ font-family: system-ui; max-width: 720px; margin: 2rem auto; }}</style></head>
<body>
{_NAV}
<h1>Statement run {run_id}</h1>
<p>Status: <strong>{result.status}</strong> ({result.elapsed_seconds:.1f}s)</p>
<h2>Info</h2>{notes if info_msgs else "<p>None</p>"}
<h2>Artifacts</h2><ul>{"".join(links)}</ul>
{zip_link}
<h2>Warnings</h2>{warn if result.warnings else "<p>None</p>"}
<h2>Errors</h2>{err if result.errors else "<p>None</p>"}
</body></html>"""


def _tax_lot_results_html(run_id: str, result) -> str:
    runs_root = result.output_dir.parent.parent
    links = []
    for name, path in sorted(result.artifacts.items()):
        if path.is_file():
            rel = path.relative_to(runs_root)
            href = f"/files/{rel.as_posix()}"
            links.append(f'<li><strong>{name}</strong>: <a href="{href}">{path.name}</a></li>')
    tie = ""
    if result.tie_out:
        tie = (
            f"<p>Lot MV sum: <strong>{result.tie_out.lots_market_value_sum}</strong>; "
            f"source reported: <strong>{result.tie_out.source_reported_total_mv}</strong>; "
            f"residual: <strong>{result.tie_out.residual}</strong></p>"
        )
    zip_link = ""
    if result.zip_path and result.zip_path.is_file():
        rel = result.zip_path.relative_to(runs_root)
        zip_link = f'<p><a href="/files/{rel.as_posix()}">Download tax_lot_outputs.zip</a></p>'
    warn = "<ul>" + "".join(f"<li>{w}</li>" for w in result.warnings) + "</ul>"
    err = "<ul>" + "".join(f"<li>{e}</li>" for e in result.errors) + "</ul>"
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"/><title>Tax-lot results</title>
<style>body {{ font-family: system-ui; max-width: 720px; margin: 2rem auto; }}</style></head>
<body>
{_NAV}
<h1>Tax-lot run {run_id}</h1>
<p>Status: <strong>{result.status}</strong> ({result.elapsed_seconds:.1f}s)</p>
{tie}
<h2>Artifacts</h2><ul>{"".join(links)}</ul>
{zip_link}
<h2>Warnings</h2>{warn if result.warnings else "<p>None</p>"}
<h2>Errors</h2>{err if result.errors else "<p>None</p>"}
</body></html>"""


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[3]


@app.get("/", response_class=HTMLResponse)
def index() -> str:
    return _STATEMENT_UPLOAD_HTML


@app.get("/tax-lot", response_class=HTMLResponse)
def tax_lot_index() -> str:
    return _TAX_LOT_UPLOAD_HTML


@app.post("/run")
async def run_upload(
    file: UploadFile = File(...),
    client_id: str = Form(""),
) -> RedirectResponse:
    repo = _repo_root()
    run_id = uuid.uuid4().hex[:12]
    staging = repo / ".statement_app_runs" / "_upload" / run_id
    staging.mkdir(parents=True, exist_ok=True)
    dest = staging / (file.filename or "statement.pdf")
    dest.write_bytes(await file.read())
    req = StatementRunRequest(
        path=dest,
        client_id=client_id.strip() or None,
        repo_root=repo,
        run_dir=repo / ".statement_app_runs",
    )
    result = run_statement(req)
    actual_id = result.output_dir.name
    STATEMENT_RUNS[actual_id] = result
    return RedirectResponse(url=f"/results/{actual_id}", status_code=303)


@app.post("/tax-lot/run")
async def run_tax_lot_upload(file: UploadFile = File(...)) -> RedirectResponse:
    repo = _repo_root()
    run_id = uuid.uuid4().hex[:12]
    staging = repo / ".statement_app_runs" / "tax_lot" / "_upload" / run_id
    staging.mkdir(parents=True, exist_ok=True)
    dest = staging / (file.filename or "tax_lots.xlsx")
    dest.write_bytes(await file.read())
    req = TaxLotRunRequest(
        path=dest,
        repo_root=repo,
        run_dir=repo / ".statement_app_runs" / "tax_lot",
    )
    result = run_tax_lot(req)
    actual_id = result.output_dir.name
    TAX_LOT_RUNS[actual_id] = result
    return RedirectResponse(url=f"/tax-lot/results/{actual_id}", status_code=303)


@app.get("/results/{run_id}", response_class=HTMLResponse)
def statement_results(run_id: str) -> HTMLResponse:
    result = STATEMENT_RUNS.get(run_id)
    if result is None:
        return HTMLResponse("<p>Unknown run</p>", status_code=404)
    return HTMLResponse(_statement_results_html(run_id, result))


@app.get("/tax-lot/results/{run_id}", response_class=HTMLResponse)
def tax_lot_results(run_id: str) -> HTMLResponse:
    result = TAX_LOT_RUNS.get(run_id)
    if result is None:
        return HTMLResponse("<p>Unknown run</p>", status_code=404)
    return HTMLResponse(_tax_lot_results_html(run_id, result))


def _mount_files() -> None:
    repo = _repo_root()
    runs = repo / ".statement_app_runs"
    runs.mkdir(parents=True, exist_ok=True)
    app.mount("/files", StaticFiles(directory=runs), name="files")


_mount_files()


def main() -> None:
    import uvicorn

    uvicorn.run(
        "statement_pipeline.app.web:app",
        host=HOST,
        port=PORT,
        reload=False,
        log_level="info",
    )


if __name__ == "__main__":
    main()