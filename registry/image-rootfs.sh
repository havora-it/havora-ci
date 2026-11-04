#!/bin/sh
# Image aus registry.havora-it.de mit Signaturprüfung wie in Produktion
# (policy.json: Standard reject, sigstoreSigned/matchRepository; Spiegel über
# registries.conf) ziehen und sein Dateisystem auspacken. Für CI-Runner ohne
# Container-Laufzeit: Tests starten das Programm aus dem Image dann per chroot.
#
#   image-rootfs.sh <repository:tag> <zielverzeichnis>
#     z. B. havora-proxy/caddy:2.11 /tmp/caddy-rootfs
# Umgebung:
#   HAVORA_COSIGN_PUB  öffentlicher cosign-Schlüssel (Pflicht)
#   HAVORA_MIRRORS     Spiegel (Test-Registry, selbst signiert), z. B.
#                      "192.168.200.20"; leer: registry.havora-it.de direkt
# Braucht nur skopeo und tar, keine Rechte über root im Job hinaus.
set -eu
ref=$1
out=$2
: "${HAVORA_COSIGN_PUB:?öffentlicher cosign-Schlüssel fehlt}"
[ -s "$HAVORA_COSIGN_PUB" ] || { echo "Schlüssel $HAVORA_COSIGN_PUB fehlt" >&2; exit 1; }
work=$(mktemp -d)
trap 'rm -rf "${work:?}"' EXIT
mkdir -p "$work/registries.d"
cat >"$work/policy.json" <<J
{
  "default": [{"type": "reject"}],
  "transports": {
    "docker": {
      "registry.havora-it.de": [{
        "type": "sigstoreSigned",
        "keyPath": "$(realpath "$HAVORA_COSIGN_PUB")",
        "signedIdentity": {"type": "matchRepository"}
      }]
    },
    "oci": {"": [{"type": "insecureAcceptAnything"}]}
  }
}
J
{
	echo "docker:"
	for r in registry.havora-it.de ${HAVORA_MIRRORS:-}; do
		printf '  %s:\n    use-sigstore-attachments: true\n' "$r"
	done
} >"$work/registries.d/havora.yaml"
{
	echo 'unqualified-search-registries = []'
	if [ -n "${HAVORA_MIRRORS:-}" ]; then
		echo '[[registry]]'
		echo 'location = "registry.havora-it.de"'
		for m in $HAVORA_MIRRORS; do
			printf '[[registry.mirror]]\nlocation = "%s"\ninsecure = true\n' "$m"
		done
	fi
} >"$work/registries.conf"
skopeo --registries-conf "$work/registries.conf" --policy "$work/policy.json" \
	--registries.d "$work/registries.d" copy -q --remove-signatures --override-os linux --override-arch "${HAVORA_ARCH:-amd64}" \
	"docker://registry.havora-it.de/$ref" "oci:$work/oci:img"
echo "Signatur geprüft: registry.havora-it.de/$ref${HAVORA_MIRRORS:+ (Spiegel $HAVORA_MIRRORS)}"
# Schichten der Reihe nach auspacken (Whiteouts .wh.* löschen)
mkdir -p "$out"
index=$work/oci/index.json
manifest=$work/oci/blobs/$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["manifests"][0]["digest"].replace(":", "/"))' "$index")
for layer in $(python3 -c 'import json,sys; [print(l["digest"].replace(":", "/")) for l in json.load(open(sys.argv[1]))["layers"]]' "$manifest"); do
	tar -xf "$work/oci/blobs/$layer" -C "$out" --no-same-owner --exclude='.wh.*' --exclude='*/.wh.*'
	tar -tf "$work/oci/blobs/$layer" | while IFS= read -r p; do
		case ${p##*/} in
		.wh..wh..opq) ;;
		.wh.*) d=${p%/*}; [ "$d" = "$p" ] && d=.; rm -rf "${out:?}/$d/${p##*/.wh.}" ;;
		esac
	done
done
# Umgebung des Images (Env aus der Image-Konfiguration), je Zeile KEY=VALUE
config=$work/oci/blobs/$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["config"]["digest"].replace(":", "/"))' "$manifest")
python3 -c 'import json,sys; [print(e) for e in json.load(open(sys.argv[1])).get("config", {}).get("Env") or []]' "$config" >"$out/.havora-image-env"
echo "ausgepackt nach $out"
