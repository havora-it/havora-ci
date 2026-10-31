#!/bin/bash
# Vorprüfung für publish/action.yml. Umgebung: PULP_URL, PULP_USER,
# PULP_PASSWORD, PULP_SIGNING_SERVICE, PACKAGES (Glob), OUT (Zielverzeichnis).
# CI_TOOLS_ACTION_URL zum Testen übersteuerbar.
set -euo pipefail
: "${PACKAGES:?}" "${OUT:?}"
CI_TOOLS_ACTION_URL=${CI_TOOLS_ACTION_URL:-https://code.bashclub.org/bashclub/ci-tools/raw/tag/v1/pulp-publish/action.yml}

missing=()
for v in PULP_URL PULP_USER PULP_PASSWORD PULP_SIGNING_SERVICE; do
	[[ -n ${!v:-} ]] || missing+=("$v")
done
if (( ${#missing[@]} )); then
	echo "::error::Secrets fehlen (Org freehold-office): ${missing[*]}"
	exit 1
fi

# Marke nicht eingetragen: Branding-Paket bleibt draußen, bis Thorsten
# über die Sichtbarkeit des Repos entschieden hat
shopt -s nullglob
# shellcheck disable=SC2206 # Glob soll sich hier entfalten
debs=($PACKAGES)
(( ${#debs[@]} )) || { echo "::error::keine Pakete gefunden: $PACKAGES"; exit 1; }
rm -rf "${OUT:?}"; mkdir -p "$OUT"
for f in "${debs[@]}"; do
	case $(basename "$f") in
	havora-brand*)
		echo "::error::$(basename "$f"): Branding-Paket wird nicht veröffentlicht"
		exit 1 ;;
	esac
	cp "$f" "$OUT/"
	echo "Paket: $(basename "$f")"
done

# pulp-publish@v1 ohne deb-repository würde in deb-testing (bashclub)
# veröffentlichen
if ! curl -fsS "$CI_TOOLS_ACTION_URL" | grep -q '^ *deb-repository:'; then
	echo "::error::bashclub/ci-tools pulp-publish@v1 kennt deb-repository noch nicht (oder ist nicht erreichbar) – Abbruch, sonst landen die Pakete in deb-testing"
	exit 1
fi
