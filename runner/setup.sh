#!/bin/sh
# Richtet die Runner-VM ein (als root in der VM, idempotent):
# Werkzeuge, Nutzer runner (rootless Podman, KVM), Registry-Spiegel und
# Signaturprüfung, forgejo-runner, Aufräum-Timer.
#   sh setup.sh            einrichten bzw. aktualisieren
# Registrieren danach einmalig mit register.sh.
set -eu
FORGEJO_RUNNER_VERSION=13.2.1
FORGEJO_RUNNER_SHA256_AMD64=bb369fe1ecb50fdc983c0b1d993f19b0920df6e5864511892b3cdbf16d858b34
FORGEJO_RUNNER_SHA256_ARM64=eeddb7902f79abe488972f4189fbe3ea02762ee827d1b406b469420bf0d62dd9
# subuid-Bereich: Samba AD braucht ≥ 3,1 Mio. (ADR 0017), daher 4 Mio.
SUBID_START=1000000
SUBID_COUNT=4194304

cd "$(dirname "$0")"
files=$PWD/files
[ "$(id -u)" = 0 ] || { echo "setup.sh als root ausführen" >&2; exit 1; }

echo "== Pakete"
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
# Werkzeug der Jobs (Host-Modus: Jobs können nichts nachinstallieren)
apt-get install -qq -y --no-install-recommends \
	ca-certificates curl git jq xz-utils zstd gnupg unzip rsync \
	podman buildah skopeo crun uidmap passt slirp4netns fuse-overlayfs \
	dbus-user-session systemd-container \
	nodejs \
	python3 python3-pytest python3-yaml python3-jsonschema python3-jinja2 python3-requests \
	shellcheck \
	qemu-system-x86 qemu-utils ovmf qemu-user-static \
	systemd-zram-generator \
	unattended-upgrades apt-listchanges >/dev/null

echo "== Swap (zram)"
# Bau-Spitzen (Stalwart linkt mit bis zu ~16 GB) ohne Swap auf der Platte
install -D -m 0644 "$files/zram-generator.conf" /etc/systemd/zram-generator.conf
systemctl daemon-reload
systemctl restart systemd-zram-setup@zram0.service

echo "== Nutzer runner"
if ! id runner >/dev/null 2>&1; then
	useradd --create-home --home-dir /var/lib/forgejo-runner --shell /bin/bash \
		--comment "Forgejo Runner" runner
fi
usermod -aG kvm runner
for f in /etc/subuid /etc/subgid; do
	if ! grep -q '^runner:' "$f"; then
		echo "runner:$SUBID_START:$SUBID_COUNT" >>"$f"
	fi
done
loginctl enable-linger runner
uid=$(id -u runner)
install -d -o runner -g runner /var/lib/forgejo-runner/work /var/lib/forgejo-runner/cache

echo "== Registry und Signaturprüfung"
install -D -m 0644 "$files/havora-cosign.pub" /usr/share/havora/keys/havora-cosign.pub
install -D -m 0644 "$files/50-havora-mirror.conf" /etc/containers/registries.conf.d/50-havora-mirror.conf
install -D -m 0644 "$files/havora.yaml" /etc/containers/registries.d/havora.yaml
install -D -m 0644 "$files/policy.json" /etc/containers/policy.json
install -D -m 0644 "$files/policy-production.json" /etc/havora-ci/policy-production.json

echo "== forgejo-runner $FORGEJO_RUNNER_VERSION"
case $(dpkg --print-architecture) in
amd64) arch=amd64 sum=$FORGEJO_RUNNER_SHA256_AMD64 ;;
arm64) arch=arm64 sum=$FORGEJO_RUNNER_SHA256_ARM64 ;;
*) echo "Architektur nicht unterstützt" >&2; exit 1 ;;
esac
if ! /usr/local/bin/forgejo-runner --version 2>/dev/null | grep -qw "v$FORGEJO_RUNNER_VERSION"; then
	tmp=$(mktemp -d)
	trap 'rm -rf "${tmp:?}"' EXIT
	curl -fsSL --retry 3 -o "$tmp/forgejo-runner" \
		"https://code.forgejo.org/forgejo/runner/releases/download/v$FORGEJO_RUNNER_VERSION/forgejo-runner-$FORGEJO_RUNNER_VERSION-linux-$arch"
	echo "$sum  $tmp/forgejo-runner" | sha256sum -c --quiet -
	install -m 0755 "$tmp/forgejo-runner" /usr/local/bin/forgejo-runner
fi
/usr/local/bin/forgejo-runner --version

install -D -m 0644 "$files/config.yaml" /etc/forgejo-runner/config.yaml
install -D -m 0755 "$files/runner-cleanup.sh" /usr/local/lib/forgejo-runner/runner-cleanup.sh
for u in forgejo-runner.service runner-cleanup.service runner-cleanup.timer; do
	sed "s/@RUNNER_UID@/$uid/g" "$files/$u" >"/etc/systemd/system/$u"
done
systemctl daemon-reload
systemctl start "user@$uid.service"
systemctl enable --now runner-cleanup.timer
# Podman des Nutzers auf die neue Konfiguration bringen (subuid, Speicher)
cd /var/lib/forgejo-runner
runuser -u runner -- env XDG_RUNTIME_DIR="/run/user/$uid" \
	DBUS_SESSION_BUS_ADDRESS="unix:path=/run/user/$uid/bus" podman system migrate

if [ -s /var/lib/forgejo-runner/.runner ]; then
	systemctl enable forgejo-runner.service
	systemctl restart forgejo-runner.service
	echo "forgejo-runner läuft"
else
	echo "Noch nicht registriert: register.sh <token-datei>"
fi
