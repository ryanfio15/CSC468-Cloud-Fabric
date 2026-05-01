#!/bin/bash
# Adapted from CloudLab version — paths updated for FABRIC (/home/ubuntu/repo)

set -eox pipefail

REPO_DIR="/home/ubuntu/repo"

sudo apt-get update
sudo apt-get install -y apt-transport-https ca-certificates curl gnupg-agent \
    software-properties-common tmux sudo apt gnupg2 pass

curl -fsSL https://download.docker.com/linux/ubuntu/gpg \
    | sudo gpg --dearmor -o /usr/share/keyrings/docker-archive-keyring.gpg

echo \
  "deb [arch=$(dpkg --print-architecture) signed-by=/usr/share/keyrings/docker-archive-keyring.gpg] \
  https://download.docker.com/linux/ubuntu $(lsb_release -cs) stable" \
  | sudo tee /etc/apt/sources.list.d/docker.list > /dev/null

sudo apt-get update
sudo apt-get install -y docker-ce docker-ce-cli containerd.io httping jq

curl -L https://github.com/docker/compose/releases/download/v2.32.4/docker-compose-linux-x86_64 \
    -o /usr/local/bin/docker-compose
chmod +x /usr/local/bin/docker-compose

# Add all bash users to the docker group
while IFS= read -r line; do
    echo "$line"
    sudo usermod -aG docker "$line"
    sudo usermod -s /bin/bash "$line"
done < <(cat /etc/passwd | grep bash | cut -d':' -f1)

# Apply Docker daemon config (uses default data-root on FABRIC)
sudo cp "${REPO_DIR}/docker_config/daemon.json" /etc/docker/daemon.json
sudo systemctl daemon-reload
sudo systemctl restart docker || { echo "ERROR: Docker daemon restart failed"; exit 1; }

# Apply containerd config
sudo mv /etc/containerd/config.toml /etc/containerd/config.toml.backup 2>/dev/null || true
sudo cp "${REPO_DIR}/containerd/config.toml" /etc/containerd/config.toml
sudo systemctl restart containerd || { echo "ERROR: containerd restart failed"; exit 1; }

# Verify Docker and docker-compose are functional
if ! sudo docker info &>/dev/null; then
    echo "ERROR: Docker daemon is not responding after install"
    exit 1
fi
if ! docker-compose --version &>/dev/null; then
    echo "ERROR: docker-compose is not functional after install"
    exit 1
fi
echo "Docker installation verified successfully."
