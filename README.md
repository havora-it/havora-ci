# freehold-ci

Wiederverwendbare Workflows, Lint-Regeln, Build-Container.

## Lint für Quadlet-Units (`lint/quadlet-lint.py`)

Prüft die Quadlet-Units der Modulpakete schon im Build, auch als Jinja-Templates (`*.container`, `*.network`, … und `*.j2`). `havora apply` warnt auf dem Server zusätzlich bei fehlenden Pflichtfeldern; dieselben Regeln gelten hier als Fehler, damit nichts davon ausgeliefert wird.

| Regel | Fehler | Warnung |
|---|---|---|
| `PublishPort` | ohne Adresse (= alle), `0.0.0.0`, `[::]`, öffentliche Adresse | feste RFC-1918/ULA-Adresse (besser gerendert: `facts.service_ip`, `facts.wireguard_ip`) |
| `Image` | ohne Tag, `latest`, Tag ohne Version (`stable`) | Patch-Tag (`1.2.3`): `podman auto-update` holt so keine Fehlerkorrekturen |
| Pflicht je Container-Unit | fehlt `HealthCmd`, `Notify=healthy`, `HealthOnFailure=kill`, `Restart=on-failure`, `RestartSec`, `MemoryHigh` oder `MemoryMax` | – |
| Namensschema (Entscheidung 2026-10-29, `freehold-docs/architektur/repos.md`) | Dateiname ohne `havora-`; `ContainerName`/`NetworkName`/`VolumeName`/`PodName` fehlt oder weicht vom Dateinamen ab (sonst hieße das Objekt `systemd-<datei>`) | Image aus `registry.havora-it.de` nicht unter `havora-<dienst>/<komponente>` oder mit anderem Dienst als im Dateinamen |

Erlaubt sind `127.0.0.1`/`::1` und Jinja-Platzhalter als Adresse (rendert `havora apply` zur internen Adresse), Digests (`@sha256:…`) und Tags aus der Konfiguration. Einmal-Container (`Type=oneshot`, z. B. Provisionierung) sind wie bei `havora apply` von den Pflichtfeldern ausgenommen.

`--dryrun` lässt zusätzlich Podmans Quadlet-Generator die Syntax prüfen (Jinja grob ersetzt), braucht das Paket `podman`.

```sh
python3 lint/quadlet-lint.py --dryrun ../freehold-identity/module/quadlet
```

In der CI eines Modul-Repos (Runner mit Debian und podman; solange die Repos privat sind, braucht der Clone einen Token mit Leserecht, z. B. `${{ secrets.… }}` im Header):

```yaml
      - name: Quadlet-Lint
        run: |
          git clone -q --depth 1 https://code.bashclub.org/freehold-office/freehold-ci.git .ci
          python3 .ci/lint/quadlet-lint.py --dryrun module/quadlet
```

Rückgabe 0 ohne Fehler (Warnungen erlaubt), 1 mit Fehlern.

## Tests

`tests/run-in-container.sh`: pyflakes, shellcheck, pytest in `debian:trixie` (`SUITE=…` für andere Versionen).
