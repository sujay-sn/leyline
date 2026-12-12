#!/usr/bin/env bash
# One-time setup for the Leyline n8n VM (Debian 12 on a Google Cloud e2-micro).
#
#   sudo bash bootstrap.sh
#
# Safe to run again: every step checks whether it's already done. It:
#   - adds a 2 GB swap file and keeps swapping to a minimum (vm.swappiness=10),
#   - installs Docker Engine and the Compose plugin from Docker's Debian repository,
#   - caps Docker's log files and turns on unattended security upgrades,
#   - clones the repo to /opt/leyline/repo and makes /opt/leyline/env (mode 700)
#     with blank env files to fill in (mode 600).
# It opens no ports and starts nothing: meta-n8n/vm/README.md has the next steps.

set -euo pipefail

REPO_URL="https://github.com/sujay-sn/leyline.git"
ROOT="/opt/leyline"
SWAP_FILE="/swapfile"

if [[ ${EUID} -ne 0 ]]; then
  echo "Run as root: sudo bash $0" >&2
  exit 1
fi

say() { printf '\n==> %s\n' "$*"; }

say "Swap"
if ! swapon --show=NAME --noheadings | grep -qx "${SWAP_FILE}"; then
  if [[ ! -f ${SWAP_FILE} ]]; then
    fallocate -l 2G "${SWAP_FILE}"
    chmod 600 "${SWAP_FILE}"
    mkswap "${SWAP_FILE}"
  fi
  swapon "${SWAP_FILE}"
fi
grep -q "^${SWAP_FILE} " /etc/fstab || echo "${SWAP_FILE} none swap sw 0 0" >>/etc/fstab
echo "vm.swappiness=10" >/etc/sysctl.d/99-leyline.conf
sysctl -q --system

say "Packages"
export DEBIAN_FRONTEND=noninteractive
apt-get update -q
apt-get install -y -q ca-certificates curl git unattended-upgrades

say "Unattended security upgrades"
cat >/etc/apt/apt.conf.d/20auto-upgrades <<'EOF'
APT::Periodic::Update-Package-Lists "1";
APT::Periodic::Unattended-Upgrade "1";
EOF

say "Docker Engine and the Compose plugin"
if ! command -v docker >/dev/null 2>&1; then
  install -m 0755 -d /etc/apt/keyrings
  curl -fsSL https://download.docker.com/linux/debian/gpg -o /etc/apt/keyrings/docker.asc
  chmod a+r /etc/apt/keyrings/docker.asc
  codename="$(. /etc/os-release && echo "${VERSION_CODENAME}")"
  echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/debian ${codename} stable" \
    >/etc/apt/sources.list.d/docker.list
  apt-get update -q
  apt-get install -y -q docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
fi
# Small log files: the disk is 30 GB and nothing reads old logs.
if [[ ! -f /etc/docker/daemon.json ]]; then
  cat >/etc/docker/daemon.json <<'EOF'
{
  "log-driver": "json-file",
  "log-opts": { "max-size": "10m", "max-file": "3" }
}
EOF
  systemctl restart docker
fi
systemctl enable --now docker

say "Repo and env files"
install -d -m 755 "${ROOT}"
if [[ ! -d ${ROOT}/repo/.git ]]; then
  git clone "${REPO_URL}" "${ROOT}/repo"
fi
install -d -m 700 "${ROOT}/env"
for name in n8n tunnel; do
  target="${ROOT}/env/${name}.env"
  if [[ ! -f ${target} ]]; then
    install -m 600 "${ROOT}/repo/meta-n8n/vm/${name}.env.example" "${target}"
  fi
done

# Flush everything to disk, so a hard reset of the VM right after this can't leave
# a half-written clone or empty env files behind.
sync

say "Done"
free -m
docker compose version
echo
echo "Next: fill in ${ROOT}/env/n8n.env and ${ROOT}/env/tunnel.env, then follow meta-n8n/vm/README.md."
