# freehold-ci

Wiederverwendbare Workflows, Lint-Regeln, Build-Container.

## Lint für Quadlet-Units (`lint/quadlet-lint.py`)

Prüft die Quadlet-Units der Modulpakete schon im Build, auch als Jinja-Templates (`*.container`, `*.network`, … und `*.j2`). `havora apply` warnt auf dem Server zusätzlich bei fehlenden Pflichtfeldern; dieselben Regeln gelten hier als Fehler, damit nichts davon ausgeliefert wird.

| Regel | Fehler | Warnung |
|---|---|---|
| `PublishPort` | ohne Adresse (= alle), `0.0.0.0`, `[::]`, öffentliche Adresse | feste RFC-1918/ULA-Adresse (besser gerendert: `facts.service_ip`, `facts.wireguard_ip`) |
| `Image` | ohne Tag, `latest`, Tag ohne Version (`stable`) | Patch-Tag (`1.2.3`): `podman auto-update` holt so keine Fehlerkorrekturen |
| Pflicht je Container-Unit | fehlt `HealthCmd`, `Notify=healthy`, `HealthOnFailure=kill`, `Restart=on-failure`, `RestartSec`, `MemoryHigh` oder `MemoryMax` | – |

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

## Pakete veröffentlichen (`publish/`)

Composite-Action für die Modul-Repos: lädt die gebauten deb-Pakete nach jedem Push auf `main` in das Pulp-Repository `havora-testing`, Suite `trixie`, signiert mit dem bashclub-Schlüssel. **Übergang**, bis `apt.havora-it.de` steht; Paketquelle siehe `freehold-docs/architektur/repos.md` („apt-Repo“).

Solange freehold-ci privat ist, lädt Forgejo die Action nicht über die URL (403, der ganze Job scheitert schon beim Start). Die Repos holen freehold-ci deshalb mit `FREEHOLD_CI_TOKEN` und binden die Action lokal ein:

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
```

Ist freehold-ci öffentlich, reicht `uses: https://code.bashclub.org/freehold-office/freehold-ci/publish@main`.

- Pakete: Glob `packages`, Vorgabe `/havora-*.deb` (dort legt `tests/ci.sh` sie mit `dpkg-buildpackage` ab).
- `publish/check.sh` bricht ab, wenn ein Secret fehlt (nennt die fehlenden), wenn ein Branding-Paket (`havora-brand*`) dabei ist (Marke nicht eingetragen, Repo öffentlich erreichbar) oder wenn `bashclub/ci-tools` `pulp-publish@v1` den Parameter `deb-repository` noch nicht kennt – sonst landeten die Pakete im bashclub-Repository `deb-testing`.
- Hochladen und Publikation macht `bashclub/ci-tools` `pulp-publish` (`deb-repository: havora-testing`).

## Tests

`tests/run-in-container.sh`: pyflakes, shellcheck, pytest in `debian:trixie` (`SUITE=…` für andere Versionen).
