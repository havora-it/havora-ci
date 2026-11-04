"""lint/version-bump.sh an einem Wegwerf-Repo mit origin (Branch main)."""
import os
import subprocess
from pathlib import Path

SCRIPT = Path(__file__).parent.parent / "lint" / "version-bump.sh"
ENV = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.org",
           GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@example.org")


def git(cwd, *args):
    return subprocess.run(["git", *args], cwd=cwd, env=ENV, check=True,
                          capture_output=True, text=True).stdout


def changelog(version):
    return f"havora-x ({version}) trixie; urgency=medium\n\n  * x\n\n -- t <t@example.org>  Mon, 02 Nov 2026 10:00:00 +0100\n"


def setup(tmp, files):
    origin = tmp / "origin.git"
    git(tmp, "init", "-q", "--bare", "-b", "main", str(origin))
    work = tmp / "work"
    git(tmp, "clone", "-q", str(origin), str(work))
    for name, text in files.items():
        (work / name).parent.mkdir(parents=True, exist_ok=True)
        (work / name).write_text(text)
    git(work, "add", ".")
    git(work, "commit", "-q", "-m", "start")
    git(work, "push", "-q", "origin", "main")
    git(work, "checkout", "-q", "-b", "pr")
    return work


def change(work, files):
    for name, text in files.items():
        (work / name).parent.mkdir(parents=True, exist_ok=True)
        (work / name).write_text(text)
    git(work, "add", ".")
    git(work, "commit", "-q", "-m", "change")


def run(work, *args, **env):
    p = subprocess.run(["sh", str(SCRIPT), *args], cwd=work, capture_output=True, text=True,
                       env=dict(ENV, **env))
    assert p.returncode == 0, p.stdout + p.stderr
    return p.stdout


BASE = {"debian/changelog": changelog("1.0.0"), "module/a.yaml": "a\n", "README.md": "r\n"}


def test_package_change_without_bump_warns(tmp_path):
    work = setup(tmp_path, BASE)
    change(work, {"module/a.yaml": "b\n"})
    out = run(work, "main")
    assert "::warning::Paketdateien geändert (1: module/a.yaml" in out


def test_package_change_with_bump_is_fine(tmp_path):
    work = setup(tmp_path, BASE)
    change(work, {"module/a.yaml": "b\n", "debian/changelog": changelog("1.0.1")})
    out = run(work, "main")
    assert "::warning::" not in out
    assert "1.0.0 → 1.0.1" in out


def test_docs_and_ci_only_need_no_bump(tmp_path):
    work = setup(tmp_path, BASE)
    change(work, {"README.md": "neu\n", ".forgejo/workflows/test.yml": "x\n", "tests/t.sh": "x\n"})
    assert "::warning::" not in run(work, "main")


def test_extra_ignore(tmp_path):
    work = setup(tmp_path, BASE)
    change(work, {"tools/x.sh": "x\n"})
    assert "::warning::" in run(work, "main")
    assert "::warning::" not in run(work, "main", VERSION_BUMP_IGNORE="^tools/")


def test_paket_version_file(tmp_path):
    work = setup(tmp_path, {"paket/VERSION": "0.5.2\n", "build.sh": "a\n"})
    change(work, {"build.sh": "b\n"})
    assert "Version bleibt 0.5.2" in run(work, "main")


def test_main_moved_on_counts_only_pr_changes(tmp_path):
    work = setup(tmp_path, BASE)
    # main bekommt eine eigene Paketänderung mit Versionssprung
    git(work, "checkout", "-q", "main")
    change(work, {"module/b.yaml": "x\n", "debian/changelog": changelog("1.1.0")})
    git(work, "push", "-q", "origin", "main")
    git(work, "checkout", "-q", "pr")
    change(work, {"docs/x.md": "x\n"})
    assert "::warning::" not in run(work, "main")


def test_without_base_nothing_to_do(tmp_path):
    work = setup(tmp_path, BASE)
    out = run(work, GITHUB_BASE_REF="")
    assert "kein Pull Request" in out
