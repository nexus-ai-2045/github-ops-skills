import os
import re
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".github" / "workflows" / "dependabot-patch-automerge.yml"


def workflow_text() -> str:
    return WORKFLOW.read_text(encoding="utf-8")


def judge_source() -> str:
    text = workflow_text()
    match = re.search(r"python3 - <<'PY'[^\n]*\n(.*?)\n\s*PY\n", text, re.S)
    assert match
    return textwrap.dedent(match.group(1))


def is_patch(message: str) -> bool:
    result = subprocess.run(
        [sys.executable, "-c", judge_source()],
        env={**os.environ, "MESSAGE": message},
        capture_output=True,
        check=False,
    )
    return result.returncode == 0


SINGLE_PATCH = """Bump semver from 7.8.5 to 7.8.6

Bumps [semver](https://example.test) from 7.8.5 to 7.8.6.

---
updated-dependencies:
- dependency-name: semver
  dependency-version: 7.8.6
  dependency-type: indirect
...

Signed-off-by: dependabot[bot] <support@github.com>
"""

GROUP_PATCH = """Bump the group

---
updated-dependencies:
- dependency-name: "@types/node"
  dependency-version: 1.2.4
  dependency-type: direct:development
- dependency-name: b
  dependency-version: 2.0.1
  dependency-type: direct:production
  update-type: version-update:semver-patch
...

Updates `@types/node` from 1.2.3 to 1.2.4
Updates `b` from 2.0.0 to 2.0.1
"""

GROUP_WITH_MINOR = GROUP_PATCH.replace("1.2.4", "1.3.0")

SINGLE_MINOR = SINGLE_PATCH.replace("7.8.6", "7.9.0")

SINGLE_MAJOR = SINGLE_PATCH.replace("7.8.6", "8.0.0")

EXPLICIT_MINOR = """Bump actions/setup-node from 7.1.0 to 7.2.0

---
updated-dependencies:
- dependency-name: actions/setup-node
  dependency-version: 7.2.0
  dependency-type: direct:production
  update-type: version-update:semver-minor
...
"""

BLANK_VERSION = """Bump the group

---
updated-dependencies:
- dependency-name: tar
  dependency-version:
  dependency-type: indirect
- dependency-name: hyperframes
  dependency-version: 0.8.231
  dependency-type: direct:development
...

Updates `hyperframes` from 0.8.19 to 0.8.231
"""

SHA_PINNED = """Bump a/b/c.yml from fe2e to a1b2

Bumps a/b/c.yml from fe2e3c4 to a1b2c3d.

---
updated-dependencies:
- dependency-name: a/b/c.yml
  dependency-version: a1b2c3d
  dependency-type: direct:production
...
"""

DOWNGRADE = SINGLE_PATCH.replace("from 7.8.5 to 7.8.6", "from 7.8.7 to 7.8.6")

REQUIREMENT_RANGE = """Update playwright requirement from >=1.63.0 to >=1.66.0

---
updated-dependencies:
- dependency-name: playwright
  dependency-version: 1.66.0
  dependency-type: direct:production
...
"""


@pytest.mark.parametrize("message", [SINGLE_PATCH, GROUP_PATCH])
def test_patch_only_updates_are_accepted(message: str) -> None:
    assert is_patch(message)


@pytest.mark.parametrize(
    "message",
    [
        SINGLE_MINOR,
        SINGLE_MAJOR,
        GROUP_WITH_MINOR,
        EXPLICIT_MINOR,
        BLANK_VERSION,
        SHA_PINNED,
        DOWNGRADE,
        REQUIREMENT_RANGE,
        "メタデータの無いコミット\n",
        "",
    ],
)
def test_everything_not_provably_patch_is_rejected(message: str) -> None:
    assert not is_patch(message)


def test_workflow_is_callable_and_uses_minimal_permissions() -> None:
    text = workflow_text()
    assert re.search(r"^on:\n  workflow_call:", text, re.M)
    assert "pull_request_target" not in text
    assert "contents: write" in text
    assert "pull-requests: write" in text
    assert "checks: read" in text
    assert "statuses: read" in text
    assert "secrets." not in text
    assert "actions/checkout" not in text


def test_event_data_never_expands_inside_shell_scripts() -> None:
    scripts = re.findall(r"run: \|\n((?:\s{10}.*\n|\n)+)", workflow_text())
    assert len(scripts) == 3
    for script in scripts:
        assert "${{" not in script


def test_only_dependabot_workflow_runs_that_succeeded_start_a_runner() -> None:
    text = workflow_text()
    assert "github.event.workflow_run.conclusion == 'success'" in text
    assert "github.event.workflow_run.actor.login == 'dependabot[bot]'" in text
    assert "github.event.workflow_run.event == 'pull_request'" in text


def test_merge_is_pinned_to_the_evaluated_commit() -> None:
    assert "--squash --delete-branch --match-head-commit" in workflow_text()
