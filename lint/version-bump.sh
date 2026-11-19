#!/bin/sh
# Versionssprung im Pull Request prüfen (nur Warnung, Rückgabe immer 0):
# Ändern sich Dateien, die ins Paket gehen, ohne dass die Version steigt,
# gibt es eine Warnung. Hintergrund: publish/ veröffentlicht jede Version
# nur einmal, Änderungen ohne neue Version kommen also nie in havora-testing.
#
# Version: erste Zeile von debian/changelog, sonst paket/VERSION.
# Nicht im Paket (keine Warnung): .forgejo/, tests/, docs/, debian/changelog,
# README*, LICENSE, .gitignore, .gitattributes, *.md im Wurzelverzeichnis.
#
# Aufruf im Repo-Checkout: version-bump.sh [Zielbranch]
#   (Standard: $GITHUB_BASE_REF, in Forgejo Actions bei pull_request gesetzt)
# Umgebung:
#   VERSION_BUMP_IGNORE  weiterer regulärer Ausdruck (grep -E) für Pfade
#                        außerhalb des Pakets
set -eu
base=${1:-${GITHUB_BASE_REF:-}}
if [ -z "$base" ]; then
	echo "Versionssprung: kein Zielbranch (kein Pull Request), nichts zu prüfen"
	exit 0
fi

warn() { echo "::warning::$*"; exit 0; }

# actions/checkout holt nur einen Commit; für die Merge-Basis beide Seiten
if [ "$(git rev-parse --is-shallow-repository)" = true ]; then
	git fetch -q --unshallow origin 2>/dev/null || true
fi
git fetch -q origin "+refs/heads/$base:refs/remotes/origin/$base" \
	|| warn "Versionssprung: Zielbranch $base nicht abrufbar, Prüfung übersprungen"
mb=$(git merge-base "origin/$base" HEAD) \
	|| warn "Versionssprung: keine Merge-Basis mit $base, Prüfung übersprungen"

version_at() {
	if git cat-file -e "$1:debian/changelog" 2>/dev/null; then
		git show "$1:debian/changelog" | sed -n '1s/^[^ ]* (\([^)]*\)).*/\1/p'
	elif git cat-file -e "$1:paket/VERSION" 2>/dev/null; then
		git show "$1:paket/VERSION" | head -n 1
	fi
}
old=$(version_at "$mb")
new=$(version_at HEAD)
if [ -z "$new" ]; then
	echo "Versionssprung: weder debian/changelog noch paket/VERSION, nichts zu prüfen"
	exit 0
fi

ignore='^(\.forgejo/|tests?/|docs?/|debian/changelog$|README|LICENSE|\.gitignore$|\.gitattributes$|[^/]*\.md$)'
changed=$(git diff --name-only "$mb" HEAD | grep -Ev "$ignore" || true)
if [ -n "${VERSION_BUMP_IGNORE:-}" ] && [ -n "$changed" ]; then
	changed=$(printf '%s\n' "$changed" | grep -Ev "$VERSION_BUMP_IGNORE" || true)
fi

if [ -z "$changed" ]; then
	echo "Versionssprung: keine Paketdateien geändert ($old → $new)"
elif [ "$old" = "$new" ]; then
	n=$(printf '%s\n' "$changed" | wc -l)
	list=$(printf '%s\n' "$changed" | head -n 10 | tr '\n' ' ')
	echo "::warning::Paketdateien geändert ($n: $list), Version bleibt $new – ohne neue Version wird nichts veröffentlicht (havora-testing)"
else
	echo "Versionssprung: $old → $new"
fi
