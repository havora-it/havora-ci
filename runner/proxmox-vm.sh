#!/bin/sh
# Legt die Runner-VM auf pvebuild an (als root auf dem Proxmox-Host) und
# richtet sie mit setup.sh ein. Läuft nur, wenn es die VMID noch nicht gibt.
#   sh proxmox-vm.sh
# Umgebung (Standardwerte für pvebuild):
#   VMID=9401 NAME=freehold-runner-podman IP=10.91.0.41 BRIDGE=vmbr1
#   CORES=4 MEMORY=8192 DISK=40G STORAGE=local-lvm
#   IMAGE=/var/lib/vz/images/cloud/debian-13-generic-amd64.qcow2
set -eu
VMID=${VMID:-9401}
NAME=${NAME:-freehold-runner-podman}
IP=${IP:-10.91.0.41}
GW=${GW:-10.91.0.1}
BRIDGE=${BRIDGE:-vmbr1}
CORES=${CORES:-4}
MEMORY=${MEMORY:-8192}
DISK=${DISK:-40G}
STORAGE=${STORAGE:-local-lvm}
IMAGE=${IMAGE:-/var/lib/vz/images/cloud/debian-13-generic-amd64.qcow2}
SSHKEY=${SSHKEY:-/root/.ssh/id_ed25519.pub}
here=$(cd "$(dirname "$0")" && pwd)

if qm status "$VMID" >/dev/null 2>&1; then
	echo "VM $VMID gibt es schon, nur Einrichtung"
else
	# cpu host: verschachtelte KVM für das Label kvm (kvm_amd/kvm_intel nested=1)
	qm create "$VMID" --name "$NAME" --cores "$CORES" --cpu host --memory "$MEMORY" \
		--net0 "virtio,bridge=$BRIDGE" --scsihw virtio-scsi-single \
		--serial0 socket --vga serial0 --agent 0 --onboot 1 \
		--description "Forgejo-Runner der Org freehold-office (Labels podman, kvm). Quelle: freehold-ci/runner"
	qm set "$VMID" --scsi0 "$STORAGE:0,import-from=$IMAGE,discard=on" >/dev/null
	qm resize "$VMID" scsi0 "$DISK"
	qm set "$VMID" --ide2 "$STORAGE:cloudinit" --boot order=scsi0 \
		--ciuser root --sshkeys "$SSHKEY" --nameserver 9.9.9.9 \
		--ipconfig0 "ip=$IP/24,gw=$GW" >/dev/null
	qm start "$VMID"
fi
ssh_vm() { ssh -o BatchMode=yes -o StrictHostKeyChecking=accept-new -o ConnectTimeout=5 "root@$IP" "$@"; }
i=0
until ssh_vm true 2>/dev/null; do
	i=$((i + 1)); [ "$i" -lt 60 ] || { echo "VM nicht per SSH erreichbar" >&2; exit 1; }
	sleep 5
done
ssh_vm 'cloud-init status --wait >/dev/null 2>&1 || true; mkdir -p /root/runner'
tar -C "$here" -cf - setup.sh register.sh files | ssh_vm 'tar -C /root/runner -xf -'
ssh_vm 'sh /root/runner/setup.sh'
