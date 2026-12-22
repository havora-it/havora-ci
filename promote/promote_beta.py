#!/usr/bin/env python3
"""Freigabe in den Kanal beta (havora-infra, Bauplan Abschnitt 3).

Eingabe ist eine Freigabeliste aus einem bestandenen Volllauf, eine Zeile je
Eintrag (Kommentare mit #):

    deb   <paket> <version> <arch>
    image <havora-dienst/komponente> <linien-tag> sha256:<digest>

Befehle:
    check  LISTE        nur Format prüfen
    debs   LISTE OUT    Pakete aus /testing bzw. /thirdparty-testing holen und
                        prüfen (InRelease mit gpgv, Hash der Packages-Datei,
                        Hash des Pakets); Pakete mit Havora-Channel testing
                        oder beta dürfen mit (Entscheidung 2026-12-03), mit
                        anderem Kanal bleiben sie draußen (Kanal-Sperre).
                        Hochladen nach havora-beta (Suite trixie-beta)
                        übernimmt danach publish/check.sh + pulp-publish.
                        Pakete mit /etc/havora/quellen.conf (havora-iso)
                        müssen die öffentliche Quelle des Kanals beta tragen
                        (APT_URI BETA_APT_URI, Suite trixie-beta, Havora-
                        Schlüssel, ohne Proxy, Mirrors und unsichere
                        Registry): Die Datei ist ein conffile, ein Paket mit
                        den Vorgaben von testing stellte beta-Server beim
                        Update auf die interne Quelle um.
                        Abhängigkeiten zwischen den Paketen der Liste
                        (Depends, Pre-Depends mit Versionsangabe) müssen mit
                        den Versionen der Liste erfüllbar sein, sonst
                        scheitert eine Neuinstallation aus beta.
    images LISTE        Linien-Tags in der Registry auf die Digests der Liste
                        setzen (skopeo copy mit Signaturprüfung per policy.json)
    images-pruefen LISTE  nur prüfen, dass Digest und Signatur in der Registry
                        liegen (vor dem Veröffentlichen der Pakete)
    pruefen DIR PFAD SUITE LABEL
                        von außen prüfen: APT_BASE/PFAD/dists/SUITE/InRelease
                        mit gpgv, Origin „Havora“, Label LABEL, und jedes Paket
                        aus DIR (die freigegebenen .deb) steht im Index
    entfernen LISTE     alte, verwundbare Stände aus beta nehmen (Liste unter
                        freigaben/beta/entfernen/): Paketversionen aus dem
                        Pulp-Repository havora-beta entfernen und neu
                        veröffentlichen, Linien-Tags in der Registry löschen
                        (DELETE auf den Tag, der Digest und seine Versions-
                        Tags bleiben). Verweigert, was in der Basisliste
                        (Zeile „basis“) steht, und das Entfernen der
                        neuesten Version eines Pakets.
    entfernt-pruefen LISTE  von außen prüfen: keine der Versionen steht mehr
                        im Index von APT_BASE/beta (gpgv), jeder Tag liefert
                        404
    release REPO DIST LABEL
                        im Pulp-Repository REPO für die Suite DIST Release-
                        Inhalt mit Origin „Havora“ und Label LABEL sicherstellen
                        (wie havora-infra havora-pulp-init): fehlt er, anlegen,
                        abweichenden Release-Inhalt derselben Suite entfernen
                        und – falls die Suite schon Pakete hat – neu
                        veröffentlichen. Idempotent.

Umgebung:
    APT_BASE      Basis der Paketquelle (Standard https://apt.havora-it.de)
    SOURCES       Quellen „pfad:suite …“ (Standard „testing:trixie-testing
                  thirdparty-testing:trixie-testing“)
    APT_KEYRING   Schlüsselbund für gpgv (Pflicht für debs)
    BETA_APT_URI  öffentliche Quelle des Kanals beta in quellen.conf
                  (Standard https://apt.havora-it.de/beta)
    REGISTRY      Standard registry.havora-it.de
    POLICY        policy.json mit der cosign-Regel (Standard
                  $HAVORA_POLICY_PRODUCTION bzw. /etc/havora-ci/policy-production.json)
    REGISTRY_USER, REGISTRY_PASSWORD  Zugang zum Setzen der Tags
    PULP_URL, PULP_USER, PULP_PASSWORD  Pulp-API (für release; Rechte des
                  Repository-Owners reichen, kein Admin)
    PULP_SIGNING_SERVICE  pulp_href des Signing Service (für release)
    DRY_RUN=1     nichts schreiben, nur anzeigen
    SKOPEO        Programm (Standard skopeo)
"""
import base64
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request

NAME = re.compile(r"^[a-z0-9][a-z0-9+.-]+$")
VERSION = re.compile(r"^[A-Za-z0-9.+~:-]+$")
ARCH = re.compile(r"^(all|amd64|arm64)$")
IMAGE = re.compile(r"^havora-[a-z0-9-]+/[a-z0-9][a-z0-9._-]*$")
# Linien-Tag (2.11, 17, v2.1), nie ein Versions-Tag mit Patch-Stand: die
# sind unveränderlich und gehören der CI
LINE = re.compile(r"^v?[0-9]+(\.[0-9]+)?$")
DIGEST = re.compile(r"^sha256:[0-9a-f]{64}$")


def fail(msg):
    print(f"::error::{msg}")
    sys.exit(1)


def parse(path):
    debs, images = [], []
    with open(path, encoding="utf-8") as f:
        for n, raw in enumerate(f, 1):
            line = raw.split("#", 1)[0].strip()
            if not line:
                continue
            parts = line.split()
            where = f"{path}:{n}"
            if parts[0] == "deb" and len(parts) == 4:
                _, name, ver, arch = parts
                if not (NAME.match(name) and VERSION.match(ver) and ARCH.match(arch)):
                    fail(f"{where}: ungültige Paketzeile: {line}")
                debs.append((name, ver, arch))
            elif parts[0] == "image" and len(parts) == 4:
                _, name, tag, digest = parts
                if not IMAGE.match(name):
                    fail(f"{where}: Image muss havora-<dienst>/<komponente> heißen: {name}")
                if not LINE.match(tag):
                    fail(f"{where}: {tag} ist kein Linien-Tag (Versions-Tags sind unveränderlich)")
                if not DIGEST.match(digest):
                    fail(f"{where}: ungültiger Digest: {digest}")
                images.append((name, tag, digest))
            else:
                fail(f"{where}: unbekannte Zeile: {line}")
    if len({(n, a) for n, _, a in debs}) != len(debs):
        fail(f"{path}: ein Paket steht mehrfach in der Liste")
    if len({(n, t) for n, t, _ in images}) != len(images):
        fail(f"{path}: ein Linien-Tag steht mehrfach in der Liste")
    if not debs and not images:
        fail(f"{path}: leere Freigabeliste")
    return debs, images


def fetch(url):
    req = urllib.request.Request(url, headers={"User-Agent": "havora-promote/1"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return r.read()


def verified_release(base, path, suite, keyring):
    """InRelease holen, mit gpgv prüfen, geprüften Text zurückgeben."""
    data = fetch(f"{base}/{path}/dists/{suite}/InRelease")
    with tempfile.NamedTemporaryFile() as f:
        f.write(data)
        f.flush()
        r = subprocess.run(["gpgv", "--keyring", keyring, "--output", "-", f.name],
                           capture_output=True)
    if r.returncode:
        fail(f"{path}/dists/{suite}/InRelease: Signatur ungültig ({r.stderr.decode(errors='replace').strip()})")
    return r.stdout.decode()


def release_hashes(text):
    hashes, in_sha = {}, False
    for line in text.splitlines():
        if not line.startswith(" "):
            in_sha = line.startswith("SHA256:")
            continue
        if in_sha:
            h, _, name = line.split()
            hashes[name] = h
    return hashes


def packages_index(base, path, suite, keyring, arches):
    """{(name, version, arch): (Filename, SHA256)} einer Quelle."""
    hashes = release_hashes(verified_release(base, path, suite, keyring))
    index = {}
    for arch in arches:
        rel = f"main/binary-{arch}/Packages"
        if rel not in hashes:
            continue
        data = fetch(f"{base}/{path}/dists/{suite}/{rel}")
        if hashlib.sha256(data).hexdigest() != hashes[rel]:
            fail(f"{path}/dists/{suite}/{rel}: Hash passt nicht zu InRelease")
        for stanza in data.decode().split("\n\n"):
            fields = dict(re.findall(r"^([A-Za-z0-9-]+): (.*)$", stanza, re.M))
            if "Package" in fields:
                key = (fields["Package"], fields["Version"], fields["Architecture"])
                index[key] = (fields["Filename"], fields["SHA256"], path)
    return index


def relations(text):
    """Beziehungen eines Depends-Felds ohne Alternativen: [(name, op, version)].

    op und version sind None ohne Versionsangabe; Gruppen mit „|“ prüft
    apt mit einer der Alternativen, sie bleiben hier außen vor."""
    found = []
    for group in text.split(","):
        group = group.strip()
        if not group or "|" in group:
            continue
        m = re.match(r"^([a-z0-9][a-z0-9+.-]+)(?::[a-z0-9-]+)?\s*(?:\(\s*(<<|<=|=|>=|>>)\s*([^)\s]+)\s*\))?", group)
        if m:
            found.append(m.groups())
    return found


DPKG_OPS = {"<<": "lt", "<=": "le", "=": "eq", ">=": "ge", ">>": "gt"}


def check_relations(controls):
    """Versionsabhängigkeiten zwischen den Paketen der Liste prüfen.

    controls: {name: (version, Depends + Pre-Depends)}. apt nimmt aus beta
    die Version der Liste (die neueste); verlangt ein anderes Paket der
    Liste eine andere (z. B. havora-db 0.7.1 → havora-postgres (= 0.7.1),
    Liste mit havora-postgres 0.7.0, Volllauf beta 2026-12-04), scheitert
    die Installation. Rückgabe: Liste der Fehlermeldungen."""
    errors = []
    for name, (_, deps) in sorted(controls.items()):
        for dep, op, ver in relations(deps):
            if dep not in controls or not op:
                continue
            have = controls[dep][0]
            ok = subprocess.run(["dpkg", "--compare-versions", have, DPKG_OPS[op], ver]).returncode == 0
            if not ok:
                errors.append(f"{name} {controls[name][0]} braucht {dep} ({op} {ver}), die Liste hat {dep} {have}")
    return errors


# Kanal-Sperre für beta (Entscheidung Thorsten 2026-12-03): Testmodule mit
# Havora-Channel testing (havora-books, havora-sign, havora-helpdesk) dürfen
# in die Beta, nie nach stable bzw. in einen Release
BETA_CHANNELS = ("testing", "beta")


# Werte in /etc/havora/quellen.conf (havora-iso), die ein Paket für beta
# tragen muss; APT_URI kommt aus BETA_APT_URI
QUELLEN_BETA = {
    "APT_SUITE": "trixie-beta",
    "APT_SIGNED_BY": "/usr/share/keyrings/havora-archive-keyring.gpg",
    "APT_PROXY": "",
    "REGISTRY_MIRRORS": "",
    "REGISTRY_INSECURE": "no",
}


def quellen_conf(deb):
    """Inhalt von ./etc/havora/quellen.conf im Paket als {SCHLÜSSEL: Wert}, None ohne Datei."""
    import io
    import tarfile
    data = subprocess.run(["dpkg-deb", "--fsys-tarfile", deb], capture_output=True, check=True).stdout
    with tarfile.open(fileobj=io.BytesIO(data)) as tar:
        member = next((m for m in tar.getmembers() if m.name.lstrip("./") == "etc/havora/quellen.conf"), None)
        if member is None:
            return None
        text = tar.extractfile(member).read().decode()
    values = {}
    for line in text.splitlines():
        m = re.match(r'^([A-Z_]+)="?([^"]*)"?\s*$', line.strip())
        if m:
            values[m.group(1)] = m.group(2)
    return values


def check_quellen(name, ver, deb):
    """Fehlermeldungen, wenn quellen.conf im Paket nicht auf die öffentliche beta-Quelle zeigt."""
    values = quellen_conf(deb)
    if values is None:
        return []
    want = {"APT_URI": os.environ.get("BETA_APT_URI", "https://apt.havora-it.de/beta").rstrip("/"), **QUELLEN_BETA}
    errors = []
    for key, val in want.items():
        have = values.get(key)
        if key == "APT_URI" and have is not None:
            have = have.rstrip("/")
        if have != val:
            errors.append(f"{name} {ver}: /etc/havora/quellen.conf {key}={have!r}, für beta erwartet {val!r}"
                          " (Paket mit den Vorgaben von testing? havora-iso für beta aus apt.havora-it.de/testing)")
    return errors


def cmd_debs(path, out):
    debs, _ = parse(path)
    keyring = os.environ.get("APT_KEYRING") or fail("APT_KEYRING fehlt (öffentlicher Havora-apt-Schlüssel, E-26)")
    base = os.environ.get("APT_BASE", "https://apt.havora-it.de").rstrip("/")
    sources = os.environ.get("SOURCES", "testing:trixie-testing thirdparty-testing:trixie-testing").split()
    arches = sorted({a for _, _, a in debs} | {"amd64"})
    index = {}
    for src in sources:
        p, suite = src.split(":", 1)
        try:
            found = packages_index(base, p, suite, keyring, arches)
        except urllib.error.URLError as e:
            # Eine Quelle, die es (noch) nicht gibt (HTTP 404, im Test eine
            # fehlende Datei), ist kein Fehler: Fehlt dadurch ein Paket der
            # Liste, scheitert die Prüfung unten.
            missing = (e.code == 404 if isinstance(e, urllib.error.HTTPError)
                       else isinstance(e.reason, FileNotFoundError))
            if not missing:
                raise
            print(f"::warning::{base}/{p}/dists/{suite}/InRelease fehlt (404), Quelle übersprungen")
            continue
        for key, val in found.items():
            index.setdefault(key, val)
    os.makedirs(out, exist_ok=True)
    n = 0
    controls = {}
    for name, ver, arch in debs:
        hit = index.get((name, ver, arch))
        if not hit:
            fail(f"{name} {ver} {arch}: nicht in {', '.join(sources)} – Volllauf und Quelle passen nicht zusammen")
        filename, sha, src = hit
        data = fetch(f"{base}/{src}/{filename}")
        if hashlib.sha256(data).hexdigest() != sha:
            fail(f"{filename}: Hash passt nicht zum Index")
        target = os.path.join(out, os.path.basename(filename))
        with open(target, "wb") as f:
            f.write(data)
        channel = subprocess.run(["dpkg-deb", "-f", target, "Havora-Channel"],
                                 capture_output=True, text=True).stdout.strip()
        if channel and channel not in BETA_CHANNELS:
            os.unlink(target)
            print(f"::notice::{name} {ver}: Havora-Channel {channel}, bleibt draußen (Kanal-Sperre)")
            continue
        bad = check_quellen(name, ver, target)
        if bad:
            for e in bad:
                print(f"::error::{e}")
            fail(f"{name} {ver}: quellen.conf passt nicht zum Kanal beta")
        deps = ", ".join(
            v for v in (subprocess.run(["dpkg-deb", "-f", target, field], capture_output=True,
                                       text=True).stdout.strip() for field in ("Pre-Depends", "Depends")) if v)
        controls[name] = (ver, deps)
        print(f"deb  {name} {ver} {arch} ← {src}" + (f" (Havora-Channel {channel})" if channel else ""))
        n += 1
    errors = check_relations(controls)
    for e in errors:
        print(f"::error::{e}")
    if errors:
        fail(f"{len(errors)} Abhängigkeiten der Liste nicht erfüllbar – Neuinstallation aus beta schlüge fehl")
    gh = os.environ.get("GITHUB_OUTPUT")
    if gh:
        with open(gh, "a") as f:
            f.write(f"debs={n}\n")
    print(f"{n} Pakete geprüft unter {out}")


def skopeo(*args, write=False):
    cmd = [os.environ.get("SKOPEO", "skopeo"), *args]
    if write and os.environ.get("DRY_RUN"):
        print("PROBE:", " ".join(cmd))
        return
    # Die Registry bricht TLS-Verbindungen gelegentlich ab („server did not
    # echo the legacy session ID“, EOF; Läufe 6540/6541): bis zu fünf
    # Versuche mit wachsender Pause. skopeo copy auf denselben Digest ist
    # idempotent, eine Wiederholung ist also gefahrlos.
    tries = int(os.environ.get("SKOPEO_TRIES", "5"))
    for attempt in range(1, tries + 1):
        r = subprocess.run(cmd, capture_output=True, text=True)
        if not r.returncode:
            return r.stdout
        if attempt < tries:
            print(f"::warning::{' '.join(cmd[:3])} … Versuch {attempt}/{tries} gescheitert, neuer Versuch: "
                  f"{r.stderr.strip()[-200:]}")
            time.sleep(min(5 * attempt, 30))
    fail(f"{' '.join(cmd[:3])} …: {r.stderr.strip()}")


def registries_conf():
    # Ohne Spiegel lesen (der Runner spiegelt registry.havora-it.de auf die
    # Test-Registry): geprüft wird, was Beta-Server wirklich bekommen
    f = tempfile.NamedTemporaryFile("w", suffix=".conf", delete=False)
    f.write("# leer: keine Spiegel\n")
    f.close()
    return f.name


def cmd_images(path, check_only):
    _, images = parse(path)
    reg = os.environ.get("REGISTRY", "registry.havora-it.de")
    conf = registries_conf()
    policy = os.environ.get("POLICY") or os.environ.get("HAVORA_POLICY_PRODUCTION") or "/etc/havora-ci/policy-production.json"
    auth = None
    try:
        for name, tag, digest in images:
            sig = f"docker://{reg}/{name}:{digest.replace(':', '-')}.sig"
            skopeo("--registries-conf", conf, "inspect", "--raw", f"docker://{reg}/{name}@{digest}")
            skopeo("--registries-conf", conf, "inspect", "--raw", sig)
            print(f"image {name}@{digest}: vorhanden, Signatur vorhanden")
        if check_only:
            return
        if not os.environ.get("DRY_RUN"):
            user, pw = os.environ.get("REGISTRY_USER"), os.environ.get("REGISTRY_PASSWORD")
            if not (user and pw):
                fail("REGISTRY_USER/REGISTRY_PASSWORD fehlen")
            auth = tempfile.NamedTemporaryFile("w", suffix=".json", delete=False)
            os.chmod(auth.name, 0o600)
            token = base64.b64encode(f"{user}:{pw}".encode()).decode()
            json.dump({"auths": {reg: {"auth": token}}}, auth)
            auth.close()
        for name, tag, digest in images:
            # Signatur hängt am Digest: nur den Tag setzen, Signatur prüft
            # skopeo per policy.json, keine neue Signatur
            args = ["--registries-conf", conf, "copy", "--all", "--preserve-digests",
                    "--remove-signatures", "--policy", policy]
            if auth:
                args += ["--dest-authfile", auth.name]
            skopeo(*args, f"docker://{reg}/{name}@{digest}", f"docker://{reg}/{name}:{tag}", write=True)
            print(f"image {name}:{tag} → {digest}")
    finally:
        os.unlink(conf)
        if auth:
            os.unlink(auth.name)


ORIGIN = "Havora"


def cmd_pruefen(src_dir, path, suite, label):
    keyring = os.environ.get("APT_KEYRING") or fail("APT_KEYRING fehlt")
    base = os.environ.get("APT_BASE", "https://apt.havora-it.de").rstrip("/")
    want = set()
    for f in sorted(os.listdir(src_dir)):
        if f.endswith(".deb"):
            fields = subprocess.run(["dpkg-deb", "-f", os.path.join(src_dir, f), "Package", "Version", "Architecture"],
                                    capture_output=True, text=True, check=True).stdout
            d = dict(re.findall(r"^([A-Za-z]+): (.*)$", fields, re.M))
            want.add((d["Package"], d["Version"], d["Architecture"]))
    tries = int(os.environ.get("PRUEFEN_VERSUCHE", "6"))
    for attempt in range(1, tries + 1):
        # Zwischenspeicher vor der Content-App: kurz warten statt sofort scheitern
        text = verified_release(base, path, suite, keyring)
        fields = dict(re.findall(r"^([A-Za-z-]+): (.*)$", text, re.M))
        arches = sorted({a for _, _, a in want} | {"amd64", "all"})
        index = packages_index(base, path, suite, keyring, arches) if fields.get("Origin") == ORIGIN else {}
        missing = sorted(want - set(index))
        if fields.get("Origin") == ORIGIN and fields.get("Label") == label and not missing:
            print(f"{path}/dists/{suite}: Signatur gültig, Origin {ORIGIN}, Label {label}, {len(want)} Pakete im Index")
            return
        problem = (f"Origin {fields.get('Origin')!r}, Label {fields.get('Label')!r}" if fields.get("Label") != label
                   or fields.get("Origin") != ORIGIN else "fehlt: " + ", ".join(" ".join(k) for k in missing[:10]))
        if attempt == tries:
            fail(f"{path}/dists/{suite}: {problem}")
        print(f"{path}/dists/{suite}: {problem} – Versuch {attempt}/{tries}, warte 20 s")
        time.sleep(int(os.environ.get("PRUEFEN_PAUSE", "20")))


class Pulp:
    """Kleiner REST-Client für die Pulp-API (Basic Auth)."""

    def __init__(self):
        url = os.environ.get("PULP_URL") or fail("PULP_URL fehlt")
        user = os.environ.get("PULP_USER") or fail("PULP_USER fehlt")
        pw = os.environ.get("PULP_PASSWORD") or fail("PULP_PASSWORD fehlt")
        self.base = url.rstrip("/")
        self.auth = "Basic " + base64.b64encode(f"{user}:{pw}".encode()).decode()
        self.timeout = int(os.environ.get("PULP_TASK_TIMEOUT", "600"))

    def call(self, href, body=None, forbidden_ok=False):
        url = href if href.startswith("http") else self.base + href
        req = urllib.request.Request(url, method="POST" if body is not None else "GET",
                                     data=json.dumps(body).encode() if body is not None else None,
                                     headers={"Authorization": self.auth, "User-Agent": "havora-promote/1",
                                              "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            detail = e.read().decode(errors="replace")[:500]
            if e.code == 403 and forbidden_ok:
                return None
            if e.code == 403:
                fail(f"Pulp verweigert {req.get_method()} {href} (403): Rechte des Nutzers reichen nicht – "
                     f"havora-pulp-init als Admin ausführen lassen. {detail}")
            fail(f"Pulp {req.get_method()} {href}: HTTP {e.code} {detail}")

    def results(self, href, forbidden_ok=False, **query):
        found, url = [], href + "?" + urllib.parse.urlencode(dict(query, limit=500))
        while url:
            page = self.call(url, forbidden_ok=forbidden_ok)
            if page is None:
                return None
            found += page["results"]
            url = page.get("next")
        return found

    def wait(self, task):
        deadline = time.monotonic() + self.timeout
        while time.monotonic() < deadline:
            t = self.call(task)
            if t["state"] == "completed":
                return t
            if t["state"] in ("failed", "canceled"):
                fail(f"Pulp-Aufgabe {task}: {t['state']} {json.dumps(t.get('error'))}")
            time.sleep(1)
        fail(f"Pulp-Aufgabe {task}: nach {self.timeout} s nicht fertig")


API = "/pulp/api/v3"


def cmd_release(name, dist, label):
    """Origin Havora und Label im Release der Suite (Logik wie havora-pulp-init).

    Die Publikation nimmt den Release-Inhalt der Suite aus der Repository-
    Version (publish_upstream_release_fields); ohne ihn schreibt Pulp
    „Origin: Pulp 3“ ohne Label. Liegt mehr als ein Release-Inhalt für die
    Suite im Repo, ist die Auswahl nicht festgelegt – deshalb bleibt nur der
    eigene."""
    dry = os.environ.get("DRY_RUN")
    pulp = Pulp()
    found = pulp.results(f"{API}/repositories/deb/apt/", name=name)
    if not found:
        fail(f"Pulp-Repository {name} fehlt (havora-pulp-init)")
    repo = found[0]
    if repo.get("publish_upstream_release_fields") is False:
        fail(f"{name}: publish_upstream_release_fields ist aus – Origin/Label würden ignoriert "
             "(Admin: pulp deb repository update --publish-upstream-release-fields)")

    def state():
        version = pulp.call(repo["pulp_href"])["latest_version_href"]
        rels = pulp.results(f"{API}/content/deb/releases/", repository_version=version, distribution=dist)
        ours = [r for r in rels if r.get("origin") == ORIGIN and r.get("label") == label]
        return version, ours, [r for r in rels if r not in ours]

    version, ours, others = state()
    if ours and not others:
        print(f"{name} {dist}: Origin {ORIGIN}, Label {label} (vorhanden)")
        return
    if dry:
        print(f"PROBE: {name} {dist}: Release-Inhalt Origin {ORIGIN}, Label {label} "
              f"{'vorhanden' if ours else 'anlegen'}, {len(others)} abweichende entfernen, neu veröffentlichen")
        return
    if not ours:
        r = pulp.call(f"{API}/content/deb/releases/", {
            "repository": repo["pulp_href"], "distribution": dist, "codename": dist, "suite": dist,
            "origin": ORIGIN, "label": label})
        if "task" in r:
            pulp.wait(r["task"])
        else:  # Pulp hat synchron angelegt: dem Repository zuordnen
            pulp.wait(pulp.call(f"{repo['pulp_href']}modify/", {"add_content_units": [r["pulp_href"]]})["task"])
        print(f"{name} {dist}: Release-Inhalt Origin {ORIGIN}, Label {label} angelegt")
        version, ours, others = state()
        if not ours:
            fail(f"{name} {dist}: Release-Inhalt nach dem Anlegen nicht in {version}")
    if others:
        pulp.wait(pulp.call(f"{repo['pulp_href']}modify/",
                            {"remove_content_units": [r["pulp_href"] for r in others]})["task"])
        print(f"{name} {dist}: {len(others)} abweichende Release-Inhalte entfernt")
        version, ours, others = state()
        if others:
            fail(f"{name} {dist}: abweichender Release-Inhalt bleibt in {version}")
    # Wirkt erst mit der nächsten Publikation; hat die Suite noch keine
    # Pakete, übernimmt das der Upload danach (pulp-publish)
    # Pakete in der Repository-Version? Über content_summary der Version
    # (Repository-Owner darf das lesen), nicht über content/deb/
    # release_components: den Endpunkt verweigert Pulp ci-promote (403,
    # Lauf 6539)
    present = pulp.call(version).get("content_summary", {}).get("present", {})
    if not present.get("deb.package", {}).get("count"):
        print(f"{name} {dist}: noch keine Pakete, wirkt mit der ersten Publikation")
        return
    sign = os.environ.get("PULP_SIGNING_SERVICE") or fail("PULP_SIGNING_SERVICE fehlt")
    task = pulp.call(f"{API}/publications/deb/apt/", {
        "repository": repo["pulp_href"], "structured": True, "simple": False, "signing_service": sign})["task"]
    pulp.wait(task)
    print(f"{name} {dist}: neu veröffentlicht")


BASIS = re.compile(r"^freigaben/beta/[A-Za-z0-9._-]+\.txt$")


def parse_removal(path):
    """(basis, debs, tags) einer Liste unter freigaben/beta/entfernen/."""
    basis, debs, tags = None, [], []
    with open(path, encoding="utf-8") as f:
        for n, raw in enumerate(f, 1):
            line = raw.split("#", 1)[0].strip()
            if not line:
                continue
            parts = line.split()
            where = f"{path}:{n}"
            if parts[0] == "basis" and len(parts) == 2 and basis is None:
                if not BASIS.match(parts[1]):
                    fail(f"{where}: Basis muss eine Freigabeliste freigaben/beta/<name>.txt sein: {parts[1]}")
                basis = parts[1]
            elif parts[0] == "deb" and len(parts) == 4:
                _, name, ver, arch = parts
                if not (NAME.match(name) and VERSION.match(ver) and ARCH.match(arch)):
                    fail(f"{where}: ungültige Paketzeile: {line}")
                debs.append((name, ver, arch))
            elif parts[0] == "tag" and len(parts) == 3:
                _, name, tag = parts
                if not IMAGE.match(name):
                    fail(f"{where}: Image muss havora-<dienst>/<komponente> heißen: {name}")
                if not LINE.match(tag):
                    fail(f"{where}: nur Linien-Tags werden entfernt, nicht {tag} (Versions-Tags gehören der CI)")
                tags.append((name, tag))
            else:
                fail(f"{where}: unbekannte Zeile: {line}")
    if basis is None:
        fail(f"{path}: Zeile „basis freigaben/beta/<liste>.txt“ fehlt (aktuelle Freigabe, gegen die geprüft wird)")
    if len(set(debs)) != len(debs) or len(set(tags)) != len(tags):
        fail(f"{path}: ein Eintrag steht mehrfach in der Liste")
    if not debs and not tags:
        fail(f"{path}: nichts zu entfernen")
    root = os.environ.get("FREIGABEN_ROOT", ".")
    keep_debs, keep_images = parse(os.path.join(root, basis))
    for name, ver, arch in debs:
        if (name, ver, arch) in keep_debs:
            fail(f"{path}: {name} {ver} {arch} steht in der Basisliste {basis} und bleibt")
    for name, tag in tags:
        if any((name, tag) == (n, t) for n, t, _ in keep_images):
            fail(f"{path}: {name}:{tag} steht in der Basisliste {basis} und bleibt")
    return basis, debs, tags


def newer(a, b):
    """True, wenn Debian-Version a neuer als b ist."""
    return subprocess.run(["dpkg", "--compare-versions", a, "gt", b]).returncode == 0


def registry_auth():
    user, pw = os.environ.get("REGISTRY_USER"), os.environ.get("REGISTRY_PASSWORD")
    if not (user and pw):
        fail("REGISTRY_USER/REGISTRY_PASSWORD fehlen")
    return "Basic " + base64.b64encode(f"{user}:{pw}".encode()).decode()


MANIFEST_TYPES = ", ".join([
    "application/vnd.oci.image.index.v1+json", "application/vnd.oci.image.manifest.v1+json",
    "application/vnd.docker.distribution.manifest.list.v2+json",
    "application/vnd.docker.distribution.manifest.v2+json"])


def registry_request(method, name, ref, auth=None):
    """(HTTP-Status, Digest) für /v2/<name>/manifests/<ref>."""
    reg = os.environ.get("REGISTRY", "registry.havora-it.de")
    base = os.environ.get("REGISTRY_URL", f"https://{reg}").rstrip("/")
    headers = {"User-Agent": "havora-promote/1", "Accept": MANIFEST_TYPES}
    if auth:
        headers["Authorization"] = auth
    req = urllib.request.Request(f"{base}/v2/{name}/manifests/{ref}", method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return r.status, r.headers.get("Docker-Content-Digest")
    except urllib.error.HTTPError as e:
        return e.code, None


def cmd_entfernen(path):
    basis, debs, tags = parse_removal(path)
    dry = os.environ.get("DRY_RUN")
    print(f"{path}: {len(debs)} Paketversionen, {len(tags)} Linien-Tags; Basis {basis}")
    if debs:
        name_repo = os.environ.get("DEB_REPOSITORY", "havora-beta")
        pulp = Pulp()
        found = pulp.results(f"{API}/repositories/deb/apt/", name=name_repo)
        if not found:
            fail(f"Pulp-Repository {name_repo} fehlt")
        repo = found[0]
        version = pulp.call(repo["pulp_href"])["latest_version_href"]
        units, missing_prc = [], False
        for name, ver, arch in debs:
            hit = pulp.results(f"{API}/content/deb/packages/", repository_version=version, package=name,
                               version=ver, architecture=arch, fields="pulp_href")
            if not hit:
                print(f"{name} {ver} {arch}: nicht in {name_repo} (schon entfernt)")
                continue
            others = [p["version"] for p in pulp.results(f"{API}/content/deb/packages/", repository_version=version,
                                                         package=name, architecture=arch, fields="version")]
            if not any(newer(o, ver) for o in others if (name, o, arch) not in debs):
                fail(f"{name} {ver} {arch}: keine neuere Version bliebe in {name_repo} – nicht entfernt")
            href = hit[0]["pulp_href"]
            units.append(href)
            # Zuordnung zur Suite (structured): mit entfernen, sonst bliebe
            # das Paket womöglich im Index der Suite
            prcs = pulp.results(f"{API}/content/deb/package_release_components/", forbidden_ok=True,
                                repository_version=version, package=href, fields="pulp_href")
            if prcs is None:
                missing_prc = True
            else:
                units += [p["pulp_href"] for p in prcs]
            print(f"{name} {ver} {arch}: {'PROBE: ' if dry else ''}aus {name_repo} entfernen "
                  f"({href}{'' if prcs is None else f', {len(prcs)} Suite-Zuordnungen'})")
        if missing_prc:
            print("::warning::Suite-Zuordnungen (package_release_components) darf der Nutzer nicht lesen (403); "
                  "entfernt werden nur die Pakete, entfernt-pruefen zeigt, ob der Index sie noch nennt")
        if units and not dry:
            pulp.wait(pulp.call(f"{repo['pulp_href']}modify/", {"remove_content_units": units})["task"])
            sign = os.environ.get("PULP_SIGNING_SERVICE") or fail("PULP_SIGNING_SERVICE fehlt")
            pulp.wait(pulp.call(f"{API}/publications/deb/apt/", {
                "repository": repo["pulp_href"], "structured": True, "simple": False,
                "signing_service": sign})["task"])
            print(f"{name_repo}: {len(units)} Inhalte entfernt, neu veröffentlicht")
    auth = None if dry or not tags else registry_auth()
    for name, tag in tags:
        status, digest = registry_request("HEAD", name, tag)
        if status == 404:
            print(f"{name}:{tag}: nicht in der Registry (schon entfernt)")
            continue
        if status != 200:
            fail(f"{name}:{tag}: Registry antwortet {status}")
        if dry:
            print(f"PROBE: {name}:{tag} ({digest}) löschen (nur der Tag)")
            continue
        status, _ = registry_request("DELETE", name, tag, auth)
        if status in (401, 403):
            fail(f"{name}:{tag}: Registry verweigert das Löschen ({status}) – dem Nutzer fehlt das Recht „delete“ "
                 "auf havora-*/ (Zot accessControl); bitte über Spille MSP Infra freigeben lassen")
        if status not in (200, 202):
            fail(f"{name}:{tag}: DELETE liefert {status}")
        print(f"{name}:{tag} ({digest}) gelöscht")


def cmd_entfernt_pruefen(path):
    _, debs, tags = parse_removal(path)
    keyring = os.environ.get("APT_KEYRING") or fail("APT_KEYRING fehlt")
    base = os.environ.get("APT_BASE", "https://apt.havora-it.de").rstrip("/")
    tries = int(os.environ.get("PRUEFEN_VERSUCHE", "6"))
    for attempt in range(1, tries + 1):
        index = packages_index(base, "beta", "trixie-beta", keyring, sorted({a for *_, a in debs} | {"all", "amd64"}))
        left = [d for d in debs if d in index]
        tag_left = [f"{n}:{t}" for n, t in tags if registry_request("HEAD", n, t)[0] != 404]
        if not left and not tag_left:
            print(f"beta/dists/trixie-beta: keine der {len(debs)} Versionen im Index, {len(tags)} Tags liefern 404")
            return
        problem = ", ".join([" ".join(d) for d in left] + tag_left)
        if attempt == tries:
            fail(f"noch vorhanden: {problem}")
        print(f"noch vorhanden: {problem} – Versuch {attempt}/{tries}, warte 20 s")
        time.sleep(int(os.environ.get("PRUEFEN_PAUSE", "20")))


def main(argv):
    if len(argv) >= 2 and argv[0] == "check":
        debs, images = parse(argv[1])
        print(f"{argv[1]}: {len(debs)} Pakete, {len(images)} Images")
    elif len(argv) == 3 and argv[0] == "debs":
        cmd_debs(argv[1], argv[2])
    elif len(argv) == 2 and argv[0] in ("images", "images-pruefen"):
        cmd_images(argv[1], argv[0] == "images-pruefen")
    elif len(argv) == 5 and argv[0] == "pruefen":
        cmd_pruefen(*argv[1:])
    elif len(argv) == 2 and argv[0] == "entfernen":
        cmd_entfernen(argv[1])
    elif len(argv) == 2 and argv[0] == "entfernt-pruefen":
        cmd_entfernt_pruefen(argv[1])
    elif len(argv) == 4 and argv[0] == "release":
        cmd_release(*argv[1:])
    else:
        print(__doc__)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
