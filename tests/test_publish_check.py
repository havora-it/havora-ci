"""publish/check.sh gegen eine nachgebildete Pulp-API (curl-Attrappe).

Braucht dpkg-deb und jq (tests/run-in-container.sh installiert sie).
"""
import hashlib
import json
import os
import subprocess
import textwrap
from pathlib import Path

CHECK = Path(__file__).parent.parent / "publish" / "check.sh"
API = "http://pulp.test/pulp/api/v3"
REPO = "/pulp/api/v3/repositories/deb/apt/r1/"
LV = REPO + "versions/7/"
PKG = "/pulp/api/v3/content/deb/packages/p1/"

# Ersetzt curl: Antwort aus routes.json über den ersten passenden Teilstring
# der URL, unbekannte URL = Fehler wie curl -f
FAKE_CURL = textwrap.dedent("""\
    #!/usr/bin/env python3
    import json, os, sys
    url = sys.argv[-1]
    with open(os.environ["FAKE_ROUTES"]) as f:
        routes = json.load(f)
    with open(os.environ["FAKE_LOG"], "a") as f:
        f.write(url + "\\n")
    for part, body in routes:
        if part in url:
            sys.stdout.write(body if isinstance(body, str) else json.dumps(body))
            sys.exit(0)
    sys.exit(22)
""")


def build_deb(tmp, name, version, payload="a", channel=None):
    root = tmp / f"build-{name}-{version}-{payload}"
    (root / "DEBIAN").mkdir(parents=True)
    (root / "DEBIAN" / "control").write_text(
        f"Package: {name}\nVersion: {version}\nArchitecture: all\n"
        + (f"Havora-Channel: {channel}\n" if channel else "")
        + "Maintainer: t <t@example.org>\nDescription: t\n")
    (root / "usr" / "share").mkdir(parents=True)
    (root / "usr" / "share" / "payload").write_text(payload)
    deb = tmp / f"{name}_{version}_all.deb"
    subprocess.run(["dpkg-deb", "--root-owner-group", "-Zgzip", "--build", str(root), str(deb)],
                   check=True, capture_output=True)
    return deb


def routes(published=None, repo="havora-testing"):
    """published: (name, version, sha256) in der aktuellen Repository-Version."""
    r = []
    if published:
        name, version, sha = published
        r.append((f"package={name}&version={version}&",
                  {"results": [{"pulp_href": PKG, "sha256": sha}]}))
    r += [
        ("raw/tag/v1/pulp-publish/action.yml", "inputs:\n  deb-repository: {}\n"),
        (f"/repositories/deb/apt/?name={repo}",
         {"results": [{"pulp_href": REPO, "latest_version_href": LV}]}),
        ("/repositories/deb/apt/?name=", {"results": []}),
        ("/publications/deb/apt/", {"results": [{"repository_version": LV}]}),
        ("/content/deb/packages/", {"results": []}),
    ]
    return r


def run(tmp, debs, route_list, **env):
    bindir = tmp / "bin"
    bindir.mkdir(exist_ok=True)
    (bindir / "curl").write_text(FAKE_CURL)
    (bindir / "curl").chmod(0o755)
    (tmp / "routes.json").write_text(json.dumps(route_list))
    out = tmp / "out"
    full_env = dict(os.environ, PATH=f"{bindir}:{os.environ['PATH']}",
                    FAKE_ROUTES=str(tmp / "routes.json"), FAKE_LOG=str(tmp / "requests.log"),
                    PULP_URL="http://pulp.test", PULP_USER="u", PULP_PASSWORD="p",
                    PULP_SIGNING_SERVICE="/s/", OUT=str(out),
                    PACKAGES=" ".join(str(d) for d in debs), GITHUB_OUTPUT=str(tmp / "output"))
    full_env.update(env)
    p = subprocess.run(["bash", str(CHECK)], env=full_env, capture_output=True, text=True)
    output = (tmp / "output").read_text() if (tmp / "output").exists() else ""
    copied = sorted(f.name for f in out.iterdir()) if out.exists() else []
    return p, output, copied


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_new_version_is_published(tmp_path):
    deb = build_deb(tmp_path, "havora-x", "1.1.0")
    p, output, copied = run(tmp_path, [deb], routes(("havora-x", "1.0.0", "0" * 64)))
    assert p.returncode == 0, p.stdout + p.stderr
    assert output == "publish=true\n"
    assert copied == [deb.name]


def test_same_version_same_bytes_is_skipped(tmp_path):
    deb = build_deb(tmp_path, "havora-x", "1.0.0")
    p, output, copied = run(tmp_path, [deb], routes(("havora-x", "1.0.0", sha(deb))))
    assert p.returncode == 0, p.stdout + p.stderr
    assert output == "publish=false\n"
    assert copied == []
    assert "::notice::havora-x_1.0.0_all liegt schon" in p.stdout


def test_same_version_other_bytes_is_skipped_with_warning(tmp_path):
    deb = build_deb(tmp_path, "havora-x", "1.0.0")
    p, output, copied = run(tmp_path, [deb], routes(("havora-x", "1.0.0", "0" * 64)))
    assert p.returncode == 0, p.stdout + p.stderr
    assert output == "publish=false\n"
    assert copied == []
    assert "::warning::havora-x_1.0.0_all liegt schon" in p.stdout


def test_mixed_only_new_package_is_copied(tmp_path):
    old = build_deb(tmp_path, "havora-x", "1.0.0")
    new = build_deb(tmp_path, "havora-y", "2.0.0")
    p, output, copied = run(tmp_path, [old, new], routes(("havora-x", "1.0.0", sha(old))))
    assert p.returncode == 0, p.stdout + p.stderr
    assert output == "publish=true\n"
    assert copied == [new.name]


def test_unknown_repository_fails(tmp_path):
    deb = build_deb(tmp_path, "havora-x", "1.0.0")
    p, output, _ = run(tmp_path, [deb], routes(), DEB_REPOSITORY="gibt-es-nicht")
    assert p.returncode == 1
    assert "nicht gefunden" in p.stdout
    assert output == ""


def test_pulp_unreachable_fails(tmp_path):
    deb = build_deb(tmp_path, "havora-x", "1.0.0")
    no_api = [r for r in routes() if not r[0].startswith("/")]
    p, output, _ = run(tmp_path, [deb], no_api)
    assert p.returncode == 1
    assert "Pulp nicht erreichbar" in p.stdout
    assert output == ""


def test_testing_only_package_goes_to_testing(tmp_path):
    deb = build_deb(tmp_path, "havora-books", "0.1.0", channel="testing")
    p, output, copied = run(tmp_path, [deb], routes())
    assert p.returncode == 0, p.stdout + p.stderr
    assert output == "publish=true\n"
    assert copied == [deb.name]


def test_testing_only_package_never_elsewhere(tmp_path):
    deb = build_deb(tmp_path, "havora-books", "0.1.0", channel="testing")
    other = build_deb(tmp_path, "havora-x", "1.0.0")
    p, output, copied = run(tmp_path, [other, deb], routes(), DEB_REPOSITORY="havora-stable")
    assert p.returncode == 1
    assert "::error::havora-books_0.1.0_all.deb: nur für havora-testing oder havora-beta" in p.stdout
    assert copied == []
    assert output == ""


def test_testing_only_package_may_go_to_beta(tmp_path):
    """Entscheidung 2026-12-03: Testmodule in die Beta, nie nach stable."""
    deb = build_deb(tmp_path, "havora-books", "0.1.0", channel="testing")
    p, output, copied = run(tmp_path, [deb], routes(repo="havora-beta"), DEB_REPOSITORY="havora-beta")
    assert p.returncode == 0, p.stdout + p.stderr
    assert copied == [deb.name]


def test_other_channel_not_to_beta(tmp_path):
    deb = build_deb(tmp_path, "havora-x", "0.1.0", channel="intern")
    p, output, copied = run(tmp_path, [deb], routes(repo="havora-beta"), DEB_REPOSITORY="havora-beta")
    assert p.returncode == 1
    assert "::error::havora-x_0.1.0_all.deb: nur für havora-intern" in p.stdout
    assert copied == []
