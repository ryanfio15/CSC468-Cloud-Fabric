#!/bin/bash
# Adapted from CloudLab version — uses /home/ubuntu/repo and fabric runner labels

set -eo pipefail
exec > >(tee /var/log/setup.log) 2>&1

REPO_DIR="/home/ubuntu/repo"

# Validate required environment variables before doing any work
if [ -z "${API_KEY}" ]; then
    echo "ERROR: API_KEY (Anthropic API key) is not set. Aborting."
    exit 1
fi
if [ -z "${GITHUB_TOKEN}" ]; then
    echo "ERROR: GITHUB_TOKEN is not set. Aborting."
    exit 1
fi

# Wait for Docker daemon to be fully ready
echo "Waiting for Docker to be ready..."
until sudo docker info >/dev/null 2>&1; do
    sleep 3
done

# FABRIC nodes use 'ubuntu' as the default user
RUNNER_USER="ubuntu"
RUNNER_HOME="/home/ubuntu"
echo "Running as: ${RUNNER_USER}"

# Generate random Postgres credentials for this launch
POSTGRES_USER="user_$(openssl rand -hex 4)"
POSTGRES_PASSWORD="$(openssl rand -hex 16)"
POSTGRES_DB="db_$(openssl rand -hex 4)"
SECRET_KEY="$(openssl rand -hex 32)"

# Write .env file for docker-compose
cat > "${REPO_DIR}/.env" <<EOF
POSTGRES_USER=${POSTGRES_USER}
POSTGRES_PASSWORD=${POSTGRES_PASSWORD}
POSTGRES_DB=${POSTGRES_DB}
DATABASE_URL=postgresql://${POSTGRES_USER}:${POSTGRES_PASSWORD}@db:5432/${POSTGRES_DB}
ANTHROPIC_API_KEY=${API_KEY}
GITHUB_TOKEN=${GITHUB_TOKEN}
SECRET_KEY=${SECRET_KEY}
EOF

echo ".env written."

# Clone app source and build images locally (avoids needing pre-published GHCR images)
APP_SRC="${REPO_DIR}/app"
echo "Cloning app source..."
git clone "https://${GITHUB_TOKEN}@github.com/ryanfio15/ai-code-review-system.git" "${APP_SRC}"

echo "Building images..."
sudo docker build --network=host -t ghcr.io/ryanfio15/ai-code-review-system-backend:latest "${APP_SRC}/backend"
sudo docker build --network=host -t ghcr.io/ryanfio15/ai-code-review-system-frontend:latest "${APP_SRC}/frontend"

# Bring up all containers
cd "${REPO_DIR}"
sudo docker-compose up -d

echo "All containers are up."

# ── GitHub Actions self-hosted runner setup ──────────────────────────────────

RUNNER_DIR="/opt/actions-runner"
REPO="ryanfio15/ai-code-review-system"

sudo ip6tables -t mangle -A POSTROUTING -p tcp --tcp-flags SYN,RST SYN -j TCPMSS --set-mss 1200

# Remove stale runners registered with GitHub from previous experiments
echo "Removing stale runners from GitHub..."
RUNNER_IDS=$(curl -s \
  -H "Authorization: Bearer ${GITHUB_TOKEN}" \
  -H "Accept: application/vnd.github+json" \
  "https://api.github.com/repos/${REPO}/actions/runners" \
  | python3 -c "import sys,json; [print(r['id']) for r in json.load(sys.stdin).get('runners',[])]")

for ID in $RUNNER_IDS; do
    curl -s -X DELETE \
      -H "Authorization: Bearer ${GITHUB_TOKEN}" \
      -H "Accept: application/vnd.github+json" \
      "https://api.github.com/repos/${REPO}/actions/runners/${ID}"
    echo "Removed stale runner ID: ${ID}"
done

# Download and install the runner agent
mkdir -p "${RUNNER_DIR}"
chown "${RUNNER_USER}" "${RUNNER_DIR}"
cd "${RUNNER_DIR}"

RUNNER_VERSION="2.323.0"
curl -sL "https://github.com/actions/runner/releases/download/v${RUNNER_VERSION}/actions-runner-linux-x64-${RUNNER_VERSION}.tar.gz" \
    | tar xz

chown -R "${RUNNER_USER}" "${RUNNER_DIR}"

# Get a fresh registration token — fetched here (immediately before use) so it doesn't expire during docker build
REG_TOKEN=$(curl -s -X POST \
  -H "Authorization: Bearer ${GITHUB_TOKEN}" \
  -H "Accept: application/vnd.github+json" \
  "https://api.github.com/repos/${REPO}/actions/runners/registration-token" \
  | python3 -c "import sys,json; print(json.load(sys.stdin)['token'])")

if [ -z "${REG_TOKEN}" ]; then
  echo "ERROR: Failed to obtain runner registration token. Check GITHUB_TOKEN permissions."
  exit 1
fi

# Configure and register the runner
sudo -u "${RUNNER_USER}" ./config.sh \
  --url "https://github.com/${REPO}" \
  --token "${REG_TOKEN}" \
  --name "fabric-node" \
  --labels "fabric" \
  --unattended \
  --replace < /dev/null

# Wait for the full stack (proxy → frontend → backend) to be healthy before
# starting the runner, so a deploy job triggered immediately on connect
# doesn't race with startup.
echo "Waiting for containers to be healthy..."
timeout 180 bash -c '
  until curl -sf http://localhost/health > /dev/null 2>&1; do
    sleep 5
  done
'
echo "Containers ready."

# Start the runner as a background service
sudo -u "${RUNNER_USER}" nohup ./run.sh &>/var/log/actions-runner.log &

echo "GitHub Actions runner registered and started as ${RUNNER_USER}."
