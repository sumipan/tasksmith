"""Section classification and configuration (deterministic)."""

from __future__ import annotations

import re
from dataclasses import dataclass

from tasksmith.model import Violation

__all__ = [
    "ALLOWED_KEYS",
    "ALLOWED_TOP_LEVEL_KEYS",
    "SectionDef",
    "SectionsConfig",
    "classify_section",
    "sections_config_from_mapping",
]

ALLOWED_TOP_LEVEL_KEYS = frozenset({"version", "project_gid", "sections"})
ALLOWED_KEYS = frozenset({"id", "gid", "name", "default", "keywords", "patterns", "description"})


@dataclass(frozen=True)
class SectionDef:
    id: str
    gid: str
    name: str
    default: bool
    keywords: tuple[str, ...]
    patterns: tuple[re.Pattern[str], ...]
    description: str


@dataclass(frozen=True)
class SectionsConfig:
    version: int
    project_gid: str
    sections: tuple[SectionDef, ...]

    def by_id(self, section_id: str) -> SectionDef | None:
        for s in self.sections:
            if s.id == section_id:
                return s
        return None

    def default_section(self) -> SectionDef | None:
        for s in self.sections:
            if s.default:
                return s
        return None

    def normalize_id(self, value: str) -> str | None:
        """Normalize a section name to an id. Return the id unchanged when it already matches."""
        v = value.strip()
        for s in self.sections:
            if s.id == v:
                return s.id
            if s.name == v:
                return s.id
        return None

    def non_default_section_names(self) -> list[str]:
        return [s.name for s in self.sections if not s.default]


def sections_config_from_mapping(raw: object) -> tuple[SectionsConfig | None, list[Violation]]:
    """Build a ``SectionsConfig`` from a parsed mapping (e.g. YAML or JSON loaded by the host)."""
    violations: list[Violation] = []

    if not isinstance(raw, dict):
        violations.append(Violation(rule_id="sections.load_error", message="Root must be a mapping"))
        return None, violations

    unknown_top = set(raw) - ALLOWED_TOP_LEVEL_KEYS
    if unknown_top:
        violations.append(
            Violation(
                rule_id="sections.unknown_key",
                message=f"unknown top-level keys: {', '.join(sorted(str(k) for k in unknown_top))}",
            )
        )

    version = raw.get("version")
    if "version" in raw and (not isinstance(version, int) or isinstance(version, bool)):
        violations.append(
            Violation(
                rule_id="sections.type_error",
                message=f"version must be an integer, got {type(version).__name__}",
            )
        )
    project_gid = raw.get("project_gid", "")
    if "project_gid" in raw and not isinstance(project_gid, str):
        violations.append(
            Violation(
                rule_id="sections.type_error",
                message=f"project_gid must be a string, got {type(project_gid).__name__}",
            )
        )
        project_gid = ""
    rows = raw.get("sections")
    if not isinstance(rows, list):
        violations.append(Violation(rule_id="sections.load_error", message="sections must be a list"))
        return None, violations

    seen_gids: set[str] = set()
    default_count = 0
    section_defs: list[SectionDef] = []

    for idx, row in enumerate(rows):
        if not isinstance(row, dict):
            violations.append(
                Violation(rule_id="sections.load_error", message=f"sections[{idx}] must be a mapping")
            )
            continue

        unknown = set(row.keys()) - ALLOWED_KEYS
        if unknown:
            violations.append(
                Violation(
                    rule_id="sections.unknown_key",
                    message=f"sections[{idx}] has unknown keys: {', '.join(sorted(unknown))}",
                )
            )
            continue

        sid = row.get("id", "")
        kws_raw = row.get("keywords", [])
        pats_raw = row.get("patterns", [])

        def _type_violation(msg: str) -> None:
            violations.append(
                Violation(rule_id="sections.type_error", message=f"sections[{idx}] ({sid}) {msg}")
            )

        type_error = False
        for field_name, expected in (("id", str), ("gid", str), ("name", str), ("default", bool)):
            if field_name in row and not isinstance(row[field_name], expected):
                label = "a string" if expected is str else "a bool"
                _type_violation(
                    f"{field_name} must be {label}, got {type(row[field_name]).__name__}"
                )
                type_error = True
        if "keywords" in row:
            if not isinstance(kws_raw, list):
                _type_violation(f"keywords must be a list, got {type(kws_raw).__name__}")
                type_error = True
            else:
                for item in kws_raw:
                    if not isinstance(item, str):
                        _type_violation(
                            "keywords must be a list of strings, "
                            f"got item of type {type(item).__name__}"
                        )
                        type_error = True
                        break
        if "patterns" in row and not isinstance(pats_raw, list):
            _type_violation(f"patterns must be a list, got {type(pats_raw).__name__}")
            type_error = True
        if type_error:
            continue

        gid = row.get("gid", "").strip()
        name = row.get("name", "").strip()
        is_default = row.get("default", False)
        description = str(row.get("description", "")).strip()

        if gid and gid in seen_gids:
            violations.append(
                Violation(
                    rule_id="sections.gid_duplicate",
                    message=f"duplicate gid {gid!r} (sections[{idx}])",
                )
            )
            continue
        if gid:
            seen_gids.add(gid)

        if is_default:
            default_count += 1

        keywords = tuple(str(k).strip() for k in kws_raw if str(k).strip())
        if not keywords and not pats_raw:
            if not is_default:
                violations.append(
                    Violation(
                        rule_id="sections.keywords_empty",
                        message=f"sections[{idx}] ({sid!r}) has empty keywords and patterns",
                    )
                )

        compiled: list[re.Pattern[str]] = []
        pattern_error = False
        for p in pats_raw:
            try:
                compiled.append(re.compile(str(p)))
            except re.error as exc:
                violations.append(
                    Violation(
                        rule_id="sections.pattern_invalid",
                        message=f"sections[{idx}] ({sid!r}) has invalid pattern {p!r}: {exc}",
                    )
                )
                pattern_error = True
        if pattern_error:
            continue

        section_defs.append(
            SectionDef(
                id=str(sid).strip(),
                gid=gid,
                name=name,
                default=is_default,
                keywords=keywords,
                patterns=tuple(compiled),
                description=description,
            )
        )

    if default_count == 0:
        violations.append(
            Violation(rule_id="sections.default_missing", message="No section has default: true")
        )
    elif default_count > 1:
        violations.append(
            Violation(
                rule_id="sections.default_multiple",
                message=f"{default_count} sections have default: true (only one allowed)",
            )
        )

    config = SectionsConfig(
        version=version if isinstance(version, int) and not isinstance(version, bool) else 1,
        project_gid=str(project_gid).strip(),
        sections=tuple(section_defs),
    )
    return config, violations


def classify_section(
    name: str,
    objective: str,
    *,
    explicit: str | None = None,
    parent_section: str | None = None,
    config: SectionsConfig,
) -> str | None:
    """Return a section id deterministically, or ``None`` when no rule matches."""
    if explicit is not None:
        normalized = config.normalize_id(explicit)
        if normalized is None:
            return None
        return normalized

    if parent_section is not None:
        normalized = config.normalize_id(parent_section)
        if normalized is not None:
            return normalized

    text = f"{name} {objective}".lower()
    matched: list[str] = []

    for sec in config.sections:
        if sec.default:
            continue
        hit = False
        for kw in sec.keywords:
            if kw.lower() in text:
                hit = True
                break
        if not hit:
            for pat in sec.patterns:
                if pat.search(text):
                    hit = True
                    break
        if hit:
            matched.append(sec.id)

    if len(matched) == 1:
        return matched[0]

    return None
