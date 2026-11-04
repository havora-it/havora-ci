#!/bin/sh
# Modulvertrag eines Modul-Repos mit dem aktuellen havora-core prüfen
# (havora module lint, ab havora-core 0.39.0): Schema von module.yaml,
# requires für genutzte gemeinsame Dienste (databases, valkey), Hooks.
#
# havora-core kommt aus dem Quellbaum von freehold-core (main), nicht aus
# der Paketquelle: so prüft die CI gegen den Kern, der als Nächstes
# ausgeliefert wird, und braucht nur das Org-Secret FREEHOLD_CI_TOKEN, das
# die Modul-CI ohnehin für freehold-ci nutzt.
#
# Aufruf: module-lint.sh [module.yaml|Modulverzeichnis ...]
#   (Standard: module/module.yaml)
# Umgebung:
#   HAVORA_CORE_SRC  vorhandener Checkout von freehold-core (dann kein Clone)
#   TOKEN            Token mit Leserecht auf freehold-core (für den Clone)
#   HAVORA_CORE_REF  Branch von freehold-core (Standard: main)
# Rückgabe 0 ohne Fehler, sonst 1 (bzw. 2 bei fehlenden Voraussetzungen).
set -eu
[ $# -gt 0 ] || set -- module/module.yaml

missing=
for m in yaml jsonschema jinja2; do
	python3 -c "import $m" 2>/dev/null || missing="$missing python3-$m"
done
if [ -n "$missing" ]; then
	if [ "$(id -u)" -ne 0 ]; then
		echo "FEHLER: es fehlen Pakete:$missing" >&2
		exit 2
	fi
	# shellcheck disable=SC2086
	DEBIAN_FRONTEND=noninteractive apt-get install -qq -y --no-install-recommends $missing >/dev/null
fi

core=${HAVORA_CORE_SRC:-}
if [ -z "$core" ]; then
	if [ -z "${TOKEN:-}" ]; then
		echo "FEHLER: HAVORA_CORE_SRC oder TOKEN (Leserecht auf freehold-core) nötig" >&2
		exit 2
	fi
	core=$(mktemp -d)
	trap 'rm -rf "${core:?}"' EXIT
	auth=$(printf 'ci:%s' "$TOKEN" | base64 -w0)
	git -c http.extraHeader="Authorization: Basic $auth" clone -q --depth 1 -b "${HAVORA_CORE_REF:-main}" \
		https://code.bashclub.org/freehold-office/freehold-core.git "$core"
fi
echo "havora-core: $(git -C "$core" log --oneline -1 2>/dev/null || echo "$core")"
PYTHONPATH="$core" python3 -m havora module lint "$@"
