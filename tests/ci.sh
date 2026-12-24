#!/bin/sh
# Lint und Tests von freehold-ci, als root in einem Wegwerf-Container
# (CI-Runner debian-13 bzw. tests/run-in-container.sh): installiert Pakete.
set -eu
cd "$(dirname "$0")/.."
apt-get update -qq
DEBIAN_FRONTEND=noninteractive apt-get install -qq -y --no-install-recommends \
	python3 python3-pytest pyflakes3 shellcheck podman jq git gpg gpgv sqop >/dev/null
pyflakes3 lint tests promote publish
shellcheck tests/*.sh publish/*.sh lint/*.sh
python3 -m pytest -q -p no:cacheprovider tests
