"""Forbid raw CJK characters in tracked text files.

Files are written in ASCII English; tests that need CJK input spell it with
backslash-u escapes.
"""

import subprocess
from collections.abc import Iterable
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]

CJK_RANGES = (
    (0x1100, 0x11FF),  # Hangul Jamo
    (0x2E80, 0x9FFF),  # CJK radicals through unified ideographs, kana
    (0xAC00, 0xD7AF),  # Hangul syllables
    (0xF900, 0xFAFF),  # CJK compatibility ideographs
    (0xFE30, 0xFE4F),  # CJK compatibility forms
    (0xFF00, 0xFFEF),  # halfwidth and fullwidth forms
    (0x20000, 0x3FFFF),  # supplementary ideographic planes
)


def _is_cjk(ch: str) -> bool:
    code = ord(ch)
    return any(start <= code <= end for start, end in CJK_RANGES)


def find_raw_cjk_lines(root: Path, paths: Iterable[str]) -> list[tuple[str, int, str]]:
    found: list[tuple[str, int, str]] = []
    for path in paths:
        full = root / path
        if not full.is_file():
            continue
        data = full.read_bytes()
        if b"\x00" in data:
            continue
        for number, line in enumerate(data.decode("utf-8").split("\n"), start=1):
            if any(_is_cjk(ch) for ch in line):
                found.append((path, number, ascii(line)))
    return found


def _tracked_files(root: Path) -> list[str]:
    result = subprocess.run(["git", "ls-files", "-z"], cwd=root, capture_output=True, check=True)
    return [p.decode("utf-8") for p in result.stdout.split(b"\x00") if p]


def test_repository_has_no_raw_cjk():
    offenders = find_raw_cjk_lines(REPO_ROOT, _tracked_files(REPO_ROOT))
    message = "raw CJK characters found (use backslash-u escapes):\n" + "\n".join(
        f"{path}:{line}: {text}" for path, line, text in offenders
    )
    assert offenders == [], message


def test_helper_reports_raw_character_with_line_number(tmp_path):
    (tmp_path / "a.py").write_text("x = 1\ny = '" + chr(0x65E5) + "'\n", encoding="utf-8")
    result = find_raw_cjk_lines(tmp_path, ["a.py"])
    assert len(result) == 1
    assert result[0][0] == "a.py"
    assert result[0][1] == 2


def test_helper_ignores_escaped_form(tmp_path):
    (tmp_path / "a.py").write_text("x = '\\u65e5'\n", encoding="utf-8")
    assert find_raw_cjk_lines(tmp_path, ["a.py"]) == []


def test_helper_reports_every_offending_line(tmp_path):
    (tmp_path / "a.txt").write_text(
        chr(0xAC00) + "\nplain\n" + chr(0xFF21) + "\n", encoding="utf-8"
    )
    (tmp_path / "b.txt").write_text("plain\n" + chr(0x20000) + "\n", encoding="utf-8")
    result = find_raw_cjk_lines(tmp_path, ["a.txt", "b.txt"])
    assert [(p, n) for p, n, _ in result] == [("a.txt", 1), ("a.txt", 3), ("b.txt", 2)]


def test_helper_skips_binary_files(tmp_path):
    (tmp_path / "img.bin").write_bytes(b"\x00" + chr(0x65E5).encode("utf-8"))
    assert find_raw_cjk_lines(tmp_path, ["img.bin"]) == []
