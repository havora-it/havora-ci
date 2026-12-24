#!/bin/bash
# Vorprüfung für publish/action.yml. Umgebung: PULP_URL, PULP_USER,
# PULP_PASSWORD, PULP_SIGNING_SERVICE, PACKAGES (Glob), OUT (Zielverzeichnis),
# DEB_REPOSITORY. CI_TOOLS_ACTION_URL zum Testen übersteuerbar.
# Ergebnis publish=true|false nach $GITHUB_OUTPUT (sonst auf stdout):
# Eine Version, die schon im Repository liegt, wird nie neu hochgeladen.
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
done

# Kanal-Sperre: Ein Paket mit dem Feld Havora-Channel (debian/control:
# XB-Havora-Channel) darf nur in das genannte Repository havora-<kanal>,
# z. B. Testmodule wie havora-books nur nach havora-testing, nie nach
# stable bzw. in einen Release. Ausnahme (Entscheidung 2026-12-03): Kanal
# testing darf auch nach havora-beta; die Freigabe (promote) lässt sie dafür
# durch, alle anderen Kanäle aus
for f in "${debs[@]}"; do
	channel=$(dpkg-deb -f "$f" Havora-Channel 2>/dev/null || true)
	repo=${DEB_REPOSITORY:-havora-testing}
	[[ -z $channel || $repo == "havora-$channel" ]] && continue
	[[ $channel == testing && $repo == havora-beta ]] && continue
	allowed="havora-$channel"
	[[ $channel == testing ]] && allowed="havora-testing oder havora-beta"
	echo "::error::$(basename "$f"): nur für $allowed (Havora-Channel: $channel), nicht für $repo"
	exit 1
done

# pulp-publish@v1 ohne deb-repository würde in deb-testing (bashclub)
# veröffentlichen
if ! curl -fsS "$CI_TOOLS_ACTION_URL" | grep -q '^ *deb-repository:'; then
	echo "::error::bashclub/ci-tools pulp-publish@v1 kennt deb-repository noch nicht (oder ist nicht erreichbar) – Abbruch, sonst landen die Pakete in deb-testing"
	exit 1
fi

# Sicherheitsfix kennzeichnen (ADR 0058, Nachtrag 2026-12-24): oberster
# changelog-Eintrag mit urgency=high → Feld Havora-Urgency: high in den
# Steuerdaten, damit es im Paketindex steht und havora status einen
# verfügbaren Fix vor der Installation meldet. Reproduzierbar, deshalb vor
# der Prüfung „jede Version nur einmal“. Die Freigabe nach beta setzt
# URGENCY_STAMP=0: Sie übernimmt die Bytes aus testing unverändert.
if [[ ${URGENCY_STAMP:-1} != 0 ]]; then
	stamped=$(mktemp -d)
	# shellcheck disable=SC2064 # Pfad jetzt festhalten
	trap "rm -rf '$stamped'" EXIT
	list=$(python3 "$(dirname "$0")/urgency.py" "$stamped" "${debs[@]}")
	mapfile -t debs <<<"$list"
fi

# Jede Version nur einmal: Pulp ersetzt beim Hochladen ein Paket gleicher
# Version durch die neuen Bytes. Clients und apt-Caches scheitern dann an
# Größe/Hash, und gleiche Version mit anderem Inhalt bricht den apt-Vertrag.
# Ein Paket, das schon in der aktuellen Repository-Version liegt, bleibt
# deshalb draußen. Geprüft wird das Repository, nicht jede Suite einzeln:
# Release-Komponenten darf der CI-Nutzer in Pulp nicht lesen (403). Kommt
# eine neue Suite dazu, erreicht sie erst die nächste neue Version.
DEB_REPOSITORY=${DEB_REPOSITORY:-havora-testing}
API=${PULP_URL%/}/pulp/api/v3
get() { curl -fsS -u "$PULP_USER:$PULP_PASSWORD" "$1"; }
uri() { jq -rn --arg v "$1" '$v|@uri'; }
fail() { echo "::error::$*"; exit 1; }

repo=$(get "$API/repositories/deb/apt/?name=$(uri "$DEB_REPOSITORY")") \
	|| fail "Pulp nicht erreichbar oder Repository $DEB_REPOSITORY nicht lesbar – Abbruch, statt womöglich vorhandene Versionen zu ersetzen"
repo_href=$(jq -re '.results[0].pulp_href' <<<"$repo") || fail "deb-Repository $DEB_REPOSITORY nicht gefunden"
lv=$(jq -r '.results[0].latest_version_href' <<<"$repo")

new=0
for f in "${debs[@]}"; do
	name=$(dpkg-deb -f "$f" Package); ver=$(dpkg-deb -f "$f" Version); arch=$(dpkg-deb -f "$f" Architecture)
	# leerer Filter hieße für Pulp „beliebiges Paket“
	[[ -n $name && -n $ver && -n $arch ]] || fail "$(basename "$f"): Package/Version/Architecture nicht lesbar"
	id="${name}_${ver}_$arch"
	pkg=$(get "$API/content/deb/packages/?repository_version=$lv&package=$(uri "$name")&version=$(uri "$ver")&architecture=$(uri "$arch")&fields=pulp_href,sha256") \
		|| fail "Pulp-Abfrage fehlgeschlagen ($id)"
	if [[ -z $(jq -r '.results[0].pulp_href // ""' <<<"$pkg") ]]; then
		cp "$f" "$OUT/"
		echo "Paket: $id – neu, wird veröffentlicht"
		new=$((new + 1))
	elif [[ $(sha256sum "$f" | cut -d' ' -f1) == "$(jq -r '.results[0].sha256' <<<"$pkg")" ]]; then
		echo "::notice::$id liegt schon in $DEB_REPOSITORY, übersprungen"
	else
		echo "::warning::$id liegt schon in $DEB_REPOSITORY mit anderem Inhalt, übersprungen – für Änderungen am Paket die Version erhöhen"
	fi
done

if (( new )); then
	result=true
else
	result=false
	echo "Nichts zu veröffentlichen: alle Versionen liegen schon in $DEB_REPOSITORY"
	# Sonst holt nur die nächste neue Version eine gescheiterte Publikation nach
	pub=$(get "$API/publications/deb/apt/?repository=$repo_href&ordering=-pulp_created&limit=1&fields=repository_version" 2>/dev/null \
		| jq -r '.results[0].repository_version // ""') || pub=""
	if [[ -n $pub && $pub != "$lv" ]]; then
		echo "::warning::Letzte Publikation von $DEB_REPOSITORY zeigt auf $pub, aktuell ist $lv – Publikation von Hand nachholen"
	fi
fi
echo "publish=$result" >>"${GITHUB_OUTPUT:-/dev/stdout}"
