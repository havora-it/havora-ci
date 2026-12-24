#!/usr/bin/env python3
"""Kennzeichnung „Sicherheitsfix“ für den Paketindex (ADR 0058, Nachtrag 2026-12-24, Variante A).

Aufruf: urgency.py <zielverzeichnis> <paket.deb>...

Je Paket eine Zeile auf stdout: der Pfad, der veröffentlicht werden soll.
Trägt der oberste Eintrag im changelog des Pakets urgency=high (bzw.
emergency, critical), ist das eine Kopie im Zielverzeichnis mit dem Feld
„Havora-Urgency: high“ in den Steuerdaten (DEBIAN/control). Pulp übernimmt
unbekannte Felder als custom_fields in die Packages-Datei, havora status
liest sie dort (apt-cache show), bevor das Paket installiert ist.

Sonst bleibt der Pfad unverändert. Nur die Steuerdaten werden neu
geschrieben, data.tar bleibt Byte für Byte gleich; das Ergebnis ist
reproduzierbar (gleiche Eingabe, gleiche Bytes), damit „jede Version nur
einmal“ in check.sh beim zweiten Ziel und bei einem erneuten Lauf greift.

changelog: usr/share/doc/<paket>/changelog.Debian.gz bzw. changelog.gz im
Paket, sonst debian/changelog im aktuellen Verzeichnis, wenn Quelle und
Version passen. Nennt der oberste Eintrag CVE- bzw. GHSA- ohne
urgency=high, gibt es eine Warnung (::warning::).
"""
import gzip
import io
import lzma
import os
import re
import subprocess
import sys
import tarfile

FIELD = "Havora-Urgency"
URGENT = ("high", "emergency", "critical")
HEADER = re.compile(r"^(\S+) \(([^)]+)\)[^;]*;.*\burgency=(\w+)")
SECURITY = re.compile(r"\b(CVE-\d{4}-\d+|GHSA-[0-9a-z]{4}-[0-9a-z]{4}-[0-9a-z]{4})\b", re.I)


def warn(text):
    print(f"::warning::{text}", file=sys.stderr)


def fail(text):
    print(f"::error::{text}", file=sys.stderr)
    sys.exit(1)


def control_field(deb, name):
    res = subprocess.run(["dpkg-deb", "-f", deb, name], capture_output=True, text=True)
    return res.stdout.strip() if res.returncode == 0 else ""


def top_entry(text):
    """(Quelle, Version, urgency, Text des Eintrags) des obersten changelog-Eintrags bzw. None."""
    lines = text.splitlines()
    for i, line in enumerate(lines):
        m = HEADER.match(line)
        if not m:
            continue
        body = []
        for rest in lines[i + 1:]:
            if rest.startswith(" -- "):
                break
            body.append(rest)
        return m.group(1), m.group(2), m.group(3).lower(), "\n".join(body)
    return None


def changelog_in_deb(deb, package):
    names = {f"./usr/share/doc/{package}/changelog.Debian.gz", f"./usr/share/doc/{package}/changelog.gz"}
    proc = subprocess.Popen(["dpkg-deb", "--fsys-tarfile", deb], stdout=subprocess.PIPE)
    found = {}
    try:
        with tarfile.open(fileobj=proc.stdout, mode="r|") as tar:
            for member in tar:
                name = member.name if member.name.startswith("./") else "./" + member.name
                if name in names and member.isfile():
                    found[name] = gzip.decompress(tar.extractfile(member).read()).decode(errors="replace")
    finally:
        proc.stdout.close()
        proc.wait()
    for name in sorted(names, key=lambda n: "Debian" not in n):
        if name in found:
            return found[name]
    return None


def changelog_for(deb):
    package = control_field(deb, "Package")
    text = changelog_in_deb(deb, package)
    if text is not None:
        return text
    # Paket ohne eigenes changelog (z. B. dh_installdocs --link-doc): Quelle im Checkout
    source = (control_field(deb, "Source") or package).split()[0]
    version = control_field(deb, "Version")
    try:
        with open("debian/changelog", encoding="utf-8", errors="replace") as f:
            text = f.read()
    except OSError:
        return None
    entry = top_entry(text)
    if entry and entry[0] == source and entry[1] == version:
        return text
    return None


# --- ar-Archiv -----------------------------------------------------------------------------------

def ar_read(data):
    if not data.startswith(b"!<arch>\n"):
        raise ValueError("kein ar-Archiv")
    pos, members = 8, []
    while pos < len(data):
        if pos + 60 > len(data):
            raise ValueError("ar-Kopf abgeschnitten")
        head = data[pos:pos + 60]
        size = int(head[48:58].decode().strip())
        members.append((head, data[pos + 60:pos + 60 + size]))
        pos += 60 + size + (size % 2)
    return members


def ar_write(members):
    out = [b"!<arch>\n"]
    for head, body in members:
        size = str(len(body)).encode().ljust(10)
        out.append(head[:48] + size + head[58:])
        out.append(body)
        if len(body) % 2:
            out.append(b"\n")
    return b"".join(out)


def decompress(name, body):
    if name.endswith(".xz"):
        return lzma.decompress(body)
    if name.endswith(".gz"):
        return gzip.decompress(body)
    if name.endswith(".zst"):
        return subprocess.run(["zstd", "-q", "-d", "-c"], input=body, capture_output=True, check=True).stdout
    if name == "control.tar":
        return body
    raise ValueError(f"unbekannte Kompression {name}")


def compress(name, body):
    if name.endswith(".xz"):
        return lzma.compress(body, format=lzma.FORMAT_XZ)
    if name.endswith(".gz"):
        return gzip.compress(body, mtime=0)
    if name.endswith(".zst"):
        return subprocess.run(["zstd", "-q", "-c"], input=body, capture_output=True, check=True).stdout
    return body


def add_field(control, name, value):
    """control-Text mit Feld name (ersetzt bzw. am Ende ergänzt)."""
    lines = control.rstrip("\n").split("\n")
    lines = [line for line in lines if not line.lower().startswith(name.lower() + ":")]
    return "\n".join(lines + [f"{name}: {value}"]) + "\n"


def stamp(deb, target):
    """Kopie von deb nach target mit FIELD: high in DEBIAN/control."""
    with open(deb, "rb") as f:
        members = ar_read(f.read())
    result = []
    done = False
    for head, body in members:
        name = head[:16].decode().strip().rstrip("/")
        if name.startswith("control.tar"):
            src = tarfile.open(fileobj=io.BytesIO(decompress(name, body)))
            buf = io.BytesIO()
            with tarfile.open(fileobj=buf, mode="w", format=src.format) as dst:
                for member in src.getmembers():
                    data = src.extractfile(member).read() if member.isfile() else None
                    if member.isfile() and member.name.lstrip("./") == "control":
                        data = add_field(data.decode(), FIELD, "high").encode()
                        member.size = len(data)
                        done = True
                    dst.addfile(member, io.BytesIO(data) if data is not None else None)
            src.close()
            body = compress(name, buf.getvalue())
        result.append((head, body))
    if not done:
        raise ValueError("DEBIAN/control nicht gefunden")
    tmp = target + ".tmp"
    with open(tmp, "wb") as f:
        f.write(ar_write(result))
    # dpkg-deb muss das Ergebnis lesen können
    subprocess.run(["dpkg-deb", "--info", tmp], capture_output=True, check=True)
    if control_field(tmp, FIELD) != "high":
        raise ValueError(f"{FIELD} fehlt nach dem Schreiben")
    os.replace(tmp, target)


def handle(deb, outdir):
    name = os.path.basename(deb)
    text = changelog_for(deb)
    entry = top_entry(text) if text else None
    if entry is None:
        print(f"{name}: kein changelog gefunden, keine Kennzeichnung", file=sys.stderr)
        return deb
    _, version, urgency, body = entry
    if urgency not in URGENT:
        if SECURITY.search(body):
            warn(f"{name}: changelog {version} nennt {SECURITY.search(body).group(1)}, aber urgency={urgency} – "
                 "Sicherheitsfixe mit urgency=high kennzeichnen (freehold-ci README, „Sicherheitsfix kennzeichnen“)")
        return deb
    if control_field(deb, FIELD).lower() in URGENT:
        print(f"{name}: {FIELD} schon gesetzt", file=sys.stderr)
        return deb
    os.makedirs(outdir, exist_ok=True)
    target = os.path.join(outdir, name)
    try:
        stamp(deb, target)
    except (ValueError, OSError, tarfile.TarError, lzma.LZMAError, subprocess.CalledProcessError) as e:
        fail(f"{name}: {FIELD} nicht schreibbar ({e})")
    print(f"{name}: urgency={urgency} im changelog {version} → {FIELD}: high im Paketindex", file=sys.stderr)
    return target


def main(argv):
    if len(argv) < 2:
        fail("Aufruf: urgency.py <zielverzeichnis> <paket.deb>...")
    outdir, debs = argv[0], argv[1:]
    for deb in debs:
        print(handle(deb, outdir))


if __name__ == "__main__":
    main(sys.argv[1:])
