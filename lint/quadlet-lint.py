#!/usr/bin/env python3
"""Lint für Quadlet-Units der Havora-Module (auch Jinja-Templates).

Regeln aus CLAUDE.md (Container und Paketierung, Firewall):
- PublishPort nur auf 127.0.0.1/::1 oder internen Adressen: Platzhalter, die
  havora apply zur WireGuard- bzw. LAN-Adresse rendert, oder RFC 1918/ULA.
  Verboten: ohne Adresse (= alle), 0.0.0.0, [::], öffentliche Adressen.
- Image mit Tag auf Major- bzw. Minor-Version oder Digest, nie latest oder
  ohne Tag (podman auto-update bleibt so in seiner Linie).
- Pflicht in jeder Container-Unit außer Einmal-Containern (Type=oneshot, wie
  havora apply): Healthcheck (HealthCmd), Notify=healthy,
  HealthOnFailure=kill, Restart=on-failure, RestartSec=, MemoryHigh=,
  MemoryMax=.
- Namensschema (Entscheidung 2026-10-29): Datei havora-<dienst>-<komponente>
  (Netze, Volumes auch havora-<dienst>), ContainerName/NetworkName/
  VolumeName/PodName gleich dem Dateinamen; ohne sie hieße das Objekt
  systemd-<datei>. Images der eigenen Registry unter havora-<dienst>/<name>
  (Warnung, auch wenn der Dienst nicht zum Dateinamen passt).
- HealthCmd=/HealthStartupCmd= dürfen nicht mit " enden: Quadlet (Podman
  5.4.2) übernimmt den Wert roh und streicht dann das letzte ", die Shell im
  Container meldet „Unterminated quoted string“ und der Container wird nie
  healthy (havora-books 0.1.0). Ausweg: außen ' und innen ". Nur ein ganz in
  "…" gesetzter Wert ohne weitere " geht durch. Wortgetrennte Schlüssel
  (Exec, Environment, Label, PodmanArgs) sind nicht betroffen.
- --dryrun: Podmans Quadlet-Generator prüft die Syntax (Jinja vorher grob
  ersetzt: Anweisungen entfernt, Ausdrücke durch einen Platzhalter).

  quadlet-lint.py [--dryrun] <datei|verzeichnis>...
Rückgabe: 0 ohne Fehler (Warnungen erlaubt), 1 mit Fehlern, 2 Aufruf.
"""

import ipaddress
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

UNIT_SUFFIXES = (".container", ".pod", ".network", ".volume", ".kube", ".image", ".build")
JINJA_EXPR = re.compile(r"{{.*?}}")
JINJA_STMT = re.compile(r"^\s*{[%#].*?[%#]}\s*$")
JINJA_BLOCK = re.compile(r"{#.*?#}|{%.*?%}", re.S)
LOOPBACK = (ipaddress.ip_network("127.0.0.0/8"), ipaddress.ip_network("::1/128"))
INTERNAL = [ipaddress.ip_network(n) for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "fc00::/7")]
REQUIRED = (
    ("Container", "HealthCmd", None, "ohne Healthcheck meldet der Container nie healthy"),
    ("Container", "Notify", "healthy", "ohne rollt podman auto-update bei Fehlschlag nicht zurück"),
    ("Container", "HealthOnFailure", "kill", "ohne läuft ein kranker Container weiter"),
    ("Service", "Restart", "on-failure", "ohne bleibt ein beendeter Container aus"),
    ("Service", "RestartSec", None, "ohne startet systemd sofort neu und erreicht das Startlimit"),
    ("Service", "MemoryHigh", None, "ohne bremst systemd den Container nicht vor dem harten Limit"),
    ("Service", "MemoryMax", None, "ohne kann ein Container den ganzen Server in den OOM treiben"),
)
NAME_KEYS = {".container": ("Container", "ContainerName"), ".network": ("Network", "NetworkName"),
             ".volume": ("Volume", "VolumeName"), ".pod": ("Pod", "PodName")}
# Rohwerte, bei denen Quadlet (Podman 5.4.2) ein abschließendes " verliert
RAW_SHELL_KEYS = ("HealthCmd", "HealthStartupCmd")
OWN_REGISTRY = "registry.havora-it.de/"
OWN_IMAGE = re.compile(r"^havora-([a-z0-9]+)/[a-z0-9][a-z0-9._-]*(:|@|$)")
QUADLET = ("/usr/libexec/podman/quadlet", "/usr/lib/systemd/system-generators/podman-system-generator")


def strip_jinja_blocks(text):
    """Jinja-Kommentare und -Anweisungen entfernen, auch mehrzeilige; die
    Zeilenumbrüche bleiben, damit Zeilennummern stimmen."""
    return JINJA_BLOCK.sub(lambda m: "\n" * m.group(0).count("\n"), text)


def parse(text):
    """[(zeile, abschnitt, schlüssel, wert)]; Jinja-Anweisungen und Kommentare übersprungen."""
    text = strip_jinja_blocks(text)
    entries, section = [], None
    for number, line in enumerate(text.splitlines(), 1):
        stripped = line.strip()
        if not stripped or stripped.startswith(("#", ";")) or JINJA_STMT.match(stripped):
            continue
        if stripped.startswith("[") and stripped.endswith("]"):
            section = stripped[1:-1]
            continue
        if "=" in stripped:
            key, value = stripped.split("=", 1)
            entries.append((number, section, key.strip(), value.strip()))
    return entries


def _host(spec):
    """Adressteil von PublishPort (ip:host:container, ip::container, host:container, port)."""
    spec = spec.split("/", 1)[0]
    if spec.startswith("["):
        return spec[1:spec.index("]")]
    if JINJA_EXPR.match(spec):
        return JINJA_EXPR.match(spec).group(0)
    parts = spec.split(":")
    return parts[0] if len(parts) == 3 else None


def publish_port(value):
    """None = in Ordnung, sonst (Stufe, Text)."""
    host = _host(value)
    if host is None:
        return "FEHLER", f"PublishPort={value} ohne Adresse lauscht auf allen Adressen; 127.0.0.1:… oder interne Adresse"
    if JINJA_EXPR.fullmatch(host):
        return None  # rendert havora apply (interne Adresse aus facts/config)
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return "FEHLER", f"PublishPort={value}: Adresse {host} nicht erkannt"
    if address.is_unspecified:
        return "FEHLER", f"PublishPort={value}: {host} heißt alle Adressen"
    if any(address in n for n in LOOPBACK):
        return None
    if any(address in n for n in INTERNAL):
        return "WARNUNG", f"PublishPort={value}: feste interne Adresse; besser die gerenderte (facts.service_ip, facts.wireguard_ip)"
    return "FEHLER", f"PublishPort={value}: {host} ist keine interne Adresse"


def image(value):
    if JINJA_EXPR.search(value):
        return None  # Tag aus der Konfiguration
    if "@sha256:" in value:
        return None
    last = value.rsplit("/", 1)[-1]
    if ":" not in last:
        return "FEHLER", f"Image={value} ohne Tag (wäre latest); Tag auf Major- bzw. Minor-Version"
    tag = last.split(":", 1)[1]
    if tag == "latest":
        return "FEHLER", f"Image={value}: latest ist verboten; Tag auf Major- bzw. Minor-Version"
    version = re.match(r"v?(\d+(?:\.\d+)*)", tag)
    if not version:
        return "FEHLER", f"Image={value}: Tag {tag} ist keine Version"
    if version.group(1).count(".") >= 2:
        return "WARNUNG", f"Image={value}: Patch-Tag; podman auto-update holt so keine Fehlerkorrekturen"
    return None


def trailing_quote(key, value):
    """HealthCmd/HealthStartupCmd mit " am Ende: Quadlet streicht es."""
    if not value.endswith('"'):
        return None
    if value.startswith('"') and value.count('"') == 2:
        return None  # ganz in "…": Quadlet entfernt beide, wie gewollt
    return "FEHLER", (f"{key}= endet mit \": Quadlet (Podman 5.4.2) streicht das letzte Anführungszeichen, "
                      "die Shell meldet „Unterminated quoted string“ und der Container wird nie healthy; "
                      "außen ' und innen \" setzen oder anders enden lassen")


def naming(path, entries):
    """Namensschema: Dateiname mit havora-, Objektname gleich dem Dateinamen."""
    findings, stem = [], path.stem
    if not stem.startswith("havora-"):
        findings.append(("FEHLER", str(path),
                         f"Dateiname {path.name} ohne Präfix havora-; Schema havora-<dienst>-<komponente>{path.suffix}"))
    section, key = NAME_KEYS.get(path.suffix, (None, None))
    if key:
        values = [(n, v) for n, s, k, v in entries if s == section and k == key]
        if not values:
            findings.append(("FEHLER", str(path), f"[{section}] {key}= fehlt (Podman nennt das Objekt sonst "
                                                  f"systemd-{stem}); erwartet {key}={stem}"))
        elif values[-1][1] != stem and not JINJA_EXPR.search(values[-1][1]):
            findings.append(("FEHLER", f"{path}:{values[-1][0]}", f"{key}={values[-1][1]} weicht vom Dateinamen ab; "
                                                                  f"erwartet {key}={stem}"))
    return findings


def own_image(value, stem):
    """Images aus registry.havora-it.de: havora-<dienst>/<name>, Dienst wie im Dateinamen."""
    if not value.startswith(OWN_REGISTRY) or JINJA_EXPR.search(value):
        return None
    match = OWN_IMAGE.match(value[len(OWN_REGISTRY):])
    if not match:
        return "WARNUNG", f"Image={value} folgt nicht dem Schema {OWN_REGISTRY}havora-<dienst>/<komponente>:<reihe>"
    service = match.group(1)
    if stem.startswith("havora-") and stem != f"havora-{service}" and not stem.startswith(f"havora-{service}-"):
        return "WARNUNG", f"Image={value}: Dienst {service} passt nicht zum Dateinamen {stem}"
    return None


def lint(path, text):
    findings = []
    entries = parse(text)
    for number, section, key, value in entries:
        result = None
        if section == "Container" and key == "PublishPort":
            result = publish_port(value)
        elif section in ("Container", "Image", "Pod") and key == "Image":
            result = image(value) or own_image(value, path.stem)
        elif section == "Container" and key in RAW_SHELL_KEYS:
            result = trailing_quote(key, value)
        if result:
            findings.append((result[0], f"{path}:{number}", result[1]))
    findings += naming(path, entries)
    if path.suffix == ".container":
        oneshot = any(s == "Service" and k == "Type" and v == "oneshot" for _, s, k, v in entries)
        for section, key, wanted, why in REQUIRED if not oneshot else ():
            values = [v for _, s, k, v in entries if s == section and k == key]
            if not values or (wanted and wanted not in values):
                setting = f"{key}={wanted or '…'}"
                findings.append(("FEHLER", str(path), f"[{section}] {setting} fehlt: {why}"))
    return findings


def plain(text):
    """Jinja grob entfernen, damit Quadlet die Syntax prüfen kann."""
    lines = [line for line in strip_jinja_blocks(text).splitlines() if not JINJA_STMT.match(line.strip())]
    return "\n".join(JINJA_EXPR.sub("jinja", line) for line in lines) + "\n"


def dryrun(files):
    quadlet = next((q for q in QUADLET if Path(q).exists()), None)
    if not quadlet:
        return [("FEHLER", "--dryrun", "Quadlet nicht gefunden (Paket podman)")]
    with tempfile.TemporaryDirectory() as tmp:
        for f in files:
            name = f.name[:-3] if f.name.endswith(".j2") else f.name
            Path(tmp, name).write_text(plain(f.read_text()))
        r = subprocess.run([quadlet, "-dryrun"], env={"QUADLET_UNIT_DIRS": tmp, "PATH": "/usr/bin:/bin"},
                           capture_output=True, text=True)
    errors = [line for line in r.stderr.splitlines() if "error" in line.lower() or "unsupported" in line.lower()]
    if r.returncode != 0 or errors:
        return [("FEHLER", "quadlet -dryrun", line) for line in (errors or [r.stderr.strip() or f"Rückgabe {r.returncode}"])]
    return []


def collect(arguments):
    files = []
    for argument in arguments:
        p = Path(argument)
        candidates = sorted(p.rglob("*")) if p.is_dir() else [p]
        files += [f for f in candidates if f.is_file() and f.name.removesuffix(".j2").endswith(UNIT_SUFFIXES)]
    return files


def main(argv):
    args = [a for a in argv if a != "--dryrun"]
    if not args or any(a.startswith("-") for a in args):
        print(__doc__, file=sys.stderr)
        return 2
    files = collect(args)
    if not files:
        print("keine Quadlet-Units gefunden", file=sys.stderr)
        return 2
    findings = []
    for f in files:
        findings += lint(Path(str(f).removesuffix(".j2")) if f.suffix == ".j2" else f, f.read_text())
    if "--dryrun" in argv:
        if shutil.which("podman") is None and not any(Path(q).exists() for q in QUADLET):
            findings.append(("FEHLER", "--dryrun", "podman nicht installiert"))
        else:
            findings += dryrun(files)
    for level, where, text in findings:
        print(f"{level} {where}: {text}")
    errors = sum(1 for f in findings if f[0] == "FEHLER")
    print(f"{len(files)} Units geprüft, {errors} Fehler, {len(findings) - errors} Warnungen")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
