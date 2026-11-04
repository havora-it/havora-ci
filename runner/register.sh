#!/bin/sh
# Registriert den Runner einmalig bei der Org freehold-office (als root in
# der VM, nach setup.sh). Das Registrierungs-Token kommt aus einer Datei
# (Org → Einstellungen → Actions → Runner → „Neuen Runner erstellen“) und
# wird danach gelöscht; nichts davon gehört ins Repo.
#   sh register.sh /root/runner-token [name]
set -eu
token_file=$1
name=${2:-freehold-runner-podman}
[ -s "$token_file" ] || { echo "Token-Datei $token_file fehlt" >&2; exit 1; }
if [ -s /var/lib/forgejo-runner/.runner ]; then
	echo "schon registriert (/var/lib/forgejo-runner/.runner)"; exit 0
fi
cd /var/lib/forgejo-runner
runuser -u runner -- /usr/local/bin/forgejo-runner register --no-interactive \
	--config /etc/forgejo-runner/config.yaml \
	--instance https://code.bashclub.org \
	--token "$(cat "$token_file")" \
	--name "$name" \
	--labels podman:host,kvm:host
chmod 0600 /var/lib/forgejo-runner/.runner
rm -f "$token_file"
systemctl enable --now forgejo-runner.service
