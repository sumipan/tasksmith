"""Language pack: user-facing phrases and vocabulary for the tasksmith core."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from string import Formatter

from tasksmith.errors import InvalidValueError

__all__ = [
    "LanguagePack",
    "SECTION_IDS",
    "language",
    "language_installed",
    "set_language",
    "validate_pack",
]

# Order of the sections in a body (the last one is the control metadata).
SECTION_IDS: tuple[str, ...] = (
    "objective",
    "deliverables",
    "procedure",
    "acceptance",
    "judgments",
    "draft",
    "references",
    "control",
)

_MAPPING_FIELDS = (
    "headings",
    "messages",
    "violations",
    "word_lists",
    "prompts",
)
_STRING_FIELDS = ("original_notes_heading", "meta_tip")


@dataclass(frozen=True)
class LanguagePack:
    headings: Mapping[str, str]
    original_notes_heading: str
    meta_tip: str
    messages: Mapping[str, str]
    violations: Mapping[str, str]
    word_lists: Mapping[str, tuple[str, ...]]
    prompts: Mapping[str, str]


_PACK: LanguagePack | None = None


def _placeholder_roots(value: str) -> set[str]:
    names: set[str] = set()
    for _, field_name, _, _ in Formatter().parse(value):
        if not field_name:
            continue
        root = field_name.split(".", 1)[0].split("[", 1)[0]
        if root:
            names.add(root)
    return names


def _reference_pack() -> LanguagePack:
    from tasksmith.language_en import EN

    return EN


def _example(ref_value: object) -> str:
    if isinstance(ref_value, str):
        text = ref_value
        cut = text.split("\n", 1)[0]
        if len(cut) > 60:
            cut = cut[:60]
        if cut != text:
            return repr(cut) + "..."
        return repr(text)
    if isinstance(ref_value, (list, tuple)):
        return ", ".join(repr(item) for item in ref_value[:2])
    return repr(ref_value)


def _word_list_valid(value: object) -> bool:
    if not isinstance(value, (list, tuple)) or not value:
        return False
    return all(isinstance(item, str) and item != "" for item in value)


def validate_pack(pack: LanguagePack) -> list[str]:
    """Return one diagnostic line per pack problem against the built-in English pack."""
    ref = _reference_pack()
    lines: list[str] = []
    for field in _MAPPING_FIELDS:
        ref_map = getattr(ref, field)
        pack_map = getattr(pack, field)
        for key in ref_map:
            if key not in pack_map:
                lines.append(f"missing {field}.{key}")
                continue
            ref_value = ref_map[key]
            pack_value = pack_map[key]
            if field == "word_lists":
                if not _word_list_valid(pack_value):
                    lines.append(
                        f"{field}.{key} is empty; for example: {_example(ref_value)}"
                    )
                continue
            if field in ("messages", "violations", "prompts") and (
                not isinstance(pack_value, str) or pack_value == ""
            ):
                lines.append(
                    f"{field}.{key} is empty; for example: {_example(ref_value)}"
                )
                continue
            if not isinstance(ref_value, str) or not isinstance(pack_value, str):
                continue
            ref_names = _placeholder_roots(ref_value)
            pack_names = _placeholder_roots(pack_value)
            unknown = sorted(pack_names - ref_names)
            if unknown:
                expected = ", ".join(f"{{{n}}}" for n in sorted(ref_names))
                unknown_fmt = ", ".join(f"{{{n}}}" for n in unknown)
                lines.append(
                    f"placeholder {field}.{key}: unknown {unknown_fmt}; expected {expected}"
                )
    for field in _STRING_FIELDS:
        ref_value = getattr(ref, field)
        pack_value = getattr(pack, field)
        if not isinstance(ref_value, str) or not isinstance(pack_value, str):
            continue
        ref_names = _placeholder_roots(ref_value)
        pack_names = _placeholder_roots(pack_value)
        unknown = sorted(pack_names - ref_names)
        if unknown:
            expected = ", ".join(f"{{{n}}}" for n in sorted(ref_names))
            unknown_fmt = ", ".join(f"{{{n}}}" for n in unknown)
            lines.append(
                f"placeholder {field}: unknown {unknown_fmt}; expected {expected}"
            )
    return lines


def language() -> LanguagePack:
    """Return the installed pack, or the built-in English pack when none is installed."""
    if _PACK is None:
        return _reference_pack()
    return _PACK


def set_language(pack: LanguagePack | None) -> None:
    """Install ``pack`` (``None`` restores the built-in English pack)."""
    global _PACK
    if pack is not None:
        problems = validate_pack(pack)
        if problems:
            raise InvalidValueError(
                "\n".join(problems),
                hint=(
                    "fix the listed problems in the language pack, "
                    "or pass None to restore the built-in English pack"
                ),
            )
    _PACK = pack


def language_installed() -> bool:
    return _PACK is not None
