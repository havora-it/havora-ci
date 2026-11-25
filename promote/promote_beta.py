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
                        Hash des Pakets); Pakete mit Havora-Channel bleiben
                        draußen. Hochladen nach havora-beta (Suite trixie-beta)
                        übernimmt danach publish/check.sh + pulp-publish.
    images LISTE        Linien-Tags in der Registry auf die Digests der Liste
                        setzen (skopeo copy mit Signaturprüfung per policy.json)
    images-pruefen LISTE  nur prüfen, dass Digest und Signatur in der Registry
                        liegen (vor dem Veröffentlichen der Pakete)

Umgebung:
    APT_BASE      Basis der Paketquelle (Standard https://apt.havora-it.de)
    SOURCES       Quellen „pfad:suite …“ (Standard „testing:trixie-testing
                  thirdparty-testing:trixie-testing“)
    APT_KEYRING   Schlüsselbund für gpgv (Pflicht für debs)
    REGISTRY      Standard registry.havora-it.de
    POLICY        policy.json mit der cosign-Regel (Standard
                  $HAVORA_POLICY_PRODUCTION bzw. /etc/havora-ci/policy-production.json)
    REGISTRY_USER, REGISTRY_PASSWORD  Zugang zum Setzen der Tags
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


def cmd_debs(path, out):
    debs, _ = parse(path)
    keyring = os.environ.get("APT_KEYRING") or fail("APT_KEYRING fehlt (öffentlicher Havora-apt-Schlüssel, E-26)")
    base = os.environ.get("APT_BASE", "https://apt.havora-it.de").rstrip("/")
    sources = os.environ.get("SOURCES", "testing:trixie-testing thirdparty-testing:trixie-testing").split()
    arches = sorted({a for _, _, a in debs} | {"amd64"})
    index = {}
    for src in sources:
        p, suite = src.split(":", 1)
        for key, val in packages_index(base, p, suite, keyring, arches).items():
            index.setdefault(key, val)
    os.makedirs(out, exist_ok=True)
    n = 0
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
        if channel:
            os.unlink(target)
            print(f"::notice::{name} {ver}: Havora-Channel {channel}, bleibt draußen (Kanal-Sperre)")
            continue
        print(f"deb  {name} {ver} {arch} ← {src}")
        n += 1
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
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode:
        fail(f"{' '.join(cmd[:3])} …: {r.stderr.strip()}")
    return r.stdout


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


def main(argv):
    if len(argv) >= 2 and argv[0] == "check":
        debs, images = parse(argv[1])
        print(f"{argv[1]}: {len(debs)} Pakete, {len(images)} Images")
    elif len(argv) == 3 and argv[0] == "debs":
        cmd_debs(argv[1], argv[2])
    elif len(argv) == 2 and argv[0] in ("images", "images-pruefen"):
        cmd_images(argv[1], argv[0] == "images-pruefen")
    else:
        print(__doc__)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
