#!/usr/bin/env bash
# One-time setup of the OCI Always Free VM (Ubuntu 24.04, Ampere A1 / arm64).
# Run as the default "ubuntu" user:
#   git clone https://github.com/zlhng/NPrometheus.git && cd NPrometheus
#   bash deploy/oci/setup.sh
# Then log out and back in (docker group), fill in .env, and: docker compose up -d --build
set -euo pipefail

if ! command -v docker >/dev/null; then
  curl -fsSL https://get.docker.com | sudo sh
fi
sudo usermod -aG docker "$USER"
sudo systemctl enable --now docker

# 4 GB of swap: the .NET and Python image builds peak above the VM's free memory
# on the smaller shapes.
if ! swapon --show | grep -q /swapfile; then
  sudo fallocate -l 4G /swapfile
  sudo chmod 600 /swapfile
  sudo mkswap /swapfile
  sudo swapon /swapfile
  echo '/swapfile none swap sw 0 0' | sudo tee -a /etc/fstab >/dev/null
fi

[ -f .env ] || cp .env.example .env
echo
echo "Done. Log out and back in, edit .env, then run: docker compose up -d --build"
