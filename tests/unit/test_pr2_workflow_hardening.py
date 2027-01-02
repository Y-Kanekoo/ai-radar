"""workflow の権限・直列化・DB 復元の契約を、外部接続なしで検証する.

run ブロックは workflow から取り出した本物の bash を、スタブの uv / gh で実行する.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = {
    path.name: yaml.safe_load(path.read_text(encoding="utf-8"))
    for path in sorted((ROOT / ".github/workflows").glob("*.yml"))
}
DB_JOBS = {
    "crawl.yml": "crawl-and-build",
    "benchmarks.yml": "track",
    "collect-reactions.yml": "collect",
}
RESTORE_STEP = "Restore previous DB from Releases (if exists)"
PUBLISH_STEP = "Publish DB snapshot to GH Releases"
REPO = "owner/repo"

# 実物と同じ `uv run --locked python <script>` だけを受け付け、python に引き渡す.
UV_STUB = """\
import os, sys
if sys.argv[1:4] != ["run", "--locked", "python"]:
    sys.exit(f"unexpected uv call: {sys.argv[1:]}")
os.execv(sys.executable, [sys.executable, *sys.argv[4:]])
"""

# 想定した引数以外は失敗させ、件数の絞り込み条件や上限の変更を検出する.
GH_STUB = """\
import json, os, sys
with open("gh.log", "a") as f:
    f.write(json.dumps(sys.argv[1:]) + "\\n")
expected = [
    "release", "list", "--repo", "owner/repo", "--limit", "200", "--json", "tagName",
    "--jq", '[.[] | select(.tagName | startswith("data-"))] | length',
]
if sys.argv[1:] != expected:
    sys.exit(f"unexpected gh call: {sys.argv[1:]}")
mode = os.environ["STUB_GH"]
if mode == "fail":
    sys.exit(1)
if mode != "silent":
    print(sum(tag.startswith("data-") for tag in mode.split(",")))
"""

RESTORE_STUB = """\
import os, sys
from pathlib import Path
expected = ["--mode", "download", "--repo", "owner/repo", "--download-to", "data/articles.db"]
if sys.argv[1:] != expected:
    sys.exit(f"unexpected restore call: {sys.argv[1:]}")
db = os.environ["STUB_DB"]
if db != "missing":
    Path("data").mkdir()
    Path("data/articles.db").write_bytes(b"SQLite format 3\\0" if db == "valid" else b"")
sys.exit(int(os.environ["STUB_RC"]))
"""

# 受け取った引数を記録し、指定された終了コードを返す.
RECORD_STUB = """\
import json, os, sys
from pathlib import Path
Path("argv.json").write_text(json.dumps(sys.argv[1:]))
print("完了: 処理=3, 追加=7, エラー=0")
sys.exit(int(os.environ["STUB_RC"]))
"""


@dataclass(frozen=True)
class Result:
    """run ブロックの実行結果. 一時ディレクトリは実行直後に消えるため、必要な内容を写しておく."""

    returncode: int
    output: str
    files: dict[str, str]


def _jobs() -> Iterator[tuple[str, str, dict[str, Any]]]:
    for name, workflow in WORKFLOWS.items():
        for job_id, job in workflow["jobs"].items():
            yield name, job_id, job


def _step(workflow: str, **match: str) -> dict[str, Any]:
    steps = WORKFLOWS[workflow]["jobs"][DB_JOBS[workflow]]["steps"]
    (step,) = [s for s in steps if all(s.get(k) == v for k, v in match.items())]
    return step


def _run_block(script: str, python_script: str, stub: str | None, **env: str) -> Result:
    """GitHub Actions の既定と同じ `bash -e` で run ブロックを実行する."""
    bash = shutil.which("bash")
    assert bash is not None, "bash is required to run the workflow scripts"
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / "bin").mkdir()
        (root / "scripts").mkdir()
        for name, body in (("uv", UV_STUB), ("gh", GH_STUB)):
            path = root / "bin" / name
            path.write_text(f"#!{sys.executable}\n{body}", encoding="utf-8")
            path.chmod(0o755)
        if stub is not None:
            (root / "scripts" / python_script).write_text(stub, encoding="utf-8")
        (root / "run.sh").write_text(
            script.replace("/tmp/crawl.log", "crawl.log"), encoding="utf-8"
        )
        proc = subprocess.run(
            [bash, "-e", "run.sh"],
            cwd=root,
            env={
                "PATH": f"{root / 'bin'}{os.pathsep}/usr/bin{os.pathsep}/bin",
                "PYTHONUTF8": "1",
                "LC_ALL": "C.UTF-8",
                "GITHUB_OUTPUT": "github_output",
                "GH_REPO": REPO,
                "STUB_GH": "fail",
                "STUB_DB": "missing",
                **env,
            },
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
            timeout=60,
        )
        files = {
            p.name: p.read_text(encoding="utf-8")
            for p in root.iterdir()
            if p.is_file() and p.name != "run.sh"
        }
    return Result(proc.returncode, proc.stdout + proc.stderr, files)


def _restore(workflow: str, stub: str | None = RESTORE_STUB, **env: str) -> Result:
    script = _step(workflow, name=RESTORE_STEP)["run"]
    return _run_block(script, "publish_release.py", stub, **env)


# --- DB 復元 (W-07 / S5 / G13) ---


@pytest.mark.parametrize("workflow", DB_JOBS)
def test_restore_success_requires_non_empty_db(workflow: str) -> None:
    restored = _restore(workflow, STUB_RC="0", STUB_DB="valid")
    assert restored.returncode == 0, restored.output
    assert "gh.log" not in restored.files
    for db in ("empty", "missing"):
        rejected = _restore(workflow, STUB_RC="0", STUB_DB=db)
        assert rejected.returncode == 1, db
        assert "missing or empty" in rejected.output


@pytest.mark.parametrize("workflow", DB_JOBS)
@pytest.mark.parametrize("tags", ["", "v0.1.0,v0.2.0-data-1"], ids=["no-release", "code-only"])
def test_restore_starts_fresh_only_without_data_releases(workflow: str, tags: str) -> None:
    result = _restore(workflow, STUB_RC="2", STUB_GH=tags)
    assert result.returncode == 0, result.output
    assert "starting fresh" in result.output


@pytest.mark.parametrize("workflow", DB_JOBS)
@pytest.mark.parametrize(
    ("gh", "message"),
    [
        ("data-2026-11-05T2052", "count=1"),
        ("v0.1.0,data-2026-11-05T2052,data-2026-11-04T2035", "count=2"),
        ("fail", "gh release list failed"),
        ("silent", "count=unknown"),
    ],
    ids=["one-data-release", "mixed-releases", "gh-failure", "gh-empty-output"],
)
def test_restore_exit_2_fails_closed(workflow: str, gh: str, message: str) -> None:
    result = _restore(workflow, STUB_RC="2", STUB_GH=gh)
    assert result.returncode == 1, result.output
    assert message in result.output
    assert "starting fresh" not in result.output


@pytest.mark.parametrize("workflow", DB_JOBS)
def test_restore_missing_script_is_not_first_run(workflow: str) -> None:
    """スクリプト欠落でも python は 2 を返すため、初回実行と誤認しない."""
    result = _restore(workflow, stub=None, STUB_RC="0", STUB_GH="data-2026-11-05T2052")
    assert "can't open file" in result.output
    assert result.returncode == 1
    assert "exited 2" in result.output


@pytest.mark.parametrize("workflow", DB_JOBS)
@pytest.mark.parametrize("rc", [1, 3, 127])
def test_restore_other_failures_abort(workflow: str, rc: int) -> None:
    """release が 1 件も無い応答を返しても、復元自体の失敗では続行しない."""
    result = _restore(workflow, STUB_RC=str(rc), STUB_GH="", STUB_DB="valid")
    assert result.returncode == rc, result.output
    assert "gh.log" not in result.files


@pytest.mark.parametrize("workflow", DB_JOBS)
def test_restore_failure_blocks_publication(workflow: str) -> None:
    steps = WORKFLOWS[workflow]["jobs"][DB_JOBS[workflow]]["steps"]
    restore = _step(workflow, name=RESTORE_STEP)
    publish = _step(workflow, name=PUBLISH_STEP)
    assert steps.index(restore) < steps.index(publish)
    assert "if" not in restore
    assert "continue-on-error" not in restore
    for step in (restore, publish):
        assert step["env"]["GH_REPO"] == "${{ github.repository }}"
        assert step["env"]["GH_TOKEN"] == "${{ secrets.GITHUB_TOKEN }}"
    for step in steps[steps.index(restore) + 1 :]:
        assert not re.search(r"always\(|failure\(|cancelled\(", str(step.get("if", "")))


# --- 入力と終了コード (W-01 / W-02 / P2-14) ---

INJECTION = '"; touch pwned; $(touch pwned) `touch pwned` #'


def _track(**env: str) -> Result:
    defaults = {"INPUT_SOURCE": "", "INPUT_DRY_RUN": "", "STUB_RC": "0"}
    script = _step("benchmarks.yml", id="track")["run"]
    return _run_block(script, "track_benchmarks.py", RECORD_STUB, **(defaults | env))


def _collect(**env: str) -> Result:
    defaults = {"INPUT_DAYS": "14", "INPUT_DRY_RUN": "", "STUB_RC": "0"}
    script = _step("collect-reactions.yml", name="Collect reactions")["run"]
    return _run_block(script, "collect_reactions.py", RECORD_STUB, **(defaults | env))


@pytest.mark.parametrize(
    ("env", "argv"),
    [
        ({}, []),
        ({"INPUT_DRY_RUN": "false"}, []),
        (
            {"INPUT_SOURCE": "lmarena_text", "INPUT_DRY_RUN": "true"},
            ["--source=lmarena_text", "--dry-run"],
        ),
        ({"INPUT_SOURCE": INJECTION}, [f"--source={INJECTION}"]),
    ],
    ids=["schedule", "defaults", "all-inputs", "injection"],
)
def test_track_passes_inputs_as_single_arguments(env: dict[str, str], argv: list[str]) -> None:
    result = _track(**env)
    assert result.returncode == 0, result.output
    assert yaml.safe_load(result.files["argv.json"]) == argv
    assert "pwned" not in result.files


@pytest.mark.parametrize(
    ("rc", "expected_rc", "output"),
    [(0, 0, "notify_outcome=success\n"), (2, 0, "notify_outcome=failure\n"), (1, 1, None)],
)
def test_track_defers_only_partial_delivery_failure(
    rc: int, expected_rc: int, output: str | None
) -> None:
    result = _track(STUB_RC=str(rc))
    assert result.returncode == expected_rc, result.output
    assert result.files.get("github_output") == output


def test_benchmark_notification_failure_is_reported_after_publication() -> None:
    jobs = WORKFLOWS["benchmarks.yml"]["jobs"]
    track = jobs["track"]
    steps = track["steps"]
    assert track["outputs"]["notify_outcome"] == "${{ steps.track.outputs.notify_outcome }}"
    publish = _step("benchmarks.yml", name=PUBLISH_STEP)
    assert steps.index(_step("benchmarks.yml", id="track")) < steps.index(publish)
    assert publish["if"] == "${{ inputs.dry_run != true }}"
    gate = jobs["notification-result"]
    assert gate["needs"] == "track"
    assert gate["if"] == "${{ always() && needs.track.outputs.notify_outcome == 'failure' }}"
    assert gate["permissions"] == {}
    assert _run_block(gate["steps"][0]["run"], "unused.py", None).returncode == 1


@pytest.mark.parametrize("days", ["", "-1", "7 --limit 1", INJECTION, "14\n--dry-run"])
def test_collect_rejects_invalid_days(days: str) -> None:
    result = _collect(INPUT_DAYS=days)
    assert result.returncode == 1
    assert "argv.json" not in result.files
    assert "pwned" not in result.files


def test_collect_passes_inputs_and_exit_code() -> None:
    result = _collect(INPUT_DAYS="7", INPUT_DRY_RUN="true")
    assert result.returncode == 0, result.output
    assert yaml.safe_load(result.files["argv.json"]) == ["--days", "7", "--dry-run"]
    assert _collect(STUB_RC="1").returncode == 1


def test_crawl_failure_is_not_masked_by_tee() -> None:
    script = _step("crawl.yml", id="crawl")["run"]
    success = _run_block(script, "run_crawl.py", RECORD_STUB, STUB_RC="0")
    assert success.returncode == 0, success.output
    assert success.files["github_output"] == "added=7\n"
    assert _run_block(script, "run_crawl.py", RECORD_STUB, STUB_RC="1").returncode == 1


# --- 全 workflow の静的な契約 (W-03 / W-04 / W-05 / S6) ---


def test_all_workflows_are_covered() -> None:
    assert set(WORKFLOWS) == {*DB_JOBS, "ci.yml", "pages.yml", "pypi.yml"}


def test_checkout_never_persists_credentials() -> None:
    checkouts = [
        (name, step)
        for name, _, job in _jobs()
        for step in job["steps"]
        if step.get("uses", "").startswith("actions/checkout@")
    ]
    assert {name for name, _ in checkouts} == set(WORKFLOWS)
    for name, step in checkouts:
        assert step["with"]["persist-credentials"] is False, name


def test_run_blocks_have_no_expression_interpolation() -> None:
    for name, job_id, job in _jobs():
        for step in job["steps"]:
            assert "${{" not in step.get("run", ""), (name, job_id, step.get("name"))


def test_permissions_are_least_privilege() -> None:
    """job に指定が無ければ workflow の権限を継承するため、実効値で比較する."""
    effective = {
        (name, job_id): job.get("permissions", WORKFLOWS[name].get("permissions"))
        for name, job_id, job in _jobs()
    }
    deploy = {"pages": "write", "id-token": "write"}
    assert effective == {
        # configure-pages は GET /pages を呼ぶため pages: read が要る
        ("crawl.yml", "crawl-and-build"): {"contents": "write", "pages": "read"},
        ("crawl.yml", "notification-result"): {},
        ("crawl.yml", "deploy"): deploy,
        ("benchmarks.yml", "track"): {"contents": "write"},
        ("benchmarks.yml", "notification-result"): {},
        ("collect-reactions.yml", "collect"): {"contents": "write"},
        ("pages.yml", "build"): {"contents": "read", "pages": "read"},
        ("pages.yml", "deploy"): deploy,
        ("ci.yml", "lint-and-test"): {"contents": "read"},
        ("ci.yml", "cache-seed"): {"contents": "read"},
        ("ci.yml", "cache-restore"): {"contents": "read"},
        ("pypi.yml", "build"): {"contents": "read"},
        ("pypi.yml", "publish-testpypi"): {"id-token": "write"},
        ("pypi.yml", "publish-pypi"): {"id-token": "write"},
    }
    for workflow in WORKFLOWS.values():
        assert "id-token" not in workflow["permissions"]


def test_db_workflows_share_one_concurrency_group() -> None:
    for name in DB_JOBS:
        concurrency = WORKFLOWS[name]["concurrency"]
        assert concurrency["group"] == "ai-radar-db-state", name
        assert concurrency["cancel-in-progress"] is False, name


def test_jobs_and_notification_steps_have_timeouts() -> None:
    for name, job_id, job in _jobs():
        assert 0 < job["timeout-minutes"] <= 20, (name, job_id)
    notify = _step("crawl.yml", id="notify")
    assert notify["timeout-minutes"] == 5
    assert notify["continue-on-error"] is True
    assert _step("benchmarks.yml", id="track")["timeout-minutes"] == 10


# --- action の固定 (W-06 / D5) ---

# Dependabot の #34 / #36 と競合するため、両 PR の決着までタグ参照のまま残す.
DEFERRED_ACTIONS = {"actions/upload-artifact", "actions/download-artifact"}


def test_actions_are_pinned_to_commit_sha() -> None:
    """更新 PR を妨げないよう、SHA の値ではなく「40 桁の SHA + 版のコメント」を要求する."""
    for path in sorted((ROOT / ".github/workflows").glob("*.yml")):
        for reference in re.findall(r"uses:\s*(.+)", path.read_text(encoding="utf-8")):
            if reference.split("@")[0] in DEFERRED_ACTIONS:
                continue
            assert re.fullmatch(r"[\w./-]+@[0-9a-f]{40} # v\d+\.\d+\.\d+", reference), (
                path.name,
                reference,
            )
