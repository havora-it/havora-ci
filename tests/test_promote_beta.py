"""promote/promote_beta.py gegen eine nachgebildete Paketquelle (file://).

Braucht sqop, gpg (nur --dearmor), gpgv und dpkg-deb (tests/run-in-container.sh installiert sie).
"""
import hashlib
import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

SCRIPT = Path(__file__).parent.parent / "promote" / "promote_beta.py"
DIGEST = "sha256:" + "a" * 64


def run(args, env=None, **kw):
    return subprocess.run([sys.executable, str(SCRIPT), *args], capture_output=True, text=True,
                          env={**os.environ, **(env or {})}, **kw)


def write_list(tmp, text):
    p = tmp / "liste.txt"
    p.write_text(textwrap.dedent(text))
    return p


def build_deb(tmp, name, version, channel=None):
    root = tmp / f"build-{name}"
    (root / "DEBIAN").mkdir(parents=True)
    control = f"Package: {name}\nVersion: {version}\nArchitecture: all\nMaintainer: t <t@example.org>\nDescription: t\n"
    if channel:
        control += f"Havora-Channel: {channel}\n"
    (root / "DEBIAN" / "control").write_text(control)
    out = tmp / f"{name}_{version}_all.deb"
    subprocess.run(["dpkg-deb", "-Zgzip", "--root-owner-group", "-b", str(root), str(out)],
                   check=True, capture_output=True)
    return out


@pytest.fixture
def repo(tmp_path):
    """Quelle testing mit Suite trixie-testing, signiert mit einem Testschlüssel.

    Signiert wird mit sqop (ohne gpg-agent, der im Testcontainer keinen
    Socket anlegen darf), geprüft wie im Workflow mit gpgv."""
    key = tmp_path / "key.asc"
    key.write_bytes(subprocess.run(["sqop", "generate-key", "test@example.org"],
                                   check=True, capture_output=True).stdout)
    cert = subprocess.run(["sqop", "extract-cert"], input=key.read_bytes(), check=True,
                          capture_output=True).stdout
    keyring = tmp_path / "keyring.gpg"
    keyring.write_bytes(subprocess.run(["gpg", "--dearmor"], input=cert, check=True,
                                       capture_output=True).stdout)

    base = tmp_path / "apt"
    pool = base / "testing" / "pool" / "main"
    pool.mkdir(parents=True)
    stanzas = []
    for name, ver, ch in [("havora-core", "1.2.0", None), ("havora-books", "0.3.0", "testing")]:
        deb = build_deb(tmp_path, name, ver, ch)
        data = deb.read_bytes()
        (pool / deb.name).write_bytes(data)
        stanzas.append(f"Package: {name}\nVersion: {ver}\nArchitecture: all\n"
                       f"Filename: pool/main/{deb.name}\nSHA256: {hashlib.sha256(data).hexdigest()}\n")
    dists = base / "testing" / "dists" / "trixie-testing"
    (dists / "main" / "binary-amd64").mkdir(parents=True)
    packages = "\n".join(stanzas).encode()
    (dists / "main" / "binary-amd64" / "Packages").write_bytes(packages)
    release = ("Suite: trixie-testing\nCodename: trixie-testing\nSHA256:\n"
               f" {hashlib.sha256(packages).hexdigest()} {len(packages)} main/binary-amd64/Packages\n")
    (dists / "Release").write_text(release)
    (dists / "InRelease").write_bytes(subprocess.run(
        ["sqop", "inline-sign", "--as=clearsigned", str(key)], input=release.encode(),
        check=True, capture_output=True).stdout)
    return {"APT_BASE": base.as_uri(), "APT_KEYRING": str(keyring), "SOURCES": "testing:trixie-testing"}, base


def test_check_rejects_version_tag(tmp_path):
    liste = write_list(tmp_path, f"image havora-proxy/caddy 2.11.7 {DIGEST}\n")
    r = run(["check", str(liste)])
    assert r.returncode == 1 and "kein Linien-Tag" in r.stdout


def test_check_rejects_duplicates_and_foreign_images(tmp_path):
    r = run(["check", str(write_list(tmp_path, "deb havora-core 1 all\ndeb havora-core 2 all\n"))])
    assert r.returncode == 1 and "mehrfach" in r.stdout
    r = run(["check", str(write_list(tmp_path, f"image library/caddy 2 {DIGEST}\n"))])
    assert r.returncode == 1 and "havora-<dienst>" in r.stdout


def test_check_ok(tmp_path):
    liste = write_list(tmp_path, f"""\
        # Volllauf 123, Commit abc
        deb havora-core 1.2.0 all
        image havora-proxy/caddy 2.11 {DIGEST}
    """)
    r = run(["check", str(liste)])
    assert r.returncode == 0, r.stdout
    assert "1 Pakete, 1 Images" in r.stdout


def test_debs_fetches_verifies_and_skips_channel(tmp_path, repo):
    env, _ = repo
    out = tmp_path / "out"
    gh = tmp_path / "gh"
    liste = write_list(tmp_path, "deb havora-core 1.2.0 all\ndeb havora-books 0.3.0 all\n")
    r = run(["debs", str(liste), str(out)], env={**env, "GITHUB_OUTPUT": str(gh)})
    assert r.returncode == 0, r.stdout + r.stderr
    assert sorted(p.name for p in out.iterdir()) == ["havora-core_1.2.0_all.deb"]
    assert "havora-books 0.3.0: Havora-Channel testing" in r.stdout
    assert gh.read_text() == "debs=1\n"


def test_debs_missing_version_fails(tmp_path, repo):
    env, _ = repo
    r = run(["debs", str(write_list(tmp_path, "deb havora-core 9.9.9 all\n")), str(tmp_path / "out")], env=env)
    assert r.returncode == 1 and "nicht in" in r.stdout


def test_debs_tampered_package_fails(tmp_path, repo):
    env, base = repo
    deb = base / "testing" / "pool" / "main" / "havora-core_1.2.0_all.deb"
    deb.write_bytes(deb.read_bytes() + b"x")
    r = run(["debs", str(write_list(tmp_path, "deb havora-core 1.2.0 all\n")), str(tmp_path / "out")], env=env)
    assert r.returncode == 1 and "Hash passt nicht" in r.stdout


def test_debs_wrong_key_fails(tmp_path, repo):
    env, _ = repo
    other = tmp_path / "leer.gpg"
    other.write_bytes(b"")
    r = run(["debs", str(write_list(tmp_path, "deb havora-core 1.2.0 all\n")), str(tmp_path / "out")],
            env={**env, "APT_KEYRING": str(other)})
    assert r.returncode == 1 and "Signatur ungültig" in r.stdout


def test_images_dry_run_sets_line_tag_by_digest(tmp_path):
    log = tmp_path / "skopeo.log"
    fake = tmp_path / "skopeo"
    fake.write_text(f"#!/bin/sh\necho \"$*\" >> {log}\n")
    fake.chmod(0o755)
    liste = write_list(tmp_path, f"image havora-proxy/caddy 2.11 {DIGEST}\n")
    r = run(["images", str(liste)], env={"SKOPEO": str(fake), "DRY_RUN": "1", "POLICY": "/p.json"})
    assert r.returncode == 0, r.stdout + r.stderr
    calls = log.read_text().splitlines()
    # Digest und Signatur werden gelesen, geschrieben wird nichts
    assert any(f"registry.havora-it.de/havora-proxy/caddy@{DIGEST}" in c for c in calls)
    assert any("caddy:sha256-" + "a" * 64 + ".sig" in c for c in calls)
    assert not any(" copy " in f" {c} " for c in calls)
    assert f"docker://registry.havora-it.de/havora-proxy/caddy@{DIGEST} docker://registry.havora-it.de/havora-proxy/caddy:2.11" in r.stdout
    assert "--policy /p.json" in r.stdout
