# CSC468-Cloud-Fabric

Automated deployment infrastructure for the **AI Code Review System** onto the [FABRIC](https://fabric-testbed.net/) research testbed. This repository contains orchestration scripts, Docker Compose configuration, and setup automation to provision a cloud VM, install Docker, build and launch the application stack, and register a self-hosted GitHub Actions runner — all from a single command.

---

## Table of Contents

- [Overview](#overview)
- [Architecture](#architecture)
- [Components](#components)
  - [Docker Services](#docker-services)
  - [Nginx Reverse Proxy](#nginx-reverse-proxy)
  - [GitHub Actions Runner](#github-actions-runner)
  - [FABRIC Orchestration Scripts](#fabric-orchestration-scripts)
- [Security](#security)
  - [Network Isolation](#network-isolation)
  - [Container Hardening](#container-hardening)
  - [Secrets and Credential Management](#secrets-and-credential-management)
  - [FABRIC Token Lifecycle](#fabric-token-lifecycle)
  - [Docker Supply Chain Security](#docker-supply-chain-security)
  - [GitHub Actions Runner Security](#github-actions-runner-security)
  - [SSH Access Model](#ssh-access-model)
  - [Nginx Security Configuration](#nginx-security-configuration)
  - [Audit Logging](#audit-logging)
  - [Windows-Specific Security Workarounds](#windows-specific-security-workarounds)
- [Prerequisites](#prerequisites)
- [Configuration](#configuration)
- [Deployment](#deployment)
  - [1. Provision and Deploy](#1-provision-and-deploy)
  - [2. Access the Application](#2-access-the-application)
  - [3. Check Status](#3-check-status)
  - [4. Teardown](#4-teardown)
- [Environment Variables](#environment-variables)
- [Networking](#networking)
- [Logging](#logging)
- [Project Structure](#project-structure)

---

## Overview

This project automates the full lifecycle of deploying a multi-container AI Code Review application onto FABRIC cloud infrastructure. It handles:

- **Infrastructure provisioning** — creates a FABRIC slice with a Ubuntu 22 VM at a specified site (e.g., TACC, STAR, WASH, SALT)
- **Runtime installation** — installs Docker CE and Docker Compose on the provisioned node via a GPG-verified repository
- **Application deployment** — clones and builds the application from source, then starts all containers
- **CI/CD integration** — registers a self-hosted GitHub Actions runner with a `fabric` label on the remote node
- **Connectivity** — provides SSH tunneling utilities for secure local access

The full provisioning workflow — from nothing to a live application accessible at `http://localhost:8080` — takes approximately 5–10 minutes.

---

## Architecture

```
Local Machine (Windows/WSL)
│
│  python fabric/fabric_deploy.py
│    ├─ Load credentials (fabric_rc, tokens.json)
│    ├─ Refresh FABRIC API token if expiring within 30 min
│    ├─ Provision Ubuntu 22 slice at FABRIC site
│    ├─ Wait for SSH via bastion jump-host
│    ├─ SCP repo files to /home/ubuntu/repo/
│    ├─ Run install_docker.sh (GPG-verified Docker CE)
│    └─ Run setup.sh (generates secrets, builds images, starts stack)
│
▼
FABRIC Testbed API (orchestrator.fabric-testbed.net — HTTPS)
│
│  Provisions slice: 2 cores, 8 GB RAM, 50 GB disk, FABnetv4
│
▼
FABRIC Slice Node (Ubuntu 22)
│
│  FABnetv4 (internet access for package/image pulls)
│
├─── Docker Network: app-net (bridge)
│    ├── [nginx:alpine]     port 80 → exposed to host
│    │   read-only rootfs, tmpfs scratch, cap_drop ALL, NET_BIND_SERVICE
│    ├── [frontend:80]      React/static UI
│    └── [backend:8000]     REST API (FastAPI/Flask)
│
├─── Docker Network: db-net (internal: true — no external routing)
│    ├── [backend:8000]     bridges both networks
│    └── [postgres:5432]    data persisted in pgdata volume
│                           cap_drop ALL, non-root user (70:70)
│
└─── GitHub Actions Runner  /opt/actions-runner (nohup background)
     Fresh token fetched, stale registrations cleared on every deploy

Local Access (encrypted via SSH port-forward):
  localhost:8080  ──SSH tunnel──▶  FABRIC Node:80  ──▶  nginx
```

### Request Routing

All external traffic enters through Nginx on port 80. Nginx routes based on path prefix — API paths go to the backend; everything else goes to the frontend:

```
HTTP Request
     │
     ▼
 nginx:80
     │
     ├─ /auth, /repositories, /github, /commits,
     │  /review-commit, /reviews, /health
     │         └──────────▶  backend:8000
     │
     └─ / (all other paths)
               └──────────▶  frontend:80
```

---

## Components

### Docker Services

The application is defined in `docker-compose.yml` and consists of four services across two isolated networks.

#### Database (`db`)

| Property | Value |
|---|---|
| Image | `postgres:16-alpine` |
| Internal Port | `5432` (never mapped to host) |
| Network | `db-net` (isolated — `internal: true`) |
| User | `70:70` (non-root) |
| Volume | `pgdata:/var/lib/postgresql/data` |
| Health Check | `pg_isready -U postgres` every 5 s, 5 retries |
| Capabilities | `cap_drop: ALL` |
| CPU / Memory | Max 1.0 CPU / 512 MB RAM |

PostgreSQL 16 serves as the application database. It runs on a dedicated internal network with no external routing. Database credentials are randomly generated at setup time using `openssl rand` and injected via `.env` — no default credentials are ever used.

#### Backend (`backend`)

| Property | Value |
|---|---|
| Image | `ghcr.io/ryanfio15/ai-code-review-system-backend:latest` |
| Internal Port | `8000` |
| Networks | `db-net`, `app-net` |
| Depends On | `db` (condition: healthy) |
| Capabilities | `cap_drop: ALL` |
| Security Options | `no-new-privileges: true` |
| CPU / Memory | Max 1.0 CPU / 512 MB RAM |

The backend REST API handles authentication, repository management, commit listing, and AI-powered code review via the Anthropic Claude API. It is the only service connected to both Docker networks, acting as the single bridge between the isolated database network and the application network. It does not start until the database passes its health check.

#### Frontend (`frontend`)

| Property | Value |
|---|---|
| Image | `ghcr.io/ryanfio15/ai-code-review-system-frontend:latest` |
| Internal Port | `80` |
| Network | `app-net` |
| Depends On | `backend` (condition: healthy) |
| Capabilities | `cap_drop: ALL` |
| Security Options | `no-new-privileges: true` |
| CPU / Memory | Max 0.5 CPU / 256 MB RAM |

The frontend serves the React web UI. The browser communicates with the backend exclusively through Nginx — there are no direct container-to-container calls from the browser side.

#### Reverse Proxy (`proxy`)

| Property | Value |
|---|---|
| Image | `nginx:alpine` |
| Exposed Port | `80` (host → container) |
| User | `101:101` (non-root nginx user) |
| Network | `app-net` |
| Config | `./nginx/nginx.conf` (read-only bind mount `:ro`) |
| Root Filesystem | Read-only (`read_only: true`) |
| Scratch Volumes | `tmpfs` at `/var/cache/nginx`, `/var/run`, `/var/log/nginx`, `/tmp` |
| Capabilities | `cap_drop: ALL` + `cap_add: NET_BIND_SERVICE` |
| Security Options | `no-new-privileges: true` |
| Depends On | `frontend` (condition: healthy), `backend` (condition: healthy) |

Nginx is the sole ingress point. Its container filesystem is entirely read-only; writable scratch space is provided by ephemeral `tmpfs` mounts so nothing is persisted to disk. The only capability granted is `NET_BIND_SERVICE` — the minimum required to bind port 80.

---

### Nginx Reverse Proxy

Configuration: `nginx/nginx.conf`

```nginx
events {}

http {
    server {
        listen 80;
        server_name _;

        proxy_read_timeout    60s;
        proxy_connect_timeout  5s;
        proxy_send_timeout    60s;

        location ~ ^/(auth|repositories|github|commits|review-commit|reviews|health) {
            proxy_pass http://backend:8000;
            proxy_set_header Host              $host;
            proxy_set_header X-Real-IP         $remote_addr;
            proxy_set_header X-Forwarded-For   $proxy_add_x_forwarded_for;
        }

        location / {
            proxy_pass http://frontend:80;
            proxy_set_header Host              $host;
            proxy_set_header X-Real-IP         $remote_addr;
            proxy_set_header X-Forwarded-For   $proxy_add_x_forwarded_for;
        }

        error_page 502 503 504 @gateway_error;
        location @gateway_error {
            default_type application/json;
            return 502 '{"error":"upstream service unavailable"}';
        }
    }
}
```

The proxy preserves the original `Host` header and forwards the real client IP via `X-Real-IP` and `X-Forwarded-For`. Gateway errors return structured JSON instead of Nginx's default HTML error pages. Timeouts are explicitly bounded to prevent connection exhaustion from slow or hung upstreams.

---

### GitHub Actions Runner

During `setup.sh`, a self-hosted GitHub Actions runner is installed and registered on the FABRIC node. This runner executes CI/CD workflows from the `ryanfio15/ai-code-review-system` repository.

| Property | Value |
|---|---|
| Version | `v2.323.0` |
| Install Path | `/opt/actions-runner` |
| Runner Name | `fabric-node` |
| Runner Labels | `fabric` |
| Process | Background (`nohup`) |
| Log | `/var/log/actions-runner.log` |

Any GitHub Actions workflow step tagged with `runs-on: [self-hosted, fabric]` is dispatched to this node. See [GitHub Actions Runner Security](#github-actions-runner-security) for the security model.

---

### FABRIC Orchestration Scripts

All scripts live in the `fabric/` directory and require a Python virtual environment with `fabrictestbed-extensions>=1.6.0`.

#### `fabric/fabric_deploy.py` — Provision and Deploy

The main entry point. Performs the full deployment workflow:

1. Loads FABRIC credentials from `fabric_config/fabric_rc` and `fabric_config/tokens.json`
2. Refreshes the FABRIC API token if it is within 30 minutes of expiry
3. Creates a new FABRIC slice with a single Ubuntu 22 node at the specified site
4. Allocates: 2 CPU cores, 8 GB RAM, 50 GB disk, FABnetv4 interface
5. Waits for SSH to become available via the bastion jump-host
6. Uploads this repository's configuration files to `/home/ubuntu/repo/`
7. Runs `install_docker.sh` to install Docker CE and Docker Compose
8. Runs `setup.sh` with the GitHub and Anthropic API tokens injected via `-E` sudo flag
9. Prints the SSH command, tunnel command, and application URL

```bash
python fabric/fabric_deploy.py [--site TACC] [--slice-name ai-code-review]
```

| Argument | Default | Description |
|---|---|---|
| `--site` | `TACC` | FABRIC site to provision at |
| `--slice-name` | `ai-code-review` | Name identifier for the FABRIC slice |

#### `fabric/fabric_status.py` — Check Slice Status

Queries the current state of a running FABRIC slice. Displays the node state, SSH command, tunnel command, and application URL without making any changes.

```bash
python fabric/fabric_status.py
```

#### `fabric/fabric_teardown.py` — Delete Slice

Permanently deletes the specified FABRIC slice and all associated resources.

```bash
python fabric/fabric_teardown.py [--slice-name ai-code-review]
```

> **Warning:** This is irreversible. All containers, volumes, and data on the node will be destroyed.

#### `fabric/tunnel_connect.py` — Open SSH Tunnels

Opens two Windows Terminal pane tabs: one for an interactive SSH shell and one for the port-forwarding tunnel combined with log tailing. Patches `ssh_config` with absolute Windows-compatible key paths before connecting.

```bash
python fabric/tunnel_connect.py
```

#### `fabric/refresh_token.py` — Refresh API Token

Validates the FABRIC API token expiry and refreshes it if needed. Called automatically by `fabric_deploy.py` but can also be run standalone.

```bash
python fabric/refresh_token.py
```

---

## Security

Security is applied in layers across the orchestration pipeline, container runtime, and networking stack. This section documents each layer in detail.

### Network Isolation

Docker networks enforce strict service-to-service communication boundaries:

| Network | Driver | `internal` | Services | Purpose |
|---|---|---|---|---|
| `db-net` | bridge | **Yes** | `db`, `backend` | Isolates database from all external traffic |
| `app-net` | bridge | No | `backend`, `frontend`, `proxy` | Application traffic; proxy is the only host-exposed service |

`db-net` is flagged `internal: true`, which instructs Docker to create no default gateway for that network. Containers on `db-net` cannot initiate outbound connections to the internet or host — they can only communicate with other containers explicitly joined to that network. PostgreSQL port `5432` is never mapped to the host.

The backend is the only service on both networks. It acts as a controlled bridge: it can query the database on `db-net` and be reached by Nginx on `app-net`, but the database is unreachable from Nginx or the frontend entirely.

```
Internet ─▶ [proxy:80] ─▶ app-net ─▶ [backend:8000] ─▶ db-net ─▶ [db:5432]
                                   ─▶ [frontend:80]

db-net has NO default gateway — zero outbound internet access
```

### Container Hardening

Every container is hardened using Linux security primitives available through the Docker Compose `security_opt` and capability directives.

#### Capability Dropping

All containers drop every Linux capability and add back only what is strictly required:

```yaml
# All services
cap_drop:
  - ALL

# proxy only — required to bind port 80 (< 1024)
cap_add:
  - NET_BIND_SERVICE
```

Dropped capabilities include (among others): `CAP_SYS_ADMIN`, `CAP_NET_ADMIN`, `CAP_NET_RAW`, `CAP_SYS_PTRACE`, `CAP_SETUID`, `CAP_SETGID`, `CAP_CHOWN`, `CAP_DAC_OVERRIDE`. This limits what a compromised container process can do on the host kernel.

#### Privilege Escalation Prevention

All services set `no-new-privileges: true`:

```yaml
security_opt:
  - no-new-privileges:true
```

This prevents any process inside the container from gaining additional privileges via `setuid`/`setgid` executables or file capabilities, even if the container image contains such binaries.

#### Non-Root Users

Services run as non-root users matching the official image expectations:

| Service | User | UID:GID |
|---|---|---|
| `db` | postgres | `70:70` |
| `proxy` | nginx | `101:101` |
| `backend` | application user | varies by image |
| `frontend` | application user | varies by image |

#### Read-Only Root Filesystem (Nginx)

The Nginx container runs with a fully read-only root filesystem:

```yaml
read_only: true
volumes:
  - ./nginx/nginx.conf:/etc/nginx/nginx.conf:ro   # config — read-only bind mount
  - type: tmpfs
    target: /var/cache/nginx   # proxy cache scratch space
  - type: tmpfs
    target: /var/run           # PID file
  - type: tmpfs
    target: /var/log/nginx     # access/error logs
  - type: tmpfs
    target: /tmp               # temp files
```

Writable directories are backed by ephemeral `tmpfs` mounts (in-memory only, lost on container restart). This means even if an attacker exploits Nginx, they cannot persist files to the container's filesystem.

#### Resource Limits

CPU and memory limits prevent a single service from monopolizing the node or causing an OOM cascade:

| Service | CPU Limit | Memory Limit | CPU Reserved | Memory Reserved |
|---|---|---|---|---|
| `db` | 1.0 | 512 MB | 0.25 | 256 MB |
| `backend` | 1.0 | 512 MB | 0.25 | 256 MB |
| `frontend` | 0.5 | 256 MB | 0.1 | 128 MB |
| `proxy` | 0.5 | 128 MB | 0.1 | 64 MB |

#### Health Checks and Dependency Ordering

All services define health probes and use `condition: service_healthy` in `depends_on`. This guarantees containers only start when their dependencies are genuinely ready — not just running — preventing connection errors at startup.

| Service | Check Command | Interval | Retries | Start Period |
|---|---|---|---|---|
| `db` | `pg_isready -U postgres` | 5 s | 5 | — |
| `backend` | `curl -sf http://localhost:8000/health` | 10 s | 10 | 20 s |
| `frontend` | `wget -qO- http://localhost:80` | 5 s | 5 | 10 s |
| `proxy` | depends_on backend + frontend healthy | — | — | — |

---

### Secrets and Credential Management

#### Per-Deployment Random Credential Generation

`setup.sh` generates all secrets fresh on every deployment using `openssl rand`. No default or reused credentials exist:

```bash
POSTGRES_USER="user_$(openssl rand -hex 4)"     # e.g., user_a1b2c3d4
POSTGRES_PASSWORD="$(openssl rand -hex 16)"     # 32-character hex string
POSTGRES_DB="db_$(openssl rand -hex 4)"         # e.g., db_e5f6g7h8
SECRET_KEY="$(openssl rand -hex 32)"            # 64-character hex string (session signing)
```

These values are written to `/home/ubuntu/repo/.env`, which is owned by root and not readable by the `ubuntu` system user. Containers consume them via `env_file` in `docker-compose.yml`.

#### Git-Ignored Credential Files

The `.gitignore` explicitly excludes all sensitive files:

```
fabric/fabric_config/
.env
venv/
*.pyc
```

Private SSH keys, FABRIC tokens, and API keys are never committed to version control.

#### Credential Path Handling

`fabric_deploy.py` converts all `fabric_config/` relative paths to absolute paths before invoking the FABRIC Python library. This prevents path resolution failures when the script is invoked from a different working directory.

#### API Key Injection via `sudo -E`

When `setup.sh` is executed remotely via SSH, the GitHub token and Anthropic API key are passed using `sudo -E` to preserve the calling environment:

```python
node.execute(f"sudo -E bash /home/ubuntu/repo/setup.sh", env={
    "GITHUB_TOKEN": github_token,
    "ANTHROPIC_API_KEY": anthropic_key,
})
```

The `-E` flag preserves named environment variables through the privilege boundary without embedding them in the command string.

---

### FABRIC Token Lifecycle

FABRIC API tokens expire periodically. `refresh_token.py` manages their lifecycle automatically:

1. **Load** — reads `fabric_config/tokens.json` (JSON format)
2. **Parse expiry** — extracts `expires_at` with timezone-aware UTC comparison
3. **Check buffer** — if the token expires within 30 minutes, trigger refresh
4. **Regex fallback** — if `tokens.json` is corrupted, extracts the refresh token via regex:
   ```python
   re.search(r'"refresh_token"\s*:\s*"([A-Z2-7=]+)"', raw_text)
   ```
5. **Refresh** — POST to `https://cm.fabric-testbed.net/tokens/refresh` with a 30-second timeout
6. **Save** — writes the new token to `tokens.json` in UTF-8

This is called automatically at the start of `fabric_deploy.py` so tokens never expire mid-deployment. It can also be run standalone:

```bash
python fabric/refresh_token.py
```

All FABRIC API calls use HTTPS. The credential manager endpoint (`cm.fabric-testbed.net`) is hardcoded to prevent token refresh against unintended targets.

---

### Docker Supply Chain Security

#### GPG-Verified Docker Repository

`install_docker.sh` installs Docker CE using the official repository with GPG signature verification:

```bash
curl -fsSL https://download.docker.com/linux/ubuntu/gpg \
  | sudo gpg --dearmor -o /usr/share/keyrings/docker-archive-keyring.gpg

echo "deb [arch=amd64 signed-by=/usr/share/keyrings/docker-archive-keyring.gpg] \
  https://download.docker.com/linux/ubuntu jammy stable" \
  | sudo tee /etc/apt/sources.list.d/docker.list

sudo apt-get install docker-ce docker-ce-cli containerd.io
```

Every package installed from this repository is verified against Docker's GPG key before installation. This prevents tampered packages from being silently installed even if the network is compromised.

#### Pinned Docker Compose Version

Docker Compose is downloaded at an explicit version (`v2.32.4`) rather than "latest". The version is pinned in `install_docker.sh` to ensure reproducible installations.

#### Systemd Cgroup Driver

`docker_config/daemon.json` configures Docker to use the `systemd` cgroup driver rather than the default `cgroupfs`:

```json
{
  "exec-opts": ["native.cgroupdriver=systemd"]
}
```

This aligns the Docker daemon with the host's init system for consistent resource accounting and is required for Kubernetes-compatible workload management.

---

### GitHub Actions Runner Security

#### Stale Runner Cleanup

Before registering a new runner, `setup.sh` queries the GitHub API for any existing runners named `fabric-node` and deletes them:

```bash
RUNNERS=$(curl -s -H "Authorization: Bearer ${GITHUB_TOKEN}" \
  "https://api.github.com/repos/${REPO}/actions/runners")

for ID in $(echo "$RUNNERS" | jq -r '.runners[] | select(.name=="fabric-node") | .id'); do
  curl -s -X DELETE \
    -H "Authorization: Bearer ${GITHUB_TOKEN}" \
    "https://api.github.com/repos/${REPO}/actions/runners/${ID}"
done
```

This prevents ghost registrations from accumulating across deployments and ensures workflows always target a live, healthy runner.

#### Just-in-Time Registration Token

The runner registration token (distinct from the GitHub personal access token) is fetched fresh from the API immediately before use:

```bash
REG_TOKEN=$(curl -s -X POST \
  -H "Authorization: Bearer ${GITHUB_TOKEN}" \
  "https://api.github.com/repos/${REPO}/actions/runners/registration-token" \
  | jq -r '.token')
```

Registration tokens are short-lived (approximately 1 hour). Fetching just before use minimizes the window in which a leaked token could be misused.

#### Health-Gated Runner Start

The runner background process does not start until the full application stack is confirmed healthy:

```bash
timeout 180 bash -c '
  until curl -sf http://localhost/health > /dev/null 2>&1; do
    sleep 5
  done
'
nohup /opt/actions-runner/run.sh >> /var/log/actions-runner.log 2>&1 &
```

This prevents CI workflows from running against a partially initialized deployment.

---

### SSH Access Model

#### Two-Hop Authentication

Access to the FABRIC slice node requires two sequential SSH hops, both using key-based authentication:

```
Developer Machine
  └─ SSH key auth ──▶  FABRIC Bastion (bastion.fabric-testbed.net)
                         └─ SSH key auth ──▶  FABRIC Slice Node
```

Password authentication is disabled on both hops. The `ssh_config` file defines the bastion as a `ProxyJump` so a single SSH command transits both hops transparently.

#### SSH Tunneling for Application Access

The application is accessed via an SSH port-forward tunnel rather than direct HTTP exposure:

```bash
ssh -L 8080:localhost:80 \
    -i fabric_config/slice_key \
    -F fabric_config/ssh_config \
    ubuntu@<slice-node-ip>
```

Traffic between the developer's browser and the FABRIC node is encrypted by SSH. The application itself only serves HTTP — there is no TLS termination in Nginx because the SSH tunnel provides the encryption layer.

#### Key File Handling in `tunnel_connect.py`

Before opening tunnel connections, `tunnel_connect.py` patches `ssh_config` with the absolute Windows-format paths to the key files. It uses a regex substitution that only modifies the first `IdentityFile` line (bastion key) and appends the slice key if absent:

```python
patched = re.sub(
    r"(?m)^(\s*IdentityFile[ \t]*).*$",
    lambda m: m.group(1).rstrip() + " " + bastion_key_win,
    patched,
    count=1,  # Only patch the first match (bastion key)
)
```

This prevents silent misconfiguration where SSH silently falls back to a different key.

---

### Nginx Security Configuration

#### Explicit API Path Allowlist

Rather than routing all paths to the backend, Nginx uses a regex that explicitly names permitted API route prefixes:

```nginx
location ~ ^/(auth|repositories|github|commits|review-commit|reviews|health) {
    proxy_pass http://backend:8000;
    ...
}
```

Any request path that does not match this list falls through to the frontend. This prevents accidental exposure of unintended backend routes.

#### Client IP Forwarding

```nginx
proxy_set_header X-Real-IP         $remote_addr;
proxy_set_header X-Forwarded-For   $proxy_add_x_forwarded_for;
```

The real client IP is forwarded to upstream services so the backend can implement IP-based logging, rate limiting, or allow/deny logic without seeing only Nginx's internal IP.

#### Bounded Proxy Timeouts

```nginx
proxy_read_timeout    60s;
proxy_connect_timeout  5s;
proxy_send_timeout    60s;
```

These prevent slow-loris style resource exhaustion where a client or slow upstream holds a connection open indefinitely.

#### Structured Error Responses

Backend gateway errors return JSON rather than Nginx's default HTML error page:

```nginx
error_page 502 503 504 @gateway_error;
location @gateway_error {
    default_type application/json;
    return 502 '{"error":"upstream service unavailable"}';
}
```

This avoids leaking Nginx version or internal topology information through error pages.

---

### Audit Logging

All significant operations produce audit trails:

| Log | Location | Contents |
|---|---|---|
| Setup log | `/var/log/setup.log` | Full stdout/stderr of `setup.sh` via `tee` |
| Actions runner log | `/var/log/actions-runner.log` | GitHub Actions runner stdout/stderr |
| FABRIC client log | `fabric_config/fablib.log` | FABRIC Python library at INFO level |
| Container logs | `docker logs <container>` | Per-service container stdout/stderr |

`setup.sh` uses `exec > >(tee /var/log/setup.log) 2>&1` to duplicate all output to the log file while still printing to the terminal. Both `setup.sh` and `install_docker.sh` use `set -eo pipefail` so any failed command causes an immediate exit with a non-zero status, preventing silent partial deployments.

To tail the setup log during deployment:

```bash
ssh -F fabric_config/ssh_config ubuntu@<node-ip> "tail -f /var/log/setup.log"
```

---

### Windows-Specific Security Workarounds

The `fabrictestbed` Python library uses `tempfile.NamedTemporaryFile` to write and re-open credential files by name within the same process. On Windows, files opened with `NamedTemporaryFile` are exclusively locked and cannot be re-opened by name before they are closed, causing a crash.

Both `fabric_deploy.py` and `tunnel_connect.py` patch this transparently at import time:

```python
if sys.platform == "win32":
    _OrigNTF = tempfile.NamedTemporaryFile

    class _WinSafeNTF:
        def __init__(self, *args, **kwargs):
            kwargs["delete"] = False           # disable auto-delete on open
            self._f = _OrigNTF(*args, **kwargs)

        def __enter__(self):
            return self._f.__enter__()

        def __exit__(self, *args):
            result = self._f.__exit__(*args)
            try:
                os.unlink(self._f.name)        # manual cleanup guaranteed in __exit__
            except OSError:
                pass
            return result

    tempfile.NamedTemporaryFile = _WinSafeNTF
```

The patch ensures cleanup is still guaranteed via `__exit__`, so temporary credential files are never left on disk.

---

## Prerequisites

- **Python 3.9+** with `pip`
- **FABRIC account** with a valid project and credentials
- **GitHub Personal Access Token** with `repo` and `admin:org` scopes (for runner registration and repository cloning)
- **Anthropic API Key** for Claude-powered code review
- **Windows Terminal** (for `tunnel_connect.py` multi-pane support) or any SSH client for manual tunneling

---

## Configuration

### 1. FABRIC Credentials

Place the following files in `fabric/fabric_config/`:

| File | Description |
|---|---|
| `fabric_rc` | FABRIC environment variables (hosts, project ID, key paths) |
| `tokens.json` | FABRIC API token file (obtained from the FABRIC portal) |
| `fabric_bastion_key` | SSH private key for the FABRIC bastion host |
| `fabric_bastion_key.pub` | Corresponding public key |
| `slice_key` | SSH private key for slice nodes |
| `slice_key.pub` | Corresponding public key |
| `ssh_config` | SSH client configuration for bastion jump |

> These files are listed in `.gitignore` and must never be committed to version control.

### 2. Python Environment

```bash
python -m venv venv
source venv/bin/activate          # Windows: venv\Scripts\activate
pip install -r requirements.txt
```

### 3. API Keys

The deployment script reads `GITHUB_TOKEN` and `ANTHROPIC_API_KEY` from the environment or from `fabric_rc`. Ensure these are exported before running:

```bash
export GITHUB_TOKEN=ghp_...
export ANTHROPIC_API_KEY=sk-ant-...
```

---

## Deployment

### 1. Provision and Deploy

```bash
python fabric/fabric_deploy.py --site TACC --slice-name ai-code-review
```

The script prints progress and finishes with output similar to:

```
Slice is Active.
SSH Command:    ssh -i fabric_config/slice_key -F fabric_config/ssh_config ubuntu@2001:db8::1
Tunnel Command: ssh -L 8080:localhost:80 -i fabric_config/slice_key -F fabric_config/ssh_config ubuntu@2001:db8::1
App URL:        http://localhost:8080
```

Full provisioning typically takes 5–10 minutes including Docker installation and image builds.

### 2. Access the Application

Open the SSH tunnel in a terminal:

```bash
ssh -L 8080:localhost:80 \
    -i fabric_config/slice_key \
    -F fabric_config/ssh_config \
    ubuntu@<node-ip>
```

Or use the helper script to open Windows Terminal panes automatically:

```bash
python fabric/tunnel_connect.py
```

Then open `http://localhost:8080` in your browser.

### 3. Check Status

At any time, check the slice state and retrieve connection details:

```bash
python fabric/fabric_status.py
```

### 4. Teardown

When finished, delete the FABRIC slice to release resources:

```bash
python fabric/fabric_teardown.py --slice-name ai-code-review
```

> **Warning:** This is irreversible. All containers, volumes, and data on the node will be destroyed.

---

## Environment Variables

The `.env` file is generated automatically by `setup.sh` during deployment. All values are injected at container startup via the `env_file` directive in `docker-compose.yml`.

| Variable | Source | Description |
|---|---|---|
| `POSTGRES_USER` | `openssl rand -hex 4` | PostgreSQL username (e.g. `user_a1b2c3d4`) |
| `POSTGRES_PASSWORD` | `openssl rand -hex 16` | PostgreSQL password (32-char hex) |
| `POSTGRES_DB` | `openssl rand -hex 4` | PostgreSQL database name (e.g. `db_e5f6g7h8`) |
| `DATABASE_URL` | Constructed from above | Full connection string: `postgresql://<user>:<pass>@db:5432/<db>` |
| `SECRET_KEY` | `openssl rand -hex 32` | Application session/CSRF signing secret (64-char hex) |
| `ANTHROPIC_API_KEY` | Passed from deploy script | Anthropic Claude API key for AI code review |
| `GITHUB_TOKEN` | Passed from deploy script | GitHub API token for repository access and runner registration |

---

## Networking

### Docker Networks

| Network | Driver | Internal | Services |
|---|---|---|---|
| `db-net` | bridge | **Yes** | `db`, `backend` |
| `app-net` | bridge | No | `backend`, `frontend`, `proxy` |

`db-net` is marked `internal: true`, preventing any container on that network from initiating outbound internet connections. Only the backend bridges both networks.

### Port Mappings

| Layer | From | To | Protocol |
|---|---|---|---|
| Host → Nginx | `0.0.0.0:80` | `nginx:80` | HTTP |
| SSH tunnel | `localhost:8080` | `FABRIC node:80` | TCP (SSH-encrypted) |
| Nginx → Backend | `nginx` | `backend:8000` | HTTP (internal) |
| Nginx → Frontend | `nginx` | `frontend:80` | HTTP (internal) |
| Backend → Database | `backend` | `db:5432` | PostgreSQL (internal) |

### FABnetv4

The FABRIC node is assigned a FABnetv4 interface providing outbound internet access for package installation, Docker image pulls from GHCR, and GitHub API calls during setup. This interface is managed by the FABRIC orchestrator and is not user-configurable.

An IPv6 MSS clamp is applied during setup to prevent fragmentation issues on the FABRIC network:

```bash
sudo ip6tables -t mangle -A POSTROUTING -p tcp --tcp-flags SYN,RST SYN -j TCPMSS --set-mss 1200
```

---

## Logging

| Log | Location | Contents |
|---|---|---|
| Setup log | `/var/log/setup.log` | Full output of `setup.sh` on the FABRIC node |
| Actions runner log | `/var/log/actions-runner.log` | GitHub Actions runner stdout/stderr |
| FABRIC client log | `fabric_config/fablib.log` | FABRIC Python library at INFO level |
| Container logs | `docker logs <container>` | Per-service container stdout/stderr |

To tail the setup log during deployment:

```bash
ssh -F fabric_config/ssh_config ubuntu@<node-ip> "tail -f /var/log/setup.log"
```

To view logs for a specific container on the FABRIC node:

```bash
ssh -F fabric_config/ssh_config ubuntu@<node-ip> "docker logs ai-code-review-backend-1 --tail 100 -f"
```

---

## Project Structure

```
CSC468-Cloud-Fabric/
├── fabric/                         # FABRIC orchestration
│   ├── fabric_config/              # Credentials (git-ignored)
│   │   ├── fabric_rc               # FABRIC environment config
│   │   ├── tokens.json             # FABRIC API tokens
│   │   ├── fabric_bastion_key      # Bastion SSH private key
│   │   ├── slice_key               # Slice SSH private key
│   │   └── ssh_config              # SSH client config
│   ├── fabric_deploy.py            # Provision + deploy (main entry point)
│   ├── fabric_status.py            # Query slice state
│   ├── fabric_teardown.py          # Delete slice
│   ├── refresh_token.py            # FABRIC token lifecycle management
│   ├── tunnel_connect.py           # Open SSH tunnel (Windows Terminal helper)
│   └── test_open_terminals.py      # WSL terminal pane test utility
├── nginx/
│   └── nginx.conf                  # Reverse proxy routing + security config
├── containerd/
│   └── config.toml                 # containerd runtime configuration
├── docker_config/
│   └── daemon.json                 # Docker daemon config (systemd cgroup driver)
├── docker-compose.yml              # Container orchestration + hardening
├── install_docker.sh               # GPG-verified Docker CE + Compose installer
├── setup.sh                        # App deploy, secret generation, runner setup
├── requirements.txt                # Python dependencies
└── .gitignore                      # Excludes credentials, .env, venv
```
