"""promote/promote_beta.py gegen eine nachgebildete Paketquelle (file://).

Braucht sqop, gpg (nur --dearmor), gpgv und dpkg-deb (tests/run-in-container.sh installiert sie).
"""
import hashlib
import os
import re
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


def build_deb(tmp, name, version, channel=None, depends=None, files=None):
    root = tmp / f"build-{name}-{version}"
    (root / "DEBIAN").mkdir(parents=True)
    for rel, text in (files or {}).items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text)
    control = f"Package: {name}\nVersion: {version}\nArchitecture: all\nMaintainer: t <t@example.org>\nDescription: t\n"
    if channel:
        control += f"Havora-Channel: {channel}\n"
    if depends:
        control += f"Depends: {depends}\n"
    (root / "DEBIAN" / "control").write_text(control)
    out = tmp / f"{name}_{version}_all.deb"
    subprocess.run(["dpkg-deb", "-Zgzip", "--root-owner-group", "-b", str(root), str(out)],
                   check=True, capture_output=True)
    return out


# quellen.conf von havora-iso: Vorgaben für beta bzw. für testing (intern)
QUELLEN_BETA = textwrap.dedent("""\
    # Havora-Paketquelle
    APT_URI="https://apt.havora-it.de/beta"
    APT_SUITE="trixie-beta"
    APT_COMPONENTS="main"
    APT_SIGNED_BY="/usr/share/keyrings/havora-archive-keyring.gpg"
    APT_PROXY=""
    APT_UNATTENDED="yes"

    REGISTRY_MIRRORS=""
    REGISTRY_INSECURE="no"
""")
QUELLEN_TESTING = (QUELLEN_BETA.replace("https://apt.havora-it.de/beta", "http://192.168.221.6:8080/pulp/content/havora/testing")
                   .replace("trixie-beta", "trixie").replace('INSECURE="no"', 'INSECURE="yes"')
                   .replace('MIRRORS=""', 'MIRRORS="10.91.0.20"')
                   .replace("havora-archive-keyring.gpg", "bashclub-archive-keyring.gpg"))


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
    for name, ver, ch, dep in [("havora-core", "1.2.0", None, None), ("havora-books", "0.3.0", "testing", None),
                               ("havora-intern", "0.1.0", "intern", None),
                               ("havora-postgres", "0.7.0", None, "havora-core (>= 1.0), podman"),
                               ("havora-postgres", "0.7.1", None, "havora-core (>= 1.0), podman"),
                               ("havora-db", "0.7.1", None, "havora-postgres (= 0.7.1), havora-valkey | redis"),
                               ("havora-iso", "0.21.3", None, "havora-core (>= 1.0), havora-branding"),
                               ("havora-iso", "0.21.2", None, "havora-core (>= 1.0)")]:
        files = None
        if name == "havora-iso":
            files = {"etc/havora/quellen.conf": QUELLEN_BETA if ver == "0.21.3" else QUELLEN_TESTING}
        deb = build_deb(tmp_path, name, ver, ch, dep, files)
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


def test_debs_fetches_verifies_and_channel_lock(tmp_path, repo):
    """Kanal testing darf nach beta (Entscheidung 2026-12-03), andere Kanäle nicht."""
    env, _ = repo
    out = tmp_path / "out"
    gh = tmp_path / "gh"
    liste = write_list(tmp_path, "deb havora-core 1.2.0 all\ndeb havora-books 0.3.0 all\n"
                                 "deb havora-intern 0.1.0 all\n")
    r = run(["debs", str(liste), str(out)], env={**env, "GITHUB_OUTPUT": str(gh)})
    assert r.returncode == 0, r.stdout + r.stderr
    assert sorted(p.name for p in out.iterdir()) == ["havora-books_0.3.0_all.deb", "havora-core_1.2.0_all.deb"]
    assert "havora-books 0.3.0 all ← testing (Havora-Channel testing)" in r.stdout
    assert "havora-intern 0.1.0: Havora-Channel intern, bleibt draußen" in r.stdout
    assert gh.read_text() == "debs=2\n"


def test_debs_havora_iso_with_beta_sources_ok(tmp_path, repo):
    """havora-iso mit den öffentlichen Vorgaben von beta geht durch; havora-branding steht
    nicht in der Liste (kommt von der ISO) und ist ohne Versionsangabe kein Hindernis."""
    env, _ = repo
    liste = write_list(tmp_path, "deb havora-core 1.2.0 all\ndeb havora-iso 0.21.3 all\n")
    r = run(["debs", str(liste), str(tmp_path / "out")], env=env)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "havora-iso 0.21.3 all ← testing" in r.stdout


def test_debs_havora_iso_with_testing_sources_fails(tmp_path, repo):
    """Ein havora-iso mit den Vorgaben von testing (interne Quelle, Mirrors) darf nie nach beta:
    quellen.conf ist ein conffile und stellte beta-Server beim Update um."""
    env, _ = repo
    liste = write_list(tmp_path, "deb havora-core 1.2.0 all\ndeb havora-iso 0.21.2 all\n")
    r = run(["debs", str(liste), str(tmp_path / "out")], env=env)
    assert r.returncode == 1
    assert "quellen.conf APT_URI='http://192.168.221.6:8080/pulp/content/havora/testing'" in r.stdout
    assert "REGISTRY_INSECURE='yes'" in r.stdout and "REGISTRY_MIRRORS='10.91.0.20'" in r.stdout
    assert "quellen.conf passt nicht zum Kanal beta" in r.stdout


def test_debs_skips_missing_source(tmp_path, repo):
    """Eine Quelle ohne InRelease (thirdparty-testing gibt es öffentlich noch
    nicht) wird übersprungen; Pakete aus den übrigen Quellen gehen durch."""
    env, _ = repo
    env = {**env, "SOURCES": "testing:trixie-testing thirdparty-testing:trixie-testing"}
    liste = write_list(tmp_path, "deb havora-core 1.2.0 all\n")
    r = run(["debs", str(liste), str(tmp_path / "out")], env=env)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "thirdparty-testing/dists/trixie-testing/InRelease fehlt" in r.stdout
    assert "havora-core 1.2.0 all ← testing" in r.stdout


def test_debs_exact_dependency_of_list_fails(tmp_path, repo):
    """Volllauf beta 2026-12-04: havora-db 0.7.1 braucht havora-postgres (= 0.7.1),
    die Liste hatte havora-postgres 0.7.0 – Neuinstallation aus beta scheiterte."""
    env, _ = repo
    liste = write_list(tmp_path, "deb havora-core 1.2.0 all\ndeb havora-postgres 0.7.0 all\n"
                                 "deb havora-db 0.7.1 all\n")
    r = run(["debs", str(liste), str(tmp_path / "out")], env=env)
    assert r.returncode == 1, r.stdout + r.stderr
    assert "havora-db 0.7.1 braucht havora-postgres (= 0.7.1), die Liste hat havora-postgres 0.7.0" in r.stdout


def test_debs_dependencies_of_list_ok(tmp_path, repo):
    """Passende Versionen; Abhängigkeiten außerhalb der Liste (podman) und
    Alternativen bleiben außen vor."""
    env, _ = repo
    liste = write_list(tmp_path, "deb havora-core 1.2.0 all\ndeb havora-postgres 0.7.1 all\n"
                                 "deb havora-db 0.7.1 all\n")
    r = run(["debs", str(liste), str(tmp_path / "out")], env=env)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "3 Pakete geprüft" in r.stdout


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


class FakePulp:
    """Nachgebildete Pulp-API für promote_beta.py release (nur, was es braucht)."""

    def __init__(self, releases=(), components=(), upstream=True):
        self.repo = {"pulp_href": "/pulp/api/v3/repositories/deb/apt/r1/", "name": "havora-beta",
                     "latest_version_href": "/v/1/", "publish_upstream_release_fields": upstream}
        self.releases = [dict(r, pulp_href=f"/pulp/api/v3/content/deb/releases/{i}/")
                         for i, r in enumerate(releases)]
        self.components = list(components)
        self.calls = []
        self.version = 1

    def bump(self):
        self.version += 1
        self.repo["latest_version_href"] = f"/v/{self.version}/"
        return {"task": "/pulp/api/v3/tasks/t/"}

    def handle(self, method, path, query, body):
        self.calls.append((method, path, body))
        if path == "/pulp/api/v3/repositories/deb/apt/":
            return {"results": [self.repo] if query.get("name") == ["havora-beta"] else [], "next": None}
        if path == self.repo["pulp_href"]:
            return self.repo
        if path == "/pulp/api/v3/tasks/t/":
            return {"state": "completed"}
        if path == "/pulp/api/v3/content/deb/releases/" and method == "GET":
            dist = query["distribution"][0]
            return {"results": [r for r in self.releases if r["distribution"] == dist], "next": None}
        if path == "/pulp/api/v3/content/deb/releases/":
            new = {k: body[k] for k in ("distribution", "codename", "suite", "origin", "label")}
            new["pulp_href"] = f"/pulp/api/v3/content/deb/releases/{len(self.releases) + 10}/"
            self.releases.append(new)
            return self.bump()
        if path == self.repo["pulp_href"] + "modify/":
            gone = set(body.get("remove_content_units", []))
            self.releases = [r for r in self.releases if r["pulp_href"] not in gone]
            return self.bump()
        if path == self.repo["latest_version_href"]:
            # wie Pulp: Zählung je Inhaltstyp; release_components darf
            # ci-promote nicht listen (403) und wird nicht mehr gefragt
            n = len(self.components)
            return {"content_summary": {"present": {"deb.package": {"count": n}} if n else {}}}
        if path == "/pulp/api/v3/publications/deb/apt/":
            return {"task": "/pulp/api/v3/tasks/t/"}
        raise AssertionError(f"unerwartet: {method} {path}")


@pytest.fixture
def pulp_server():
    import http.server
    import json
    import threading
    import urllib.parse

    servers = []

    def start(fake):
        class H(http.server.BaseHTTPRequestHandler):
            def _do(self):
                assert self.headers["Authorization"].startswith("Basic ")
                u = urllib.parse.urlsplit(self.path)
                n = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(n)) if n else None
                out = json.dumps(fake.handle(self.command, u.path, urllib.parse.parse_qs(u.query), body)).encode()
                self.send_response(202 if self.command == "POST" else 200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(out)

            do_GET = do_POST = _do

            def log_message(self, *a):
                pass

        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        servers.append(srv)
        return {"PULP_URL": f"http://127.0.0.1:{srv.server_port}", "PULP_USER": "ci-promote",
                "PULP_PASSWORD": "x", "PULP_SIGNING_SERVICE": "/pulp/api/v3/signing-services/s/"}

    yield start
    for s in servers:
        s.shutdown()


def posts(fake):
    return [(p, b) for m, p, b in fake.calls if m == "POST"]


def test_release_creates_before_first_upload(pulp_server):
    fake = FakePulp()
    r = run(["release", "havora-beta", "trixie-beta", "havora-beta"], env=pulp_server(fake))
    assert r.returncode == 0, r.stdout + r.stderr
    (path, body), = posts(fake)  # noch keine Pakete: keine Publikation
    assert path.endswith("/content/deb/releases/")
    assert body == {"repository": fake.repo["pulp_href"], "distribution": "trixie-beta",
                    "codename": "trixie-beta", "suite": "trixie-beta", "origin": "Havora", "label": "havora-beta"}
    assert "ersten Publikation" in r.stdout


def test_release_replaces_default_and_republishes(pulp_server):
    fake = FakePulp(releases=[{"distribution": "trixie-beta", "codename": "trixie-beta", "suite": "trixie-beta",
                               "origin": None, "label": None}],
                    components=[{"distribution": "trixie-beta", "component": "main"}])
    r = run(["release", "havora-beta", "trixie-beta", "havora-beta"], env=pulp_server(fake))
    assert r.returncode == 0, r.stdout + r.stderr
    paths = [p for p, _ in posts(fake)]
    assert paths == ["/pulp/api/v3/content/deb/releases/", fake.repo["pulp_href"] + "modify/",
                     "/pulp/api/v3/publications/deb/apt/"]
    assert [(x["origin"], x["label"]) for x in fake.releases] == [("Havora", "havora-beta")]
    assert posts(fake)[2][1]["signing_service"] == "/pulp/api/v3/signing-services/s/"


def test_release_idempotent(pulp_server):
    fake = FakePulp(releases=[{"distribution": "trixie-beta", "codename": "trixie-beta", "suite": "trixie-beta",
                               "origin": "Havora", "label": "havora-beta"}])
    r = run(["release", "havora-beta", "trixie-beta", "havora-beta"], env=pulp_server(fake))
    assert r.returncode == 0 and "(vorhanden)" in r.stdout
    assert posts(fake) == []


def test_release_dry_run_writes_nothing(pulp_server):
    fake = FakePulp()
    r = run(["release", "havora-beta", "trixie-beta", "havora-beta"], env={**pulp_server(fake), "DRY_RUN": "1"})
    assert r.returncode == 0 and "PROBE" in r.stdout
    assert posts(fake) == []


def test_release_refuses_without_upstream_fields(pulp_server):
    fake = FakePulp(upstream=False)
    r = run(["release", "havora-beta", "trixie-beta", "havora-beta"], env=pulp_server(fake))
    assert r.returncode == 1 and "publish_upstream_release_fields" in r.stdout


def test_pruefen_checks_origin_label_and_index(tmp_path, repo):
    env, base = repo
    src = tmp_path / "src"
    src.mkdir()
    pool = base / "testing" / "pool" / "main"
    (src / "havora-core_1.2.0_all.deb").write_bytes((pool / "havora-core_1.2.0_all.deb").read_bytes())
    fast = {**env, "PRUEFEN_VERSUCHE": "1"}
    # Quelle der Fixture hat weder Origin noch Label
    r = run(["pruefen", str(src), "testing", "trixie-testing", "havora-testing"], env=fast)
    assert r.returncode == 1 and "Origin None" in r.stdout
    key = tmp_path / "key.asc"
    dists = base / "testing" / "dists" / "trixie-testing"
    release = "Origin: Havora\nLabel: havora-testing\n" + (dists / "Release").read_text()
    (dists / "InRelease").write_bytes(subprocess.run(
        ["sqop", "inline-sign", "--as=clearsigned", str(key)], input=release.encode(),
        check=True, capture_output=True).stdout)
    r = run(["pruefen", str(src), "testing", "trixie-testing", "havora-testing"], env=fast)
    assert r.returncode == 0, r.stdout + r.stderr
    (src / "havora-x_9_all.deb").write_bytes(build_deb(tmp_path, "havora-x", "9").read_bytes())
    r = run(["pruefen", str(src), "testing", "trixie-testing", "havora-testing"], env=fast)
    assert r.returncode == 1 and "fehlt: havora-x 9 all" in r.stdout


def test_skopeo_retries_transient_errors(tmp_path):
    """Registry bricht TLS ab: skopeo wird wiederholt, zweiter Versuch gelingt."""
    import importlib.util
    import os
    spec = importlib.util.spec_from_file_location("pb", os.path.join(os.path.dirname(__file__), "..", "promote", "promote_beta.py"))
    pb = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(pb)
    count = tmp_path / "n"
    fake = tmp_path / "skopeo"
    fake.write_text(f"#!/bin/sh\necho x >> {count}\n[ $(wc -l < {count}) -ge 2 ] && echo ok && exit 0\n"
                    "echo 'tls: server did not echo the legacy session ID' >&2; exit 1\n")
    fake.chmod(0o755)
    env = {"SKOPEO": str(fake), "SKOPEO_TRIES": "3"}
    old = {k: os.environ.get(k) for k in env}
    os.environ.update(env)
    pb.time.sleep = lambda s: None
    try:
        assert pb.skopeo("copy", "a", "b", write=True).strip() == "ok"
    finally:
        for k, v in old.items():
            os.environ.pop(k) if v is None else os.environ.__setitem__(k, v)
    assert count.read_text().count("x") == 2


# --- entfernen: alte, verwundbare Stände aus beta nehmen -------------------

class FakeRemoval:
    """Pulp (Pakete, Suite-Zuordnungen) und Registry für promote_beta.py entfernen."""

    def __init__(self, packages, prc_forbidden=False, tags=None, delete_status=202):
        self.repo = {"pulp_href": "/pulp/api/v3/repositories/deb/apt/r1/", "name": "havora-beta",
                     "latest_version_href": "/v/1/"}
        self.packages = [{"package": n, "version": v, "architecture": a,
                          "pulp_href": f"/pulp/api/v3/content/deb/packages/{i}/"}
                         for i, (n, v, a) in enumerate(packages)]
        self.prc_forbidden = prc_forbidden
        self.tags = dict(tags or {})
        self.delete_status = delete_status
        self.calls = []

    def handle(self, method, path, query, body):
        self.calls.append((method, path, body))
        q = {k: v[0] for k, v in query.items()}
        if path == "/pulp/api/v3/repositories/deb/apt/":
            return 200, {"results": [self.repo] if q.get("name") == "havora-beta" else [], "next": None}
        if path == self.repo["pulp_href"]:
            return 200, self.repo
        if path == "/pulp/api/v3/content/deb/packages/":
            hit = [p for p in self.packages if all(p[k] == q[k] for k in ("package", "version", "architecture")
                                                   if k in q)]
            return 200, {"results": hit, "next": None}
        if path == "/pulp/api/v3/content/deb/package_release_components/":
            if self.prc_forbidden:
                return 403, {"detail": "forbidden"}
            return 200, {"results": [{"pulp_href": q["package"] + "prc/"}], "next": None}
        if path == self.repo["pulp_href"] + "modify/":
            gone = set(body["remove_content_units"])
            self.packages = [p for p in self.packages if p["pulp_href"] not in gone]
            return 202, {"task": "/pulp/api/v3/tasks/t/"}
        if path == "/pulp/api/v3/tasks/t/":
            return 200, {"state": "completed"}
        if path == "/pulp/api/v3/publications/deb/apt/":
            return 202, {"task": "/pulp/api/v3/tasks/t/"}
        m = re.match(r"^/v2/(.+)/manifests/([^/]+)$", path)
        if m:
            ref = f"{m.group(1)}:{m.group(2)}"
            if ref not in self.tags:
                return 404, None
            if method == "DELETE":
                if self.delete_status in (200, 202):
                    del self.tags[ref]
                return self.delete_status, None
            return 200, None
        raise AssertionError(f"unerwartet: {method} {path}")


@pytest.fixture
def removal_server():
    import http.server
    import json
    import threading
    import urllib.parse

    servers = []

    def start(fake):
        class H(http.server.BaseHTTPRequestHandler):
            def _do(self):
                u = urllib.parse.urlsplit(self.path)
                n = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(n)) if n else None
                status, out = fake.handle(self.command, u.path, urllib.parse.parse_qs(u.query), body)
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Docker-Content-Digest", DIGEST)
                data = json.dumps(out).encode() if out is not None else b""
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                if self.command != "HEAD":
                    self.wfile.write(data)

            do_GET = do_POST = do_HEAD = do_DELETE = _do

            def log_message(self, *a):
                pass

        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        servers.append(srv)
        url = f"http://127.0.0.1:{srv.server_port}"
        return {"PULP_URL": url, "PULP_USER": "ci-promote", "PULP_PASSWORD": "x",
                "PULP_SIGNING_SERVICE": "/pulp/api/v3/signing-services/s/", "REGISTRY_URL": url,
                "REGISTRY_USER": "ci", "REGISTRY_PASSWORD": "y"}

    yield start
    for s in servers:
        s.shutdown()


def removal_lists(tmp_path, text):
    beta = tmp_path / "freigaben" / "beta"
    (beta / "entfernen").mkdir(parents=True)
    (beta / "basis.txt").write_text(f"deb havora-mail 0.59.2 all\nimage havora-mail/bulwark 1.23 {DIGEST}\n")
    p = beta / "entfernen" / "liste.txt"
    p.write_text(textwrap.dedent(text))
    return p, {"FREIGABEN_ROOT": str(tmp_path)}


MAIL = [("havora-mail", "0.52.2", "all"), ("havora-mail", "0.52.6", "all"), ("havora-mail", "0.59.2", "all")]


def test_entfernen_removes_packages_prcs_and_tag(tmp_path, removal_server):
    liste, env = removal_lists(tmp_path, """\
        basis freigaben/beta/basis.txt
        deb havora-mail 0.52.2 all
        deb havora-mail 0.52.6 all
        tag havora-mail/bulwark 1.22
    """)
    fake = FakeRemoval(MAIL, tags={"havora-mail/bulwark:1.22": DIGEST, "havora-mail/bulwark:1.22.2": DIGEST})
    r = run(["entfernen", str(liste)], env={**env, **removal_server(fake)})
    assert r.returncode == 0, r.stdout + r.stderr
    modify = [b for m, p, b in fake.calls if p.endswith("/modify/")]
    assert modify == [{"remove_content_units": [
        "/pulp/api/v3/content/deb/packages/0/", "/pulp/api/v3/content/deb/packages/0/prc/",
        "/pulp/api/v3/content/deb/packages/1/", "/pulp/api/v3/content/deb/packages/1/prc/"]}]
    pub = [b for m, p, b in fake.calls if p == "/pulp/api/v3/publications/deb/apt/"]
    assert pub and pub[0]["signing_service"] == "/pulp/api/v3/signing-services/s/" and pub[0]["structured"]
    assert [p["version"] for p in fake.packages] == ["0.59.2"]
    # nur der Linien-Tag, der Versions-Tag desselben Digests bleibt
    assert list(fake.tags) == ["havora-mail/bulwark:1.22.2"]
    assert ("DELETE", "/v2/havora-mail/bulwark/manifests/1.22", None) in fake.calls


def test_entfernen_dry_run_writes_nothing(tmp_path, removal_server):
    liste, env = removal_lists(tmp_path, """\
        basis freigaben/beta/basis.txt
        deb havora-mail 0.52.2 all
        tag havora-mail/bulwark 1.22
    """)
    fake = FakeRemoval(MAIL, tags={"havora-mail/bulwark:1.22": DIGEST})
    r = run(["entfernen", str(liste)], env={**env, **removal_server(fake), "DRY_RUN": "1"})
    assert r.returncode == 0, r.stdout + r.stderr
    assert "PROBE" in r.stdout
    assert [m for m, *_ in fake.calls if m in ("POST", "DELETE")] == []


def test_entfernen_prc_forbidden_warns_and_removes_packages(tmp_path, removal_server):
    liste, env = removal_lists(tmp_path, "basis freigaben/beta/basis.txt\ndeb havora-mail 0.52.2 all\n")
    fake = FakeRemoval(MAIL, prc_forbidden=True)
    r = run(["entfernen", str(liste)], env={**env, **removal_server(fake)})
    assert r.returncode == 0, r.stdout + r.stderr
    assert "403" in r.stdout
    assert [b for m, p, b in fake.calls if p.endswith("/modify/")] == [
        {"remove_content_units": ["/pulp/api/v3/content/deb/packages/0/"]}]


def test_entfernen_refuses_newest_version(tmp_path, removal_server):
    liste, env = removal_lists(tmp_path, "basis freigaben/beta/basis.txt\ndeb havora-mail 0.52.6 all\n")
    fake = FakeRemoval(MAIL[:2])
    r = run(["entfernen", str(liste)], env={**env, **removal_server(fake)})
    assert r.returncode == 1 and "keine neuere Version" in r.stdout
    assert [m for m, *_ in fake.calls if m == "POST"] == []


@pytest.mark.parametrize("line, msg", [
    ("deb havora-mail 0.59.2 all", "Basisliste"),
    ("tag havora-mail/bulwark 1.23", "Basisliste"),
    ("tag havora-mail/bulwark 1.22.2", "nur Linien-Tags"),
])
def test_entfernen_refuses_basis_and_version_tags(tmp_path, line, msg):
    liste, env = removal_lists(tmp_path, f"basis freigaben/beta/basis.txt\n{line}\n")
    r = run(["entfernen", str(liste)], env={**env, "DRY_RUN": "1"})
    assert r.returncode == 1 and msg in r.stdout


def test_entfernen_needs_basis(tmp_path):
    liste, env = removal_lists(tmp_path, "deb havora-mail 0.52.2 all\n")
    r = run(["entfernen", str(liste)], env={**env, "DRY_RUN": "1"})
    assert r.returncode == 1 and "basis" in r.stdout


def test_entfernen_delete_forbidden_explains(tmp_path, removal_server):
    liste, env = removal_lists(tmp_path, "basis freigaben/beta/basis.txt\ntag havora-mail/bulwark 1.22\n")
    fake = FakeRemoval(MAIL, tags={"havora-mail/bulwark:1.22": DIGEST}, delete_status=403)
    r = run(["entfernen", str(liste)], env={**env, **removal_server(fake)})
    assert r.returncode == 1 and "Recht" in r.stdout and "delete" in r.stdout
