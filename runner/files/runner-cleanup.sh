#!/bin/sh
# Aufräumen zwischen Jobs (Timer, als Nutzer runner): alte Container,
# Images, Volumes und Job-Verzeichnisse. Jüngeres bleibt als Cache bzw.
# gehört zu einem laufenden Job (Job-Timeout 3 h).
set -u
# Container, die älter als 6 h sind, beenden und löschen
podman ps -a --format '{{.ID}} {{.CreatedAt}}' | while read -r id created _; do
	t=$(date -d "$created" +%s 2>/dev/null) || continue
	if [ $(( $(date +%s) - t )) -gt 21600 ]; then
		podman rm -f -t 5 "$id" >/dev/null && echo "Container $id gelöscht"
	fi
done
podman pod prune -f >/dev/null
podman system prune --all --volumes --force --filter until=48h
podman volume prune --force >/dev/null
# Arbeitsverzeichnisse abgebrochener Jobs
find /var/lib/forgejo-runner/work -mindepth 1 -maxdepth 1 -mmin +1440 -exec rm -rf {} +
find /tmp /var/tmp -mindepth 1 -maxdepth 1 -user runner -mmin +1440 -exec rm -rf {} + 2>/dev/null
exit 0
