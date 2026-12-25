import subprocess
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
SKILL = ROOT / "skills/commit-push-pr"
CHECKER = SKILL / "scripts/pr_review_preflight.py"


def run(*files: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(CHECKER), "--json", *map(str, files)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )


def test_checker_ships_with_every_runtime_and_is_referenced_by_the_skill() -> None:
    manifest = yaml.safe_load((SKILL / "manifest.yaml").read_text(encoding="utf-8"))
    for runtime in ("claude", "codex", "grok"):
        assert "scripts/pr_review_preflight.py" in manifest["runtimes"][runtime]["files"]
    assert "scripts/pr_review_preflight.py" in (SKILL / "SKILL.md").read_text(
        encoding="utf-8"
    )


def test_bundled_checker_fails_on_a_reviewed_pattern(tmp_path: Path) -> None:
    source = tmp_path / "tool.py"
    source.write_text(
        "def load(path):\n"
        "    try:\n"
        "        return path.read_text()\n"
        "    except OSError as error:\n"
        "        print(f'failed: {error}')\n",
        encoding="utf-8",
    )
    result = run(source)
    assert result.returncode == 1, result.stderr
    assert "exception-text-in-output" in result.stdout


def test_bundled_checker_passes_clean_code_and_stops_on_unparsable(tmp_path: Path) -> None:
    clean = tmp_path / "clean.py"
    clean.write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
    broken = tmp_path / "broken.py"
    broken.write_text("def broken(:\n", encoding="utf-8")
    assert run(clean).returncode == 0
    assert run(broken).returncode == 2
