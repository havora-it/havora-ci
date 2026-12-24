"""publish/urgency.py: Kennzeichnung Havora-Urgency aus dem changelog (ADR 0058, Nachtrag 2026-12-24)."""
import gzip
import hashlib
import subprocess
import sys
from pathlib import Path

import pytest

from test_publish_check import routes, run

URGENCY = Path(__file__).parent.parent / "publish" / "urgency.py"


def build(tmp, name, version, urgency="medium", body="  * Änderung", compression="xz", doc=True, extra=""):
    root = tmp / f"build-{name}-{version}-{urgency}-{compression}"
    (root / "DEBIAN").mkdir(parents=True)
    (root / "DEBIAN" / "control").write_text(
        f"Package: {name}\nVersion: {version}\nArchitecture: all\n{extra}"
        "Maintainer: t <t@example.org>\nDescription: t\n kurz\n")
    (root / "DEBIAN" / "postinst").write_text("#!/bin/sh\nexit 0\n")
    (root / "DEBIAN" / "postinst").chmod(0o755)
    if doc:
        d = root / "usr" / "share" / "doc" / name
        d.mkdir(parents=True)
        text = (f"{name} ({version}) unstable; urgency={urgency}\n\n{body}\n\n"
                " -- T <t@example.org>  Thu, 24 Dec 2026 10:00:00 +0100\n\n"
                f"{name} (0.0.1) unstable; urgency=high\n\n  * alt\n\n"
                " -- T <t@example.org>  Wed, 23 Dec 2026 10:00:00 +0100\n")
        with gzip.open(d / "changelog.Debian.gz", "wt") as f:
            f.write(text)
    deb = tmp / f"{name}_{version}_all.deb"
    subprocess.run(["dpkg-deb", "--root-owner-group", f"-Z{compression}", "--build", str(root), str(deb)],
                   check=True, capture_output=True)
    return deb


def field(deb, name="Havora-Urgency"):
    return subprocess.run(["dpkg-deb", "-f", str(deb), name], capture_output=True, text=True).stdout.strip()


def data_hash(deb):
    out = subprocess.run(["dpkg-deb", "--fsys-tarfile", str(deb)], capture_output=True, check=True).stdout
    return hashlib.sha256(out).hexdigest()


def stamp(tmp, *debs, cwd=None):
    p = subprocess.run([sys.executable, str(URGENCY), str(tmp / "out"), *map(str, debs)],
                       capture_output=True, text=True, cwd=cwd or tmp)
    return p, p.stdout.splitlines()


@pytest.mark.parametrize("compression", ["xz", "gzip", "none"])
def test_high_gets_field_data_unchanged(tmp_path, compression):
    deb = build(tmp_path, "havora-mail", "0.57.0", "high", compression=compression)
    p, paths = stamp(tmp_path, deb)
    assert p.returncode == 0, p.stderr
    out = Path(paths[0])
    assert out.parent == tmp_path / "out" and out.name == deb.name
    assert field(out) == "high"
    assert field(deb) == ""
    assert data_hash(out) == data_hash(deb)
    # Übrige Steuerdaten bleiben (Beschreibung mehrzeilig, postinst ausführbar)
    assert field(out, "Description") == "t\n kurz"
    info = subprocess.run(["dpkg-deb", "-I", str(out)], capture_output=True, text=True, check=True).stdout
    assert "postinst" in info
    assert "Havora-Urgency: high im Paketindex" in p.stderr


def test_reproducible(tmp_path):
    deb = build(tmp_path, "havora-mail", "0.57.0", "high")
    _, first = stamp(tmp_path, deb)
    a = Path(first[0]).read_bytes()
    _, second = stamp(tmp_path, deb)
    assert Path(second[0]).read_bytes() == a


@pytest.mark.parametrize("urgency", ["emergency", "critical"])
def test_higher_urgencies_count(tmp_path, urgency):
    deb = build(tmp_path, "havora-mail", "0.57.0", urgency)
    _, paths = stamp(tmp_path, deb)
    assert field(paths[0]) == "high"


def test_medium_unchanged_only_top_entry_counts(tmp_path):
    """Ein älterer Eintrag mit urgency=high zählt nicht: Die Kennzeichnung gilt der Version."""
    deb = build(tmp_path, "havora-mail", "0.57.0", "medium")
    p, paths = stamp(tmp_path, deb)
    assert paths == [str(deb)]
    assert not (tmp_path / "out").exists()
    assert "::warning::" not in p.stderr


def test_cve_without_high_warns(tmp_path):
    deb = build(tmp_path, "havora-mail", "0.57.0", "medium", body="  * Bulwark 1.23 (GHSA-r95c-92m9-gxcj)")
    p, paths = stamp(tmp_path, deb)
    assert paths == [str(deb)]
    assert "::warning::havora-mail_0.57.0_all.deb: changelog 0.57.0 nennt GHSA-r95c-92m9-gxcj" in p.stderr


def test_already_set_unchanged(tmp_path):
    deb = build(tmp_path, "havora-mail", "0.57.0", "high", extra="Havora-Urgency: high\n")
    _, paths = stamp(tmp_path, deb)
    assert paths == [str(deb)]


def test_without_doc_uses_debian_changelog_of_same_version(tmp_path):
    deb = build(tmp_path, "havora-x", "1.2.0", doc=False, extra="Source: havora-src\n")
    (tmp_path / "debian").mkdir()
    (tmp_path / "debian" / "changelog").write_text(
        "havora-src (1.2.0) unstable; urgency=high\n\n  * CVE-2026-1234\n\n"
        " -- T <t@example.org>  Thu, 24 Dec 2026 10:00:00 +0100\n")
    _, paths = stamp(tmp_path, deb)
    assert field(paths[0]) == "high"
    # Andere Version im Checkout: keine Kennzeichnung
    (tmp_path / "debian" / "changelog").write_text(
        "havora-src (1.3.0) unstable; urgency=high\n\n  * x\n\n"
        " -- T <t@example.org>  Thu, 24 Dec 2026 10:00:00 +0100\n")
    p, paths = stamp(tmp_path, deb)
    assert paths == [str(deb)]
    assert "kein changelog gefunden" in p.stderr


def test_check_publishes_stamped_copy(tmp_path):
    deb = build(tmp_path, "havora-mail", "0.57.0", "high")
    p, output, copied = run(tmp_path, [deb], routes())
    assert p.returncode == 0, p.stdout + p.stderr
    assert output == "publish=true\n" and copied == [deb.name]
    assert field(tmp_path / "out" / deb.name) == "high"


def test_check_same_stamped_bytes_skipped(tmp_path):
    """Zweites Ziel bzw. erneuter Lauf: gleiche gekennzeichnete Bytes → übersprungen."""
    deb = build(tmp_path, "havora-mail", "0.57.0", "high")
    _, paths = stamp(tmp_path, deb)
    digest = hashlib.sha256(Path(paths[0]).read_bytes()).hexdigest()
    p, output, copied = run(tmp_path, [deb], routes(("havora-mail", "0.57.0", digest)))
    assert p.returncode == 0, p.stdout + p.stderr
    assert output == "publish=false\n" and copied == []


def test_check_promote_keeps_bytes(tmp_path):
    deb = build(tmp_path, "havora-mail", "0.57.0", "high")
    p, _, copied = run(tmp_path, [deb], routes(), URGENCY_STAMP="0")
    assert p.returncode == 0, p.stdout + p.stderr
    assert (tmp_path / "out" / deb.name).read_bytes() == deb.read_bytes()
