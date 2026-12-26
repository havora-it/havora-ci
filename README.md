# freehold-ci

Wiederverwendbare Workflows, Lint-Regeln, Build-Container.

## Lint für Quadlet-Units (`lint/quadlet-lint.py`)

Prüft die Quadlet-Units der Modulpakete schon im Build, auch als Jinja-Templates (`*.container`, `*.network`, … und `*.j2`). `havora apply` warnt auf dem Server zusätzlich bei fehlenden Pflichtfeldern; dieselben Regeln gelten hier als Fehler, damit nichts davon ausgeliefert wird.

| Regel | Fehler | Warnung |
|---|---|---|
| `PublishPort` | ohne Adresse (= alle), `0.0.0.0`, `[::]`, öffentliche Adresse | feste RFC-1918/ULA-Adresse (besser gerendert: `facts.service_ip`, `facts.wireguard_ip`) |
| `Image` | ohne Tag, `latest`, Tag ohne Version (`stable`) | Patch-Tag (`1.2.3`): `podman auto-update` holt so keine Fehlerkorrekturen |
| Pflicht je Container-Unit | fehlt `HealthCmd`, `Notify=healthy`, `HealthOnFailure=kill`, `Restart=on-failure`, `RestartSec`, `MemoryHigh` oder `MemoryMax` | – |
| `HealthCmd`, `HealthStartupCmd` | Wert endet mit `"` (außer ganz in `"…"` ohne weitere `"`): Quadlet (Podman 5.4.2) übernimmt den Wert roh und streicht das letzte `"`, die Shell meldet „Unterminated quoted string“, der Container wird nie healthy (havora-books 0.1.0). Ausweg: außen `'`, innen `"` | – |
| Namensschema (Entscheidung 2026-10-29, `freehold-docs/architektur/repos.md`) | Dateiname ohne `havora-`; `ContainerName`/`NetworkName`/`VolumeName`/`PodName` fehlt oder weicht vom Dateinamen ab (sonst hieße das Objekt `systemd-<datei>`) | Image aus `registry.havora-it.de` nicht unter `havora-<dienst>/<komponente>` oder mit anderem Dienst als im Dateinamen |

Erlaubt sind `127.0.0.1`/`::1` und Jinja-Platzhalter als Adresse (rendert `havora apply` zur internen Adresse), Digests (`@sha256:…`) und Tags aus der Konfiguration. Einmal-Container (`Type=oneshot`, z. B. Provisionierung) sind wie bei `havora apply` von den Pflichtfeldern ausgenommen.

`--dryrun` lässt zusätzlich Podmans Quadlet-Generator die Syntax prüfen (Jinja grob ersetzt), braucht das Paket `podman`.

```sh
python3 lint/quadlet-lint.py --dryrun ../freehold-identity/module/quadlet
```

In der CI eines Modul-Repos (Runner mit Debian und podman; solange freehold-ci ohne Anmeldung nicht abrufbar ist, braucht der Clone einen Token mit Leserecht, z. B. `${{ secrets.… }}` im Header):

```yaml
      - name: Quadlet-Lint
        run: |
          git clone -q --depth 1 https://code.bashclub.org/freehold-office/freehold-ci.git .ci
          python3 .ci/lint/quadlet-lint.py --dryrun module/quadlet
```

Rückgabe 0 ohne Fehler (Warnungen erlaubt), 1 mit Fehlern.

## Modul-CI (`module-test/`, `workflows/module-test.yml`, ADR 0046)

Die CI aller Modul-Repos in einem Baustein: freehold-core in der Version `core-ref` holen, `testkit/module-ci.sh` aus havora-core-testkit (Lint, pytest, Paketbau, lintian, Installationstest), Quadlet-Lint, Modulvertrag (`havora module lint` mit demselben Core), Versionssprung im Pull Request und Veröffentlichung nach `havora-testing` bei Push auf `main`.

Forgejo lädt Actions und Workflows anderer Repos über `uses:` nur, wenn sie ohne Anmeldung abrufbar sind. freehold-ci ist seit 2026-11-19 öffentlich, die Organisation `freehold-office` aber noch privat: Ohne Anmeldung antwortet Forgejo für das Repo mit 404. Probe in freehold-vault (Branch `probe-uses`, 2026-11-19): `uses: freehold-office/freehold-ci/workflows/module-test.yml@…` und die URL-Form scheitern sofort beim Anlegen des Laufs. Die Modul-Repos holen freehold-ci deshalb weiter mit `FREEHOLD_CI_TOKEN` und binden die Composite-Action lokal ein – das ist der ganze `test.yml`:

```yaml
name: Tests
on:
  push:
  pull_request:
  workflow_dispatch:
jobs:
  test:
    runs-on: debian-13
    steps:
      - uses: https://code.bashclub.org/bashclub/ci-tools/setup-distro@v1
      - uses: actions/checkout@v4
      - name: freehold-ci holen
        env:
          TOKEN: ${{ secrets.FREEHOLD_CI_TOKEN }}
        run: |
          auth=$(printf 'ci:%s' "$TOKEN" | base64 -w0)
          git -c http.extraHeader="Authorization: Basic $auth" clone -q --depth 1 -b v2 \
            https://code.bashclub.org/freehold-office/freehold-ci.git .freehold-ci
      - uses: ./.freehold-ci/module-test
        with:
          core-ref: v0.139.0
          token: ${{ secrets.FREEHOLD_CI_TOKEN }}
          pulp-url: ${{ secrets.PULP_URL }}
          pulp-user: ${{ secrets.PULP_USER }}
          pulp-password: ${{ secrets.PULP_PASSWORD }}
          signing-service: ${{ secrets.PULP_SIGNING_SERVICE }}
```

Ist auch die Organisation öffentlich (freehold-ci ohne Anmeldung abrufbar), schrumpft das auf `uses: freehold-office/freehold-ci/workflows/module-test.yml@v2` mit `core-ref` und `secrets: inherit`. Die Composite-Action allein per URL reicht nicht: Sie bindet für die Veröffentlichung `./.freehold-ci/publish` ein und braucht dafür den Clone.

**Versionen (Pinning, ADR 0046 mit Nachtrag 2026-12-25):** Repos nennen freehold-ci über einen festen Tag (`-b v2`, `-b v2.1.0`) und freehold-core über eine feste Version (`core-ref`). **Tags werden nie verschoben** (kein Force-Push, kein Löschen und Neuanlegen): Jeder neue Stand bekommt einen neuen Tag, kompatible Änderungen (neue optionale Eingabe, Fehlerkorrektur) eine neue Unterversion (`v2.1.0`), inkompatible (Eingabe entfällt, neue Pflicht im Repo) eine neue Hauptversion (`v3` mit `v3.0.0`). Tags setzt der Koordinator annotiert, nachdem die CI von `main` grün ist. Den Tag und `core-ref` hebt jedes Repo selbst per PR an; ein neuer Stand von freehold-ci oder ein neues Testkit bricht so keine fremde CI. Bestehende Tags: `v1`/`v1.0.0`, `v1.1.0`, `v2`/`v2.0.0` (mit `publish/urgency.py` und der Eingabe `havora-packages`).

Was ein Repo beisteuert: `tests/ci-packages` (weitere Debian-Pakete), `tests/install-check.sh` (eigene Prüfungen nach der Installation), Eingaben `quadlet-dirs` und `version-bump-ignore`.

## Pakete veröffentlichen (`publish/`)

Composite-Action für die Modul-Repos: lädt die gebauten deb-Pakete nach jedem Push auf `main` in das Pulp-Repository `havora-testing`. Während der Beta in **zwei Ziele** (Entscheidung 2026-11-25, `havora-infra` Bauplan E-28):

| Ziel | Suite | Schlüssel | Für | Eingaben |
|---|---|---|---|---|
| bashclub-Pulp (alt) | `trixie` | bashclub | E2E und Test-VMs auf pvebuild | `pulp-url`, `pulp-user`, `pulp-password`, `signing-service` |
| `apt.havora-it.de` (neu) | `trixie-testing` (`havora-deb-dists`, E-5) | Havora (E-26) | Freigabe nach `beta`, später Tester | `havora-pulp-url`, `havora-pulp-user`, `havora-pulp-password`, `havora-signing-service` |

Das neue Ziel läuft nach dem alten und wird übersprungen (`::notice::`), solange `havora-pulp-url` leer ist; die Repos können die Secrets `HAVORA_PULP_*` also schon durchreichen, bevor der neue Pulp steht. Paketquelle siehe `freehold-docs/architektur/repos.md` („apt-Repo“).

Solange freehold-ci ohne Anmeldung nicht abrufbar ist (Repo öffentlich, Organisation privat), lädt Forgejo die Action nicht über die URL (der ganze Job scheitert schon beim Start). Die Repos holen freehold-ci deshalb mit `FREEHOLD_CI_TOKEN` und binden die Action lokal ein:

```yaml
      - name: freehold-ci holen (Veröffentlichung)
        if: github.event_name == 'push' && github.ref == 'refs/heads/main'
        env:
          TOKEN: ${{ secrets.FREEHOLD_CI_TOKEN }}
        run: |
          if [ -z "$TOKEN" ]; then echo "::error::Org-Secret FREEHOLD_CI_TOKEN fehlt"; exit 1; fi
          auth=$(printf 'ci:%s' "$TOKEN" | base64 -w0)
          git -c http.extraHeader="Authorization: Basic $auth" clone -q --depth 1 -b main \
            https://code.bashclub.org/freehold-office/freehold-ci.git .freehold-ci
      - name: Veröffentlichen (havora-testing)
        if: github.event_name == 'push' && github.ref == 'refs/heads/main'
        uses: ./.freehold-ci/publish
        with:
          pulp-url: ${{ secrets.PULP_URL }}
          pulp-user: ${{ secrets.PULP_USER }}
          pulp-password: ${{ secrets.PULP_PASSWORD }}
          signing-service: ${{ secrets.PULP_SIGNING_SERVICE }}
          havora-pulp-url: ${{ secrets.HAVORA_PULP_URL }}
          havora-pulp-user: ${{ secrets.HAVORA_PULP_USER }}
          havora-pulp-password: ${{ secrets.HAVORA_PULP_PASSWORD }}
          havora-signing-service: ${{ secrets.HAVORA_PULP_SIGNING_SERVICE }}
```

Ist freehold-ci ohne Anmeldung abrufbar, reicht `uses: https://code.bashclub.org/freehold-office/freehold-ci/publish@main`.

- Pakete: Glob `packages`, Vorgabe `/havora-*.deb` (dort legt `tests/ci.sh` sie mit `dpkg-buildpackage` ab). Für das zweite Ziel kann `havora-packages` einen eigenen Glob setzen (leer = `packages`): havora-iso baut zwei Fassungen derselben Version, für den bashclub-Pulp mit der internen Quelle (E2E) und für `apt.havora-it.de` mit der öffentlichen Quelle des Kanals beta (`quellen.conf` ist ein conffile; die Freigabe prüft das, `promote_beta.py debs`).
- `publish/check.sh` bricht ab, wenn ein Secret fehlt (nennt die fehlenden), wenn ein Branding-Paket (`havora-brand*`) dabei ist (Marke nicht eingetragen, Repo öffentlich erreichbar) oder wenn `bashclub/ci-tools` `pulp-publish@v1` den Parameter `deb-repository` noch nicht kennt – sonst landeten die Pakete im bashclub-Repository `deb-testing`.
- **Kanal-Sperre (Testmodule):** Trägt ein Paket das Feld `Havora-Channel` (in `debian/control` als `XB-Havora-Channel: testing`), bricht `check.sh` ab, sobald `deb-repository` nicht `havora-<kanal>` ist. So kommt ein Testmodul wie `havora-books` nur nach `havora-testing`, nie nach stable bzw. in einen Release. Ausnahme (Entscheidung 2026-12-03): Kanal `testing` darf auch nach `havora-beta`. Eine künftige Freigabe nach stable (promote) muss Pakete mit diesem Feld auslassen; Pulp führt es als `custom_fields`. Lintian braucht dazu im Modul `debian/<paket>.lintian-overrides` mit `<paket>: unknown-field Havora-Channel`.
- **Jede Version nur einmal:** `check.sh` fragt die Pulp-API (lesend, mit denselben Zugangsdaten) für jedes Paket ab, ob `<paket>_<version>_<arch>` schon in der aktuellen Version des Repositorys liegt. Solche Pakete bleiben draußen (`::notice::`, bei anderem Inhalt `::warning::` mit dem Hinweis, die Version zu erhöhen); die CI bleibt grün. Sind alle Pakete schon da, entfällt der Upload-Schritt ganz. Grund: Pulp ersetzt beim Hochladen ein Paket gleicher Version durch die neuen Bytes – apt-Caches und Clients scheitern dann an Größe/Hash, und gleiche Version mit anderem Inhalt bricht den apt-Vertrag.
- Geprüft wird das Repository, nicht jede Suite aus `deb-dists` einzeln (Release-Komponenten darf der CI-Nutzer nicht lesen). Kommt eine Suite dazu, erreicht sie erst die nächste neue Version.
- Abbruch statt Upload, wenn Pulp nicht lesbar ist oder das Repository fehlt.
- Hochladen und Publikation macht `bashclub/ci-tools` `pulp-publish` (`deb-repository: havora-testing`).
- **Sicherheitsfix:** Trägt der oberste changelog-Eintrag eines Pakets `urgency=high` (bzw. `emergency`, `critical`), schreibt `publish/urgency.py` vor der Prüfung „jede Version nur einmal“ das Feld `Havora-Urgency: high` in die Steuerdaten (siehe unten). Die Freigabe nach beta setzt `URGENCY_STAMP=0` und übernimmt die Bytes aus testing unverändert.

### Sicherheitsfix kennzeichnen (ADR 0058, Nachtrag 2026-12-24)

Ein Havora-Paket, das eine Sicherheitslücke schließt, bekommt im obersten Eintrag von `debian/changelog` **`urgency=high`** und nennt die Kennung der Lücke:

```
havora-mail (0.57.1) unstable; urgency=high

  * Bulwark 1.23.1: behebt GHSA-xxxx-xxxx-xxxx (Sitzungsübernahme)

 -- …
```

Mehr ist im Repo nicht zu tun, kein Eingriff in `debian/rules` oder `debian/control`. Bei der Veröffentlichung (`publish/check.sh`) liest `publish/urgency.py` den obersten Eintrag aus dem Paket (`usr/share/doc/<paket>/changelog.Debian.gz` bzw. `changelog.gz`, sonst `debian/changelog` im Checkout bei gleicher Quelle und Version) und schreibt bei `urgency=high` das Feld `Havora-Urgency: high` in `DEBIAN/control`. Nur die Steuerdaten werden neu geschrieben, `data.tar` bleibt gleich; das Ergebnis ist reproduzierbar, damit beide Ziele dieselben Bytes bekommen. Pulp (pulp_deb ab 3.x) übernimmt das Feld als `custom_fields` in die `Packages`-Datei, wie `Havora-Channel`.

Auf dem Server:

```sh
apt-cache show havora-mail | grep -E '^(Version|Havora-Urgency):'
havora status | grep 'Sicherheitsupdate'
```

`havora status` meldet einen solchen Fix schon vor der Installation: „Sicherheitsupdate verfügbar, wird im Wartungsfenster <Zeit> eingespielt“ (WARN, nach 24 h CRIT). Installiert und angewendet wird er bei `updates.apply: window` im nächsten Wartungsfenster (Variante A); einen Schnellweg tagsüber gibt es erst mit havora-notify.

Regeln:

- Nur der oberste Eintrag zählt: Die Kennzeichnung gilt dieser Version. Kommt danach eine Version ohne Sicherheitsfix, bleibt die gekennzeichnete im Index stehen, und `havora status` meldet sie weiter, solange der Server älter ist.
- Nennt der oberste Eintrag `CVE-…` oder `GHSA-…` ohne `urgency=high`, warnt die Veröffentlichung (`::warning::`). Ist es wirklich kein Fix für Havora-Nutzer (z. B. nur ein Test), die Kennung anders schreiben oder die Warnung stehen lassen.
- Eine schon veröffentlichte Version lässt sich nicht nachträglich kennzeichnen („jede Version nur einmal“): Version erhöhen.
- Repos, die über `module-test` veröffentlichen (freehold-vault, freehold-turn), bekommen die Kennzeichnung ab dem Tag `v2` (beide seit 2026-12-25 umgestellt); mit `v1`/`v1.1.0` fehlt sie.

## Freigabe in den Kanal beta (`promote/`, `freigaben/beta/`)

Kanal `beta` auf `apt.havora-it.de` (Suite `trixie-beta`) und die Linien-Tags in `registry.havora-it.de` bekommen nur Stände aus einem bestandenen Volllauf; frei gibt der Koordinator (Entscheidung 2026-11-25, `havora-infra` Bauplan Abschnitt 3).

1. Freigabeliste aus dem Volllauf als `freigaben/beta/<JJJJ-MM-TT>-<n>.txt` per PR (wer freigibt, steht damit in Git):
   ```
   # Volllauf <lauf-id>, freehold-core <commit>
   deb havora-core 0.140.0 all
   image havora-proxy/caddy 2.11 sha256:<digest>
   ```
2. Workflow **Freigabe beta** (`.forgejo/workflows/promote-beta.yml`, nur `workflow_dispatch`) erst mit `probe: true`, dann `false`:
   - `promote_beta.py debs`: holt jedes Paket aus `/testing` bzw. `/thirdparty-testing` (InRelease mit `gpgv` gegen `promote/havora-archive-keyring.gpg`, Hash der Packages-Datei, Hash des Pakets); Pakete mit `Havora-Channel: testing` (oder `beta`) gehen mit, andere Kanäle bleiben draußen.
   - `promote_beta.py images-pruefen`: Digest und Signatur (`sha256-<digest>.sig`) liegen in der Registry – vor dem Veröffentlichen der Pakete.
   - `promote_beta.py release havora-beta trixie-beta havora-beta`: Release-Inhalt mit Origin `Havora` und Label `havora-beta` im Repository (Logik wie `havora-infra` `havora-pulp-init`, per REST mit den Rechten von `ci-promote`); fehlt er, wird er angelegt, abweichender Release-Inhalt der Suite entfernt und – wenn die Suite schon Pakete hat – neu veröffentlicht. Vor dem Upload, damit schon die erste Publikation Origin und Label trägt; `havora-pulp-init` muss danach nicht mehr laufen. Für stable später mit `havora-stable … havora-stable`.
   - `publish/check.sh` mit `DEB_REPOSITORY=havora-beta`, danach `pulp-publish` mit `deb-dists: trixie-beta`: dieselben Dateien, Pulp erkennt sie am Hash und ordnet sie nur der Suite `trixie-beta` zu.
   - `promote_beta.py pruefen .havora-beta beta trixie-beta havora-beta`: von außen `InRelease` mit `gpgv`, Origin, Label und jedes freigegebene Paket im Index (wartet kurz, falls ein Zwischenspeicher noch den alten Stand liefert).
   - `promote_beta.py images`: setzt den Linien-Tag per `skopeo copy` (Signaturprüfung mit der Produktions-`policy.json`, ohne Spiegel) auf den Digest der Liste; neu signiert wird nichts.
3. Rücknahme: Pakete über eine ältere Repository-Version von `havora-beta`; Images mit einer Liste der vorigen Digests.
4. Alte, verwundbare Stände entfernen: Liste `freigaben/beta/entfernen/<JJJJ-MM-TT>.txt` per PR, dann Workflow **Aus beta entfernen** (`.forgejo/workflows/entfernen-beta.yml`) erst mit `probe: true`, dann `false`:
   ```
   basis freigaben/beta/2026-12-21b.txt   # aktuelle Freigabe: was dort steht, bleibt
   deb havora-mail 0.52.2 all
   tag havora-mail/bulwark 1.22
   ```
   - `promote_beta.py entfernen`: verweigert Einträge der Basisliste, Versions-Tags und das Entfernen der neuesten Version eines Pakets; entfernt die Pakete samt Suite-Zuordnung (`package_release_components`, falls lesbar) aus `havora-beta`, veröffentlicht neu und löscht den Linien-Tag per `DELETE /v2/<name>/manifests/<tag>`. Der Digest und seine Versions-Tags bleiben (alte Listen bleiben nachvollziehbar). Fehlt das Recht zum Löschen in der Registry, bricht der Schritt mit einem Hinweis ab.
   - `promote_beta.py entfernt-pruefen`: von außen, keine der Versionen im Index von `beta/trixie-beta` (`gpgv`), jeder Tag liefert 404.

Secrets: Org `HAVORA_PULP_URL`, `HAVORA_PULP_SIGNING_SERVICE`, `HAVORA_REGISTRY_USER`/`_PASSWORD`; im Repo `HAVORA_PROMOTE_PULP_USER`/`_PASSWORD` (Pulp-Nutzer `ci-promote`, nur `havora-beta`). Der öffentliche apt-Schlüssel liegt als `promote/havora-archive-keyring.gpg` im Repo (E-26, erzeugt 2026-12-03, ADR 0019 Nachtrag „Mittelweg“): Primärschlüssel `9537890BC69E3419A2E3CA0C6E92D64E1128A6EF` (nur Zertifizieren, bis 2031-12-02), Signier-Unterschlüssel apt `74F33C14BF4C1605B987512DFA6EF350F69278A8` (Pulp Signing Service `havora-apt`, bis 2028-12-02). Dieselbe Datei ist `https://apt.havora-it.de/keys/havora-archive-keyring.asc` (dort ASCII).

## Versionssprung (`lint/version-bump.sh`)

Warnung im Pull Request (Rückgabe immer 0), wenn sich Dateien ändern, die ins Paket gehen, die Version aber gleich bleibt – ohne neue Version veröffentlicht `publish/` nichts. Version aus der ersten Zeile von `debian/changelog`, sonst `paket/VERSION`. Nicht als Paketdateien gelten `.forgejo/`, `tests/`, `docs/`, `debian/changelog`, `README*`, `LICENSE`, `.gitignore`, `.gitattributes` und `*.md` im Wurzelverzeichnis; weitere per `VERSION_BUMP_IGNORE` (regulärer Ausdruck).

```yaml
      - name: Versionssprung (freehold-ci, nur Warnung)
        if: github.event_name == 'pull_request'
        env:
          TOKEN: ${{ secrets.FREEHOLD_CI_TOKEN }}
        run: |
          auth=$(printf 'ci:%s' "$TOKEN" | base64 -w0)
          git -c http.extraHeader="Authorization: Basic $auth" clone -q --depth 1 -b main \
            https://code.bashclub.org/freehold-office/freehold-ci.git /tmp/freehold-ci-version
          sh /tmp/freehold-ci-version/lint/version-bump.sh "${{ github.base_ref }}"
```

## Modulvertrag (`lint/module-lint.sh`)

Prüft `module.yaml` eines Modul-Repos mit `havora module lint` (ab havora-core 0.39.0): Schema des Modulvertrags, `requires` für genutzte gemeinsame Dienste (`databases` → `db` bzw. `mariadb`, `valkey` → `valkey`), Hooks vorhanden und ausführbar. `requires` wird nur auf Namen geprüft, andere Module braucht der Lint nicht.

havora-core kommt als Clone von `freehold-core` (main) statt aus der Paketquelle havora-testing: So prüft die CI gegen den Kern, der als Nächstes ausgeliefert wird (testing hinkt bis zur Veröffentlichung hinterher), und es braucht keine weiteren Rechte als das Org-Secret `FREEHOLD_CI_TOKEN`, das die Modul-CI schon für freehold-ci nutzt. Fehlende Pakete (python3-yaml, -jsonschema, -jinja2) installiert das Skript als root selbst.

```yaml
      - name: Modulvertrag (havora module lint, freehold-ci)
        env:
          TOKEN: ${{ secrets.FREEHOLD_CI_TOKEN }}
        run: |
          if [ -z "$TOKEN" ]; then echo "::error::Org-Secret FREEHOLD_CI_TOKEN fehlt"; exit 1; fi
          auth=$(printf 'ci:%s' "$TOKEN" | base64 -w0)
          git -c http.extraHeader="Authorization: Basic $auth" clone -q --depth 1 -b main \
            https://code.bashclub.org/freehold-office/freehold-ci.git /tmp/freehold-ci-modlint
          sh /tmp/freehold-ci-modlint/lint/module-lint.sh module/module.yaml
```

Lokal mit vorhandenem Checkout: `HAVORA_CORE_SRC=../freehold-core sh ../freehold-ci/lint/module-lint.sh`. Rückgabe 0 ohne Fehler, 1 mit Fehlern, 2 bei fehlenden Voraussetzungen.

## Tests

`tests/ci.sh`: pyflakes, shellcheck, pytest (installiert die Pakete, nur in einem Wegwerf-Container); läuft in der CI (`.forgejo/workflows/test.yml`, Runner `debian-13`) bei jedem Push und Pull Request. Lokal: `tests/run-in-container.sh` in `debian:trixie` (`SUITE=…` für andere Versionen).

## Runner mit Podman (`runner/`)

Einrichtung des Org-Runners `freehold-runner-podman` (Labels `podman`, `kvm`) auf pvebuild: Host-Modus mit rootless Podman, Test-Registry als Spiegel mit Signaturprüfung wie in Produktion. Details in [`runner/README.md`](runner/README.md).

## Signiertes Image auspacken (`registry/image-rootfs.sh`)

Für Runner ohne Container-Laufzeit (z. B. `debian-13`): zieht ein Image aus `registry.havora-it.de` mit derselben Signaturregel wie in Produktion (`policy.json`: Standard reject, `sigstoreSigned` + `matchRepository`, Spiegel über `registries.conf`/`registries.d`) per skopeo und packt sein Dateisystem aus. Tests starten das Programm daraus per chroot (z. B. `HAVORA_TEST_CADDY_ROOTFS` in freehold-proxy). Braucht nur skopeo, tar und python3.

```sh
HAVORA_COSIGN_PUB=/usr/share/havora/keys/havora-cosign.pub HAVORA_MIRRORS=10.91.0.20 \
  sh registry/image-rootfs.sh havora-proxy/caddy:2.11 /tmp/caddy-rootfs
```

`HAVORA_MIRRORS`: Spiegel (Test-Registry, selbst signiert), leer = `registry.havora-it.de` direkt. Auf dem Runner `podman` sind beide Variablen gesetzt. Falscher Schlüssel oder fehlende Signatur: Abbruch.

## Zielgruppe und bestimmungsgemäße Verwendung

Havora Workspace ist eine Software für Unternehmen, Selbstständige und Organisationen (Unternehmer im Sinne von § 14 BGB). Sie ist dafür bestimmt, von fachkundigem Personal oder einem IT-Dienstleister auf einem eigenen Server installiert und betrieben zu werden, und ausschließlich für berufliche Zwecke gedacht. Ein Angebot an Verbraucher besteht nicht.

Der Quellcode in diesem Repository wird unentgeltlich unter der AGPL-3.0-or-later veröffentlicht, ohne Gewährleistung im Rahmen dieser Lizenz. Wer die Software aus diesem Repository selbst installiert und betreibt, tut das in eigener Verantwortung; Support, Updates und Betrieb sind nur Gegenstand eines gesonderten Vertrags mit Spille IT Solutions oder einem anderen Dienstleister.

Eine Haftung ist ausgeschlossen, soweit dies gesetzlich zulässig ist; die zwingende gesetzliche Haftung, insbesondere nach dem Produkthaftungsgesetz, bleibt unberührt.

### Sicherheitsregeln

Der Betrieb setzt voraus, dass der Betreiber diese Regeln einhält:

- Betrieb nur mit eingerichteter und regelmäßig geprüfter Datensicherung.
- Automatische Updates und Snapshots nicht abschalten.
- Dienste nur bewusst nach außen freigeben.

Einzelheiten stehen im Handbuch für Administratoren unter „Sicherheitskonzept“ (freehold-docs: `handbuch/admin/sicherheitskonzept.md`).

### Sicherheitslücken melden

Vermutete Sicherheitslücken bitte vertraulich an security@havora-it.de melden, nicht als öffentliches Ticket. Ablauf und unterstützte Versionen stehen in [SECURITY.md](SECURITY.md).

### Intended use

Havora Workspace is intended for businesses, self-employed professionals and organisations, for professional use only, installed and operated by qualified staff or an IT service provider. It is not offered to consumers. The source code is published free of charge under AGPL-3.0-or-later without warranty as set out in that licence; self-installation from this repository is at your own responsibility. Liability is excluded to the extent permitted by law; mandatory statutory liability, in particular under product liability law, remains unaffected.

Security rules for operators: run the server only with a configured and regularly tested backup; do not disable automatic updates and snapshots; expose services to the internet only deliberately. Details: administrator handbook, “Security concept” (freehold-docs: `handbuch/admin/sicherheitskonzept.md`).

Please report suspected vulnerabilities privately to security@havora-it.de, not as a public issue; see [SECURITY.md](SECURITY.md).
