#!/bin/sh
# Tests von freehold-ci in einem frischen Container debian:$SUITE (Standard trixie)
set -eu
SUITE=${SUITE:-trixie}
cd "$(dirname "$0")/.."
exec podman run --rm -v "$PWD:/src:ro,Z" "docker.io/library/debian:$SUITE" sh -euc '
	apt-get update -qq
	DEBIAN_FRONTEND=noninteractive apt-get install -qq -y --no-install-recommends \
		python3 python3-pytest pyflakes3 shellcheck podman jq git gpg gpgv sqop >/dev/null
	cd /src
	pyflakes3 lint tests promote publish
	shellcheck tests/*.sh publish/*.sh lint/*.sh
	python3 -m pytest -q -p no:cacheprovider tests
'
