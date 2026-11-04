# Forgejo-Runner mit Podman (`freehold-runner-podman`)

Eigener Runner der Org `freehold-office` für Jobs, die Podman, die Test-Registry oder KVM brauchen:
Tests gegen das echte, signierte Image (z. B. `test_caddy.py` mit `havora-proxy/caddy:2.11`),
Bau und Kurztest der Images (`freehold-images`), VM-Tests. Der Container-Runner `debian-13` kann das
nicht (unprivilegierter Container ohne Podman, ohne Zugang zur Registry).

| | |
|---|---|
| Ort | pvebuild, VM **9401** `freehold-runner-podman`, 10.91.0.41 (vmbr1, Testnetz) |
| System | Debian 13, 4 vCPU (`cpu: host`), 8 GB RAM + 8 GB zram-Swap (zstd), 40 GB |
| Runner | forgejo-runner 13.2.1 (Version und Prüfsumme in `setup.sh`), Systemdienst `forgejo-runner` |
| Labels | `podman` und `kvm` (beide Host-Modus) |
| Jobs | als Nutzer `runner` (kein root, kein sudo), rootless Podman, Gruppe `kvm`, ein Job zugleich |

## Ausführung: Host-Modus

Die Jobs laufen direkt auf der VM als Nutzer `runner`, nicht in einem Job-Container. Podman in einem
Job-Container bräuchte privilegierte Container oder den durchgereichten Podman-Socket (dann ist der
Job root-gleich gegenüber dem Host-Podman), und `/dev/kvm` müsste zusätzlich hinein. Rootless Podman auf
Debian 13 entspricht außerdem der Produktion.

Folgen für Workflows:

- `runs-on: podman` (bzw. `kvm` für VM-Tests).
- Kein `apt-get install` im Job: Das Werkzeug liegt fest auf der VM (Liste in `setup.sh`: podman, buildah,
  skopeo, python3-pytest/-yaml/-jsonschema/-jinja2, shellcheck, qemu-system-x86, ovmf, qemu-user-static
  (fremde Architekturen per binfmt), nodejs …).
  Fehlt etwas, per PR hier ergänzen und `setup.sh` erneut ausführen.
- `actions/checkout@v4` geht (nodejs ist installiert).
- Container mit `--rm` und eindeutigen Namen starten; der Image-Speicher bleibt zwischen Jobs als Cache.
- Der Runner ist für die Repos der Org gedacht (vertrauenswürdiger Code). Werden die Repos öffentlich,
  Pull-Requests aus Forks nicht auf `podman`/`kvm` laufen lassen.

## Registry und Signaturprüfung

`registry.havora-it.de` ist aus dem Testnetz nicht erreichbar. Die Test-Registry auf der Infra-VM
(10.91.0.20) spiegelt die Images samt cosign-Signaturen (`sha256-….sig`) und ist als Spiegel eingetragen.

| Datei auf der VM | Inhalt |
|---|---|
| `/etc/containers/registries.conf.d/50-havora-mirror.conf` | Spiegel 10.91.0.20 für `registry.havora-it.de` (selbst signiert, TLS ungeprüft) |
| `/etc/containers/registries.d/havora.yaml` | `use-sigstore-attachments` für Registry und Spiegel (wie havora-host) |
| `/usr/share/havora/keys/havora-cosign.pub` | Produktionsschlüssel (Kopie aus freehold-core `share/keys/`) |
| `/etc/containers/policy.json` | `registry.havora-it.de`: **sigstoreSigned + matchRepository** wie in Produktion; andere Registries erlaubt (Bau-Grundlagen, Test-Registry direkt) |
| `/etc/havora-ci/policy-production.json` | genaue Kopie der Produktionsregel (Standard reject), z. B. `skopeo --policy "$HAVORA_POLICY_PRODUCTION" …` |

Ein Image unter dem Namen `registry.havora-it.de/…` kommt also nur mit gültiger Signatur auf den Runner
(`podman pull registry.havora-it.de/havora-proxy/caddy:2.11`). Der Runner setzt für alle Jobs
`HAVORA_MIRRORS=10.91.0.20`, `HAVORA_COSIGN_PUB` und `HAVORA_POLICY_PRODUCTION`.

Ändert sich der Schlüssel in freehold-core, hier `files/havora-cosign.pub` mitziehen.

## Netz

Keine Änderung an der Sandbox-Firewall von pvebuild (`/etc/nftables-sandbox-nat.conf`) nötig:
Forgejo (`code.bashclub.org`), Debian und `code.forgejo.org` gehen per NAT ins Internet,
Test-Registry und apt-Cache liegen im selben Netz (10.91.0.20). Private Netze bleiben gesperrt.

## Aufräumen

`runner-cleanup.timer` (stündlich, als `runner`): Container älter als 6 h löschen,
`podman system prune --all --volumes --filter until=48h`, Job-Verzeichnisse und `/tmp`-Reste des Nutzers
älter als 24 h löschen. Der Job-Timeout ist 3 h.

## Einrichten

Auf pvebuild (als root, aus einem Klon dieses Repos):

```sh
sh runner/proxmox-vm.sh        # VM 9401 anlegen (nur wenn frei) und setup.sh ausführen
```

Registrieren, einmalig: In Forgejo unter **freehold-office → Einstellungen → Actions → Runner →
„Neuen Runner erstellen“** das Registrierungs-Token kopieren, dann

```sh
ssh root@10.91.0.41
umask 077; cat > /root/runner-token      # Token einfügen, Strg-D
sh /root/runner/register.sh /root/runner-token
```

`register.sh` löscht die Token-Datei; das Runner-Geheimnis liegt danach nur in
`/var/lib/forgejo-runner/.runner` auf der VM.

## Aktualisieren

- Debian: `unattended-upgrades` (Sicherheitsupdates), Neustart von Hand.
- forgejo-runner: `FORGEJO_RUNNER_VERSION` und Prüfsummen in `setup.sh` anheben (PR), dann auf pvebuild
  `sh runner/proxmox-vm.sh` (richtet nur neu ein, die Registrierung bleibt).
