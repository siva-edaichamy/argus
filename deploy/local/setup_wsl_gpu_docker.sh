#!/usr/bin/env bash
# One-time setup, run by a human inside WSL Ubuntu (it needs sudo):
#   wsl -d Ubuntu -- bash /mnt/c/Users/sivae/OneDrive/Documents/GitHub/terriwatch/deploy/local/setup_wsl_gpu_docker.sh
# Installs Docker Engine and the NVIDIA Container Toolkit so Triton can use this machine's GPU.
# Stand-in for the lab A100 until that host is assigned. Separate from Rancher Desktop's engine.
set -euo pipefail

sudo apt-get update
sudo apt-get install -y docker.io curl gpg

KEYRING=/usr/share/keyrings/nvidia-container-toolkit-keyring.gpg
curl -fsSL https://nvidia.github.io/libnvidia-container/gpgkey | sudo gpg --dearmor --yes -o "$KEYRING"
curl -fsSL https://nvidia.github.io/libnvidia-container/stable/deb/nvidia-container-toolkit.list \
  | sed "s#deb https://#deb [signed-by=$KEYRING] https://#g" \
  | sudo tee /etc/apt/sources.list.d/nvidia-container-toolkit.list >/dev/null
sudo apt-get update
sudo apt-get install -y nvidia-container-toolkit
sudo nvidia-ctk runtime configure --runtime=docker
sudo usermod -aG docker "$USER"

if [ "$(ps -p 1 -o comm=)" = "systemd" ]; then
  sudo systemctl enable --now docker
  sudo systemctl restart docker
else
  sudo service docker restart
fi

# The toolkit injects nvidia-smi into the container; this proves the GPU passes through.
sudo docker run --rm --gpus all ubuntu:24.04 nvidia-smi
echo "OK. Open a new WSL shell so the docker group applies."
