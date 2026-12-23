"""commit_data.sh against local repositories: races with other pushes must lose nothing."""

import os
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).parent.parent / ".github" / "scripts" / "commit_data.sh"
# Stands in for `python -m pipeline build`: site-data is a function of all sources.
BUILD = '#!/usr/bin/env bash\nmkdir -p site-data; cat data/requests/* data/vision/* > site-data/all.json\n'


def git(cwd, *args):
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def repos(tmp_path, monkeypatch):
    for k, v in {"GIT_CONFIG_GLOBAL": str(tmp_path / "gitconfig"), "GIT_CONFIG_NOSYSTEM": "1", "RETRY_SECONDS": "0", "BRANCH": "main"}.items():
        monkeypatch.setenv(k, v)
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    (tmp_path / "gitconfig").write_text("[user]\nname=t\nemail=t@example.com\n[init]\ndefaultBranch=main\n")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "python").write_text(BUILD)
    (bin_dir / "python").chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    git(tmp_path, "init", "-q", "--bare", "remote.git")
    seed = tmp_path / "seed"
    for name in ("data/requests/2025.csv", "data/requests/2026.csv", "data/vision/scan.jsonl"):
        write(seed, name, f"{name} v1\n")
    subprocess.run(["python"], cwd=seed, check=True)
    for cmd in (["init", "-q"], ["add", "-A"], ["commit", "-qm", "seed"], ["push", "-q", str(tmp_path / "remote.git"), "main"]):
        git(seed, *cmd)
    out = []
    for name in ("bot", "other"):  # shallow, as actions/checkout does it
        git(tmp_path, "clone", "-q", "--depth", "1", f"file://{tmp_path}/remote.git", name)
        out.append(tmp_path / name)
    return out


def write(repo, name, text):
    (repo / name).parent.mkdir(parents=True, exist_ok=True)
    (repo / name).write_text(text)


def push(repo, **files):
    for name, text in files.items():
        write(repo, name, text)
    subprocess.run(["python"], cwd=repo, check=True)
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "other work")
    git(repo, "push", "-q", "origin", "main")


def commit(repo, *paths):
    return subprocess.run(["bash", str(SCRIPT), "Update data", *paths], cwd=repo, capture_output=True, text=True, timeout=60)


def remote_files(repo):
    git(repo, "fetch", "-q", "origin", "main")
    return {f: git(repo, "show", f"FETCH_HEAD:{f}") for f in git(repo, "ls-tree", "-r", "--name-only", "FETCH_HEAD").splitlines()}


def test_nothing_new_makes_no_commit(repos):
    bot, _ = repos
    r = commit(bot, "data/requests")
    assert r.returncode == 0 and "Nothing changed" in r.stdout and git(bot, "rev-list", "--count", "HEAD") == "1"


@pytest.mark.parametrize("mine,theirs", [("data/requests/2026.csv", "data/vision/scan.jsonl"), ("data/vision/scan.jsonl", "data/requests/2026.csv")])
def test_a_lost_race_keeps_both_changes_and_rebuilds(repos, mine, theirs):
    bot, other = repos
    push(other, **{theirs: "theirs v2\n"})
    write(bot, mine, "mine v2\n")
    r = commit(bot, str(Path(mine).parent))
    assert r.returncode == 0, r.stdout + r.stderr
    now = remote_files(bot)
    assert now[mine] == "mine v2" and now[theirs] == "theirs v2"
    assert "mine v2" in now["site-data/all.json"] and "theirs v2" in now["site-data/all.json"]


@pytest.mark.parametrize("theirs", ["data/requests/2026.csv", "data/requests/2025.csv"])
def test_somebody_elses_change_to_our_files_is_not_overwritten(repos, theirs):
    bot, other = repos
    push(other, **{theirs: "a correction by hand\n"})
    write(bot, "data/requests/2026.csv", "mine v2\n")
    r = commit(bot, "data/requests")
    assert r.returncode == 1 and "::error::main changed files this job was about to write" in r.stdout and theirs in r.stdout
    assert remote_files(bot)[theirs] == "a correction by hand"


def test_a_failed_fetch_is_tried_again(repos, tmp_path):
    bot, other = repos
    push(other, **{"data/vision/scan.jsonl": "theirs v2\n"})
    write(bot, "data/requests/2026.csv", "mine v2\n")
    real = subprocess.run(["which", "git"], capture_output=True, text=True).stdout.strip()
    flaky = tmp_path / "bin" / "git"
    flaky.write_text(f'#!/usr/bin/env bash\nif [ "$1" = fetch ] && [ ! -e "{tmp_path}/failed" ]; then touch "{tmp_path}/failed"; echo "fatal: unable to access" >&2; exit 128; fi\nexec {real} "$@"\n')
    flaky.chmod(0o755)
    r = commit(bot, "data/requests")
    assert (tmp_path / "failed").exists() and r.returncode == 0 and "could neither push nor fetch" in r.stdout
    assert remote_files(bot)["data/requests/2026.csv"] == "mine v2"


def test_a_push_that_succeeded_but_reported_an_error_is_not_a_conflict(repos, tmp_path):
    bot, _ = repos
    write(bot, "data/requests/2026.csv", "mine v2\n")
    real = subprocess.run(["which", "git"], capture_output=True, text=True).stdout.strip()
    liar = tmp_path / "bin" / "git"
    liar.write_text(f'#!/usr/bin/env bash\n{real} "$@"; code=$?\nif [ "$1" = push ] && [ ! -e "{tmp_path}/lied" ]; then touch "{tmp_path}/lied"; exit 1; fi\nexit $code\n')
    liar.chmod(0o755)
    subprocess.run(["python"], cwd=bot, check=True)  # the workflow has built the site by now
    r = commit(bot, "data/requests")
    assert r.returncode == 0 and "Nothing changed" in r.stdout and remote_files(bot)["data/requests/2026.csv"] == "mine v2"


def test_a_push_that_never_works_fails_the_job(repos, tmp_path):
    bot, _ = repos
    write(bot, "data/requests/2026.csv", "mine v2\n")
    (tmp_path / "remote.git" / "hooks" / "pre-receive").write_text("#!/bin/sh\necho protected branch >&2\nexit 1\n")
    (tmp_path / "remote.git" / "hooks" / "pre-receive").chmod(0o755)
    r = commit(bot, "data/requests")
    assert r.returncode == 1 and "could not push to main after 6 attempts" in r.stdout and "nobody else pushed" in r.stdout
