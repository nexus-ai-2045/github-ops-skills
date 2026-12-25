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
        assert (
            "scripts/pr_review_preflight.py" in manifest["runtimes"][runtime]["files"]
        )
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


def test_bundled_checker_passes_clean_code_and_stops_on_unparsable(
    tmp_path: Path,
) -> None:
    clean = tmp_path / "clean.py"
    clean.write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
    broken = tmp_path / "broken.py"
    broken.write_text("def broken(:\n", encoding="utf-8")
    assert run(clean).returncode == 0
    assert run(broken).returncode == 2


BAD = (
    "def load(path):\n"
    "    try:\n"
    "        return path.read_text()\n"
    "    except OSError as error:\n"
    "        print(f'failed: {error}')\n"
)


def preflight_block() -> str:
    skill = (SKILL / "SKILL.md").read_text(encoding="utf-8")
    start = skill.index("同梱の `scripts/pr_review_preflight.py` で機械判定")
    block = skill[
        skill.index("```bash", start) + len("```bash") : skill.index(
            "```", skill.index("```bash", start) + 7
        )
    ]
    return "\n".join(
        line.removeprefix("     ") for line in block.splitlines()
    )


def git(repo: Path, *args: str) -> str:
    return subprocess.run(
        [
            "git",
            "-C",
            str(repo),
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@example.invalid",
            *args,
        ],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()


def commit_only_review(tmp_path: Path, approved_source: str) -> int:
    repo = tmp_path / "repo"
    repo.mkdir(parents=True)
    git(repo, "init", "-q", "-b", "main")
    (repo / "README").write_text("x\n", encoding="utf-8")
    git(repo, "add", ".")
    git(repo, "commit", "-q", "-m", "base")
    (repo / "approved.py").write_text(approved_source, encoding="utf-8")
    (repo / "unrelated.py").write_text(BAD, encoding="utf-8")
    index = tmp_path / "index"
    env = {"GIT_INDEX_FILE": str(index)}
    import os

    full_env = {**os.environ, **env}
    subprocess.run(
        ["git", "-C", str(repo), "read-tree", "HEAD"], env=full_env, check=True
    )
    subprocess.run(
        ["git", "-C", str(repo), "add", "-A", "--", "approved.py"],
        env=full_env,
        check=True,
    )
    tree = subprocess.run(
        ["git", "-C", str(repo), "write-tree"],
        env=full_env,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    state = repo / ".git" / "pr-self-review"
    state.mkdir()
    (state / "reviewed_tree").write_text(tree + "\n", encoding="utf-8")
    (state / "reviewed_head").write_text(
        git(repo, "rev-parse", "HEAD") + "\n", encoding="utf-8"
    )
    script = preflight_block().replace("<skill-dir>", str(SKILL))
    result = subprocess.run(
        ["bash", "-c", script], cwd=repo, capture_output=True, text=True, check=False
    )
    assert git(repo, "worktree", "list").count("\n") == 0, "一時 worktree が残っている"
    return result.returncode


def test_documented_preflight_scans_only_the_reviewed_snapshot(tmp_path: Path) -> None:
    assert (
        commit_only_review(tmp_path / "clean", "def add(a, b):\n    return a + b\n")
        == 0
    )
    assert commit_only_review(tmp_path / "bad", BAD) == 1
