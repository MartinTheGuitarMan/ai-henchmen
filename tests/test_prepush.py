from __future__ import annotations

import subprocess

import pytest

from minions import prepush


def git(d, *a):
    return subprocess.run(["git", "-C", str(d), *a], check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def repo(tmp_path):
    git(tmp_path, "init", "-q", "-b", "main")
    git(tmp_path, "config", "user.name", "T")
    git(tmp_path, "config", "user.email", "t@example.com")
    (tmp_path / "a.txt").write_text("hello\n")
    git(tmp_path, "add", "."); git(tmp_path, "commit", "-qm", "base")
    return tmp_path


def commit(repo, name, text, msg="change"):
    (repo / name).write_text(text)
    git(repo, "add", "."); git(repo, "commit", "-qm", msg)


def run(repo, capsys, extra=()):
    base = git(repo, "rev-parse", "HEAD~1")
    rc = prepush.main(["--repo", str(repo), "--range", f"{base}..HEAD", "--no-model", *extra])
    return rc, capsys.readouterr().err


def test_clean_push_passes(repo, capsys):
    commit(repo, "b.txt", "nothing odd here\n")
    rc, err = run(repo, capsys)
    assert rc == 0 and "BLOCK" not in err


@pytest.mark.parametrize("text,kind", [
    ("path = '/" + "Users/someone/project'\n", "personal path"),
    ("key = 'ghp" + "_" + "a" * 36 + "'\n", "token"),
    ("-----BEGIN RSA " + "PRIVATE KEY-----\n", "private key"),
    ("mail me at jane.doe" + "@gmail.com\n", "email"),
])
def test_blocks_each_kind(repo, capsys, text, kind):
    commit(repo, "b.txt", text)
    rc, err = run(repo, capsys)
    assert rc == 1 and f"BLOCK {kind}" in err and "b.txt:1" in err


def test_allowed_addresses_and_placeholder_paths(repo, capsys):
    commit(repo, "b.txt", "a@users.noreply.github.com noreply@anthropic.com x@example.com w@host.invalid\nno /Users/ here, or /Users/...\n",
           msg="Co-Authored-By: Claude <noreply@anthropic.com>")
    rc, err = run(repo, capsys)
    assert rc == 0, err


def test_secret_file_blocked_but_env_example_allowed(repo, capsys):
    commit(repo, ".env", "X=1\n")
    assert run(repo, capsys)[0] == 1
    git(repo, "rm", "-q", ".env"); git(repo, "commit", "-qm", "rm")
    commit(repo, ".env.example", "X=\n")
    assert run(repo, capsys)[0] == 0


def test_personal_path_in_commit_message_blocked(repo, capsys):
    commit(repo, "b.txt", "ok\n", msg="fix /" + "home/jane/code")
    rc, err = run(repo, capsys)
    assert rc == 1 and "personal path" in err


def test_stdin_lines_to_ranges(repo):
    head = git(repo, "rev-parse", "HEAD")
    zero = "0" * 40
    out = prepush.ranges_from_stdin(str(repo), [f"refs/heads/main {head} refs/heads/main {head}",
                                                f"(delete) {zero} refs/heads/x {head}",
                                                f"refs/heads/n {head} refs/heads/n {zero}"])
    assert out[0] == ("refs/heads/main", f"{head}..{head}")
    assert len(out) == 2 and out[1][1] == ""     # new branch and no origin/main: scan by hand


def test_hook_reads_stdin_and_blocks(repo, capsys, monkeypatch):
    import io
    commit(repo, "b.txt", "/" + "Users/someone/x\n")
    new, old = git(repo, "rev-parse", "HEAD"), git(repo, "rev-parse", "HEAD~1")
    monkeypatch.setattr("sys.stdin", io.StringIO(f"refs/heads/main {new} refs/heads/main {old}\n"))
    assert prepush.main(["--repo", str(repo), "--no-model"]) == 1


def test_model_down_never_blocks(repo, capsys, monkeypatch):
    commit(repo, "b.txt", "fine\n")
    monkeypatch.setenv("MINION_BACKEND", "ollama"); monkeypatch.setenv("MINION_BASE_URL", "http://127.0.0.1:9")
    base = git(repo, "rev-parse", "HEAD~1")
    rc = prepush.main(["--repo", str(repo), "--range", f"{base}..HEAD"])
    assert rc == 0 and "unavailable" in capsys.readouterr().err
