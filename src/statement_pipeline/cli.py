"""CLI entry point (public snapshot — core commands only)."""

from __future__ import annotations

import argparse
import json
import sys
from datetime import date
from pathlib import Path

from statement_pipeline.av_snapshot.import_xlsx import import_snapshot_from_dir
from statement_pipeline.av_snapshot.storage import (
    load_snapshot,
    save_snapshot,
    snapshot_root,
    snapshot_status_lines,
)
from statement_pipeline.cache.statement_cache import DEFAULT_CACHE_DIR
from statement_pipeline.clients.loader import load_client_config
from statement_pipeline.export import execute_export, format_export_summary
from statement_pipeline.models import RunStatus, Statement
from statement_pipeline.pipeline.run import run_client_pipeline
from statement_pipeline.runs import DEFAULT_RUNS_DIR, execute_validation_run, format_run_summary
from statement_pipeline.templates.import_sample import import_sample
from statement_pipeline.templates.registry import (
    DEFAULT_TEMPLATES_DIR,
    TemplateNotPublishedError,
    publish_template,
)


def _load_statement(path: Path) -> Statement:
    raw = json.loads(path.read_text(encoding="utf-8"))
    return Statement.model_validate(raw)


def cmd_validate(args: argparse.Namespace) -> int:
    path = Path(args.statement_json)
    if not path.is_file():
        print(f"error: file not found: {path}", file=sys.stderr)
        return 2
    statement = _load_statement(path)
    runs_dir = Path(args.runs_dir) if args.runs_dir else DEFAULT_RUNS_DIR
    run = execute_validation_run(
        statement,
        runs_dir=runs_dir,
        idempotent=not args.no_idempotent,
    )
    print(format_run_summary(run))
    if run.status.value == "needs_review":
        return 1
    return 0


def cmd_export(args: argparse.Namespace) -> int:
    path = Path(args.statement_json)
    if not path.is_file():
        print(f"error: file not found: {path}", file=sys.stderr)
        return 2
    out_path = Path(args.out)
    statement = _load_statement(path)
    runs_dir = Path(args.runs_dir) if args.runs_dir else DEFAULT_RUNS_DIR
    templates_dir = Path(args.templates_dir) if args.templates_dir else DEFAULT_TEMPLATES_DIR
    try:
        run = execute_export(
            statement,
            template_id=args.template,
            template_version=args.version,
            out_path=out_path,
            templates_dir=templates_dir,
            runs_dir=runs_dir,
            allow_draft=args.allow_draft,
        )
    except TemplateNotPublishedError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except Exception as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    print(format_export_summary(run))
    if run.status == RunStatus.FAILED:
        return 2
    if run.status.value == "needs_review":
        return 1
    return 0


def cmd_template_import(args: argparse.Namespace) -> int:
    sample = Path(args.sample_path)
    if not sample.is_file():
        print(f"error: file not found: {sample}", file=sys.stderr)
        return 2
    templates_dir = Path(args.templates_dir) if args.templates_dir else DEFAULT_TEMPLATES_DIR
    try:
        out = import_sample(
            sample,
            pack=args.pack,
            template_id=args.template_id,
            version=args.version,
            templates_dir=templates_dir,
        )
    except Exception as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    print(f"Wrote draft template to {out}")
    return 0


def cmd_template_publish(args: argparse.Namespace) -> int:
    templates_dir = Path(args.templates_dir) if args.templates_dir else DEFAULT_TEMPLATES_DIR
    try:
        path = publish_template(
            args.template_id,
            args.version,
            approved_by=args.approved_by,
            templates_dir=templates_dir,
        )
    except Exception as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    print(f"  Updated: {path}")
    return 0


def cmd_run(args: argparse.Namespace) -> int:
    repo_root = Path(args.repo_root) if args.repo_root else Path.cwd()
    input_dir = Path(args.input)
    out_dir = Path(args.out) if args.out else (repo_root / "runs" / args.client / "av_exports")
    cache_dir = Path(args.cache_dir) if args.cache_dir else None
    try:
        result = run_client_pipeline(
            args.client,
            input_dir,
            out_dir,
            repo_root=repo_root,
            cache_dir=cache_dir,
            use_cache=not args.no_cache,
            golden_dir=None,
        )
    except FileNotFoundError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    print(f"Client run complete in {result.elapsed_seconds:.2f}s")
    print(f"  Output directory: {result.out_dir}")
    for slug, path in sorted(result.outputs.items()):
        print(f"  {slug}: {path.name} ({result.row_counts.get(slug, 0)} rows)")
    if result.review_path:
        print(f"  Review: {result.review_path}")
    if result.errors:
        print(f"  Errors: {len(result.errors)} (see review.md)")
        return 1 if not result.outputs else 0
    return 0


def cmd_av_snapshot_import(args: argparse.Namespace) -> int:
    repo_root = Path(args.repo_root) if args.repo_root else Path.cwd()
    source = Path(args.dir)
    snap_date = args.date
    if not snap_date and len(source.name) == 10 and source.name[4] == "-":
        snap_date = source.name
    if not snap_date:
        snap_date = date.today().isoformat()
    client = load_client_config(args.client, repo_root=repo_root)
    dest = snapshot_root(args.client, repo_root) / snap_date
    try:
        snapshot = import_snapshot_from_dir(
            args.client,
            source,
            dest,
            snapshot_date=snap_date,
            av_settings=client.av_snapshot,
        )
        path = save_snapshot(snapshot, repo_root)
    except Exception as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    print(f"Imported AV snapshot to {dest}")
    print(f"Wrote {path} ({len(snapshot.transactions)} transactions)")
    for line in snapshot_status_lines(snapshot):
        print(line)
    return 0


def cmd_av_snapshot_status(args: argparse.Namespace) -> int:
    repo_root = Path(args.repo_root) if args.repo_root else Path.cwd()
    snapshot = load_snapshot(args.client, repo_root, args.date)
    if snapshot is None:
        print(f"no snapshot for client {args.client}", file=sys.stderr)
        return 2
    for line in snapshot_status_lines(snapshot):
        print(line)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="statement-pipeline")
    sub = parser.add_subparsers(dest="command", required=True)

    p_val = sub.add_parser("validate", help="Validate a canonical statement JSON file")
    p_val.add_argument("statement_json", help="Path to statement JSON")
    p_val.add_argument("--runs-dir", default=None, help=f"Run records (default: {DEFAULT_RUNS_DIR})")
    p_val.add_argument("--no-idempotent", action="store_true")
    p_val.set_defaults(func=cmd_validate)

    p_run = sub.add_parser("run", help="Extract PDFs and write AV exports + review")
    p_run.add_argument("--client", required=True, help="Client id (e.g. generic, demo_client)")
    p_run.add_argument("--input", required=True, help="Directory of statement PDFs")
    p_run.add_argument("--out", default=None, help="Output directory")
    p_run.add_argument("--repo-root", default=None)
    p_run.add_argument("--cache-dir", default=None, help=f"Default: {DEFAULT_CACHE_DIR}")
    p_run.add_argument("--no-cache", action="store_true")
    p_run.set_defaults(func=cmd_run)

    p_exp = sub.add_parser("export", help="Validate and export a statement to CSV/XLSX")
    p_exp.add_argument("statement_json")
    p_exp.add_argument("--template", required=True)
    p_exp.add_argument("--version", default=None)
    p_exp.add_argument("--out", required=True)
    p_exp.add_argument("--allow-draft", action="store_true")
    p_exp.add_argument("--runs-dir", default=None)
    p_exp.add_argument("--templates-dir", default=None)
    p_exp.set_defaults(func=cmd_export)

    p_tpl = sub.add_parser("template", help="Template registry commands")
    tpl_sub = p_tpl.add_subparsers(dest="template_command", required=True)
    p_imp = tpl_sub.add_parser("import", help="Import sample spreadsheet as draft YAML")
    p_imp.add_argument("sample_path")
    p_imp.add_argument("--pack", required=True)
    p_imp.add_argument("--id", dest="template_id", required=True)
    p_imp.add_argument("--version", default="1.0.0")
    p_imp.add_argument("--templates-dir", default=None)
    p_imp.set_defaults(func=cmd_template_import)
    p_pub = tpl_sub.add_parser("publish", help="Publish a template version")
    p_pub.add_argument("template_id")
    p_pub.add_argument("--version", required=True)
    p_pub.add_argument("--approved-by", required=True)
    p_pub.add_argument("--templates-dir", default=None)
    p_pub.set_defaults(func=cmd_template_publish)

    p_av = sub.add_parser("av-snapshot", help="AV transaction-list snapshots")
    av_sub = p_av.add_subparsers(dest="av_snapshot_command", required=True)
    p_av_imp = av_sub.add_parser("import", help="Import xlsx exports into client reference")
    p_av_imp.add_argument("--client", default="demo_client")
    p_av_imp.add_argument("--dir", required=True)
    p_av_imp.add_argument("--date", default=None)
    p_av_imp.add_argument("--repo-root", default=None)
    p_av_imp.set_defaults(func=cmd_av_snapshot_import)
    p_av_st = av_sub.add_parser("status", help="Show snapshot summary")
    p_av_st.add_argument("--client", default="demo_client")
    p_av_st.add_argument("--date", default=None)
    p_av_st.add_argument("--repo-root", default=None)
    p_av_st.set_defaults(func=cmd_av_snapshot_status)

    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())