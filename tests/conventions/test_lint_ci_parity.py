import re
import shutil
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
CI_PATH = Path(".github") / "workflows" / "ci.yml"
CHECKS_PATH = Path(".issuesmith") / "checks.yaml"

CHECK_TOOLS = ("ruff", "lint-imports", "mypy")

_RUN_RE = re.compile(r"^\s*(?:-\s+)?run:\s*(.+?)\s*$")


def ci_check_commands(ci_text: str) -> list[str]:
    commands: list[str] = []
    for line in ci_text.splitlines():
        m = _RUN_RE.match(line)
        if not m:
            continue
        value = m.group(1)
        if value[0] in "|>":
            continue
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1].strip()
        words = value.split()
        if words and words[0] in CHECK_TOOLS:
            commands.append(value)
    return commands


def line_lint_commands(checks_text: str) -> list[str]:
    in_lint = False
    for line in checks_text.splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if line[0] not in (" ", "\t"):
            in_lint = line.rstrip() == "lint:"
            continue
        if in_lint and line.lstrip().startswith("command:"):
            quoted = re.findall(r'"([^"]*)"', line)
            if not quoted:
                return []
            return [p.strip() for p in quoted[-1].split("&&")]
    return []


def missing_ci_checks(ci_text: str, checks_text: str) -> list[str]:
    lint = set(line_lint_commands(checks_text))
    missing: list[str] = []
    for cmd in ci_check_commands(ci_text):
        if cmd not in lint and cmd not in missing:
            missing.append(cmd)
    return missing


def test_line_lint_runs_every_ci_check_command() -> None:
    ci_text = (REPO_ROOT / CI_PATH).read_text(encoding="utf-8")
    checks_text = (REPO_ROOT / CHECKS_PATH).read_text(encoding="utf-8")
    assert ci_check_commands(ci_text), "no CI check commands found"
    missing = missing_ci_checks(ci_text, checks_text)
    assert missing == [], f"CI check commands missing from line lint: {missing}"


def test_missing_ci_check_command_is_reported(tmp_path: Path) -> None:
    ci_copy = tmp_path / "ci.yml"
    checks_copy = tmp_path / "checks.yaml"
    shutil.copy(REPO_ROOT / CI_PATH, ci_copy)
    shutil.copy(REPO_ROOT / CHECKS_PATH, checks_copy)
    original = checks_copy.read_text(encoding="utf-8")
    assert " && mypy" in original
    checks_copy.write_text(original.replace(" && mypy", ""), encoding="utf-8")
    result = missing_ci_checks(
        ci_copy.read_text(encoding="utf-8"),
        checks_copy.read_text(encoding="utf-8"),
    )
    assert result == ["mypy"]
