"""Load and validate template YAML from the templates directory."""

from __future__ import annotations

from pathlib import Path

import yaml
from pydantic import ValidationError

from statement_pipeline.templates.models import (
    ArithmeticRule,
    ColumnDef,
    ColumnType,
    ConstRule,
    FormatRule,
    LookupRule,
    MappingRule,
    SplitRule,
    TemplateDef,
    TemplateStatus,
    TodoRule,
    WhenRule,
)

DEFAULT_TEMPLATES_DIR = Path("templates")

class TemplateError(Exception):
    """Template load or semantic validation error with a user-facing message."""


class TemplateNotFoundError(TemplateError):
    pass


class TemplateNotPublishedError(TemplateError):
    pass


def _template_roots(templates_dir: Path) -> list[Path]:
    if not templates_dir.is_dir():
        return []
    return [
        p
        for pack in templates_dir.iterdir()
        if pack.is_dir()
        for p in pack.iterdir()
        if p.is_dir()
    ]


def find_template_path(
    template_id: str,
    version: str | None,
    templates_dir: Path | None = None,
) -> Path:
    root = templates_dir or DEFAULT_TEMPLATES_DIR
    matches: list[Path] = []
    for template_dir in _template_roots(root):
        if template_dir.name != template_id:
            continue
        for yaml_file in sorted(template_dir.glob("*.yaml")):
            if version is None or yaml_file.stem == version:
                matches.append(yaml_file)
    if not matches:
        msg = f"template '{template_id}'"
        if version:
            msg += f" version '{version}'"
        msg += " not found"
        raise TemplateNotFoundError(msg)
    if version is not None:
        return matches[0]
    loaded_pairs = [(path, load_template_yaml(path)) for path in matches]
    published = [path for path, defn in loaded_pairs if defn.status == TemplateStatus.PUBLISHED]
    if published:
        return published[-1]
    return matches[-1]


def load_template_yaml(path: Path) -> TemplateDef:
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise TemplateError(f"invalid YAML in {path}: {exc}") from exc
    if not isinstance(raw, dict):
        raise TemplateError(f"template root must be a mapping: {path}")
    try:
        defn = TemplateDef.model_validate(raw)
    except ValidationError as exc:
        raise TemplateError(f"template schema validation failed for {path}:\n{exc}") from exc
    validate_template_semantics(
        defn,
        path,
        allow_todo=defn.status == TemplateStatus.DRAFT,
    )
    if defn.version != path.stem:
        raise TemplateError(
            f"template version field '{defn.version}' does not match file name '{path.stem}'"
        )
    return defn


def _iter_mapping_rules(rule: MappingRule) -> list[MappingRule]:
    found: list[MappingRule] = [rule]
    if isinstance(rule, LookupRule):
        found.extend(_iter_mapping_rules(rule.key))
    elif isinstance(rule, FormatRule):
        for part in rule.parts:
            found.extend(_iter_mapping_rules(part))
    elif isinstance(rule, ArithmeticRule):
        for op in rule.operands:
            found.extend(_iter_mapping_rules(op))
    elif isinstance(rule, WhenRule):
        for cond in rule.conditions:
            found.extend(_iter_mapping_rules(cond.then))
        if rule.default is not None:
            found.extend(_iter_mapping_rules(rule.default))
    elif isinstance(rule, SplitRule):
        found.extend(_iter_mapping_rules(rule.items))
        found.extend(_iter_mapping_rules(rule.row))
    return found


def _walk_lookup_rules(defn: TemplateDef) -> list[LookupRule]:
    lookups: list[LookupRule] = []
    for sheet in defn.sheets:
        for col in sheet.columns:
            for rule in _iter_mapping_rules(col.mapping):
                if isinstance(rule, LookupRule):
                    lookups.append(rule)
    return lookups


def validate_template_semantics(
    defn: TemplateDef,
    path: Path,
    *,
    allow_todo: bool = False,
) -> None:
    del path  # reserved for future path-relative checks
    if not defn.sheets:
        raise TemplateError("template must declare at least one sheet")
    for sheet in defn.sheets:
        if not sheet.columns:
            raise TemplateError(f"sheet '{sheet.name}' has no columns")
        for col in sheet.columns:
            if isinstance(col.mapping, TodoRule) and not allow_todo:
                raise TemplateError(
                    f"column '{col.name}' has TODO mapping (not export-ready): {col.mapping.reason}"
                )
            _validate_column_value_constraints(col)
        for lookup in _walk_lookup_rules(defn):
            if lookup.table not in defn.reference_tables:
                raise TemplateError(f"lookup references unknown table '{lookup.table}'")


def _validate_column_value_constraints(col: ColumnDef) -> None:
    if col.type == ColumnType.ENUM and not col.allowed_values:
        raise TemplateError(f"enum column '{col.name}' must declare allowed_values")
    for rule in _iter_mapping_rules(col.mapping):
        if isinstance(rule, ConstRule) and col.type == ColumnType.ENUM:
            val = str(rule.value)
            if col.allowed_values and val not in col.allowed_values:
                raise TemplateError(
                    f"column '{col.name}' const value '{val}' not in allowed_values"
                )


def load_template(
    template_id: str,
    version: str | None = None,
    *,
    templates_dir: Path | None = None,
    allow_draft: bool = False,
) -> TemplateDef:
    path = find_template_path(template_id, version, templates_dir)
    defn = load_template_yaml(path)
    if defn.status != TemplateStatus.PUBLISHED and not allow_draft:
        raise TemplateNotPublishedError(
            f"template '{defn.id}' version '{defn.version}' has status '{defn.status.value}'; "
            "only published templates may be used (pass --allow-draft to override)"
        )
    return defn


def publish_template(
    template_id: str,
    version: str,
    approved_by: str,
    *,
    templates_dir: Path | None = None,
) -> TemplateDef:
    path = find_template_path(template_id, version, templates_dir)
    defn = load_template_yaml(path)
    if defn.id != template_id:
        raise TemplateError(f"template id mismatch: file has '{defn.id}', expected '{template_id}'")
    from datetime import UTC, datetime

    updated = defn.model_copy(
        update={
            "status": TemplateStatus.PUBLISHED,
            "approved_by": approved_by,
            "approved_at": datetime.now(UTC),
        }
    )
    payload = updated.model_dump(mode="json", exclude_none=True)
    path.write_text(
        yaml.safe_dump(payload, sort_keys=False, allow_unicode=True),
        encoding="utf-8",
    )
    return load_template_yaml(path)