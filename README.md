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
- [Prerequisites](#prerequisites)
- [Configuration](#configuration)
- [Deployment](#deployment)
  - [1. Provision and Deploy](#1-provision-and-deploy)
  - [2. Access the Application](#2-access-the-application)
  - [3. Check Status](#3-check-status)
  - [4. Teardown](#4-teardown)
- [Environment Variables](#environment-variables)
- [Networking](#networking)
- [Security](#security)
- [Logging](#logging)
- [Project Structure](#project-structure)

---

## Overview

This project automates the full lifecycle of deploying a multi-container AI Code Review application onto FABRIC cloud infrastructure. It handles:

- **Infrastructure provisioning** — creates a FABRIC slice with a Ubuntu 22 VM at a specified site (e.g., TACC)
- **Runtime installation** — installs Docker CE and Docker Compose on the provisioned node
- **Application deployment** — clones and builds the application from source, then starts all containers
- **CI/CD integration** — registers a self-hosted GitHub Actions runner with a `fabric` label on the remote node
- **Connectivity** — provides SSH tunneling utilities for secure local access

---

## Architecture

```
Local Machine (Windows/WSL)
│
│  python fabric/fabric_deploy.py
│
▼
FABRIC Testbed API (orchestrator.fabric-testbed.net)
│
│  Provisions slice at TACC site
│
▼
FABRIC Slice Node (Ubuntu 22 — 2 cores, 8 GB RAM, 50 GB disk)
│
│  FABnetv4 (internet access)
│
├─── Docker Network: app-net (bridge)
│    ├── [nginx:alpine]       port 80 → exposed to host
│    ├── [frontend:80]        serves React/static UI
│    └── [backend:8000]       REST API (FastAPI/Flask)
│
├─── Docker Network: db-net (internal, isolated)
│    ├── [backend:8000]       connects to db
│    └── [postgres:5432]      data persisted in pgdata volume
│
└─── GitHub Actions Runner    /opt/actions-runner (background process)

Local Access (via SSH port-forward):
  localhost:8080  ──SSH tunnel──▶  FABRIC Node:80  ──▶  nginx
```

### Request Routing

All external traffic enters through Nginx on port 80. Nginx inspects the request path and routes to the appropriate upstream service:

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
| Internal Port | `5432` |
| Network | `db-net` (isolated) |
| Volume | `pgdata:/var/lib/postgresql/data` |
| Health Check | `pg_isready -U postgres` every 5 s, 5 retries |

PostgreSQL 16 serves as the application database. It is placed on a dedicated internal network (`db-net`) that has no external connectivity — only the backend service can reach it. Database credentials are randomly generated at setup time and injected via an `.env` file.

#### Backend (`backend`)

| Property | Value |
|---|---|
| Image | `ghcr.io/ryanfio15/ai-code-review-system-backend:latest` |
| Internal Port | `8000` |
| Networks | `db-net`, `app-net` |
| Depends On | `db` (healthy) |

The backend service provides a REST API for all application logic: authentication, repository management, commit listing, and AI-powered code review via the Anthropic Claude API. It bridges both Docker networks so it can query the database while also being reachable through Nginx.

The backend does not start until the `db` service passes its health check, preventing connection errors on initialization.

#### Frontend (`frontend`)

| Property | Value |
|---|---|
| Image | `ghcr.io/ryanfio15/ai-code-review-system-frontend:latest` |
| Internal Port | `80` |
| Network | `app-net` |
| Depends On | `backend` |

The frontend serves the web UI. It communicates with the backend exclusively through Nginx (no direct container-to-container calls from the browser), keeping the network topology simple.

#### Reverse Proxy (`proxy`)

| Property | Value |
|---|---|
| Image | `nginx:alpine` |
| Exposed Port | `80` (host → container) |
| Network | `app-net` |
| Config | `./nginx/nginx.conf` (read-only bind mount) |
| Depends On | `frontend` |

Nginx is the single ingress point for the entire application. It terminates all HTTP connections and forwards requests to the correct upstream based on the URL path (see [Nginx Reverse Proxy](#nginx-reverse-proxy) below).

---

### Nginx Reverse Proxy

Configuration: `nginx/nginx.conf`

```nginx
events {}

http {
    server {
        listen 80;
        server_name _;

        location ~ ^/(auth|repositories|github|commits|review-commit|reviews|health) {
            proxy_pass http://backend:8000;
            proxy_set_header Host $host;
            proxy_set_header X-Real-IP $remote_addr;
            proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        }

        location / {
            proxy_pass http://frontend:80;
            proxy_set_header Host $host;
            proxy_set_header X-Real-IP $remote_addr;
            proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        }
    }
}
```

The proxy preserves the original `Host` header and forwards the client IP using `X-Real-IP` and `X-Forwarded-For` so the backend can perform IP-based logging or rate limiting if needed.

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

Any GitHub Actions workflow step tagged with `runs-on: [self-hosted, fabric]` will be dispatched to this node. The registration token is fetched fresh from the GitHub API during setup and any stale previous registrations are cleared automatically.

---

### FABRIC Orchestration Scripts

All scripts live in the `fabric/` directory and require a Python virtual environment with `fabrictestbed-extensions>=1.6.0`.

#### `fabric/fabric_deploy.py` — Provision and Deploy

The main entry point. Performs the full deployment workflow:

1. Loads FABRIC credentials from `fabric_config/fabric_rc` and `fabric_config/tokens.json`
2. Refreshes the FABRIC API token if it is within 30 minutes of expiry
3. Creates a new FABRIC slice with a single Ubuntu 22 node at the specified site
4. Allocates: 2 CPU cores, 8 GB RAM, 50 GB disk, FABnetv4 interface
5. Waits for SSH to become available
6. Uploads this repository's configuration files to `/home/ubuntu/repo/`
7. Runs `install_docker.sh` to install Docker CE and Docker Compose
8. Runs `setup.sh` with the GitHub and Anthropic API tokens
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

#### `fabric/tunnel_connect.py` — Open SSH Tunnels

Opens two Windows Terminal pane tabs: one for an interactive SSH shell and one for the port-forwarding tunnel combined with log tailing. Patches the `ssh_config` with absolute Windows-compatible key paths before connecting.

```bash
python fabric/tunnel_connect.py
```

#### `fabric/refresh_token.py` — Refresh API Token

Validates the FABRIC API token expiry and refreshes it if needed. Called automatically by `fabric_deploy.py` but can also be run standalone.

```bash
python fabric/refresh_token.py
```

---

## Prerequisites

- **Python 3.9+** with `pip`
- **FABRIC account** with a valid project and credentials
- **GitHub Personal Access Token** with `repo` and `admin:org` scopes (for runner registration and repo cloning)
- **Anthropic API Key** for Claude-powered code review
- **Windows Terminal** (for `tunnel_connect.py` multi-pane support) or any SSH client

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

> These files are listed in `.gitignore` and must never be committed.

### 2. Python Environment

```bash
python -m venv venv
source venv/bin/activate          # Windows: venv\Scripts\activate
pip install -r requirements.txt
```

### 3. API Keys

The deployment script reads `GITHUB_TOKEN` and `ANTHROPIC_API_KEY` from the environment or from a source in `fabric_rc`. Ensure these are set before running:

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

The script will print progress and finish with output similar to:

```
Slice is Active.
SSH Command:  ssh -i fabric_config/slice_key -F fabric_config/ssh_config ubuntu@2001:db8::1
Tunnel Command: ssh -L 8080:localhost:80 -i fabric_config/slice_key -F fabric_config/ssh_config ubuntu@2001:db8::1
App URL: http://localhost:8080
```

Full provisioning typically takes 5–10 minutes including Docker installation and image builds.

### 2. Access the Application

Open the SSH tunnel in a terminal:

```bash
ssh -L 8080:localhost:80 -i fabric_config/slice_key -F fabric_config/ssh_config ubuntu@<node-ip>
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

> This is irreversible. All containers, volumes, and data on the node will be destroyed.

---

## Environment Variables

The `.env` file is generated automatically by `setup.sh` during deployment. All values are injected at container startup via the `env_file` directive in `docker-compose.yml`.

| Variable | Source | Description |
|---|---|---|
| `POSTGRES_USER` | Randomly generated | PostgreSQL database user |
| `POSTGRES_PASSWORD` | Randomly generated | PostgreSQL database password |
| `POSTGRES_DB` | Randomly generated | PostgreSQL database name |
| `DATABASE_URL` | Constructed | Full connection string: `postgresql://<user>:<password>@db:5432/<db>` |
| `SECRET_KEY` | Randomly generated | Application session/signing secret |
| `ANTHROPIC_API_KEY` | Passed from deploy script | Claude API key for AI code review |
| `GITHUB_TOKEN` | Passed from deploy script | GitHub API token for repository access |

---

## Networking

### Docker Networks

| Network | Driver | Internal | Services |
|---|---|---|---|
| `db-net` | bridge | Yes | `db`, `backend` |
| `app-net` | bridge | No | `backend`, `frontend`, `proxy` |

`db-net` is marked `internal: true`, which prevents any container on that network from reaching the internet or the host. Only the backend, which is also on `app-net`, can bridge the two networks.

### Port Mappings

| Layer | From | To | Protocol |
|---|---|---|---|
| Host → Nginx | `80` | `nginx:80` | HTTP |
| SSH tunnel | `localhost:8080` | `FABRIC node:80` | TCP |
| Nginx → Backend | `nginx:80` | `backend:8000` | HTTP (proxied) |
| Nginx → Frontend | `nginx:80` | `frontend:80` | HTTP (proxied) |
| Backend → Database | `backend` | `db:5432` | PostgreSQL |

### FABnetv4

The FABRIC node is assigned a FABnetv4 interface that provides outbound internet access for package installation, Docker image pulls from GHCR, and GitHub API calls during setup. This interface is not user-configurable and is managed by the FABRIC orchestrator.

---

## Security

- **Database isolation** — the `db-net` network is flagged `internal: true`, making the database reachable only by the backend container
- **Random credentials** — all database passwords and application secret keys are randomly generated per deployment; no default credentials are ever used
- **SSH keys** — all private key files are stored in `fabric_config/` which is listed in `.gitignore`
- **Token refresh** — FABRIC API tokens are validated and refreshed automatically with a 30-minute expiry buffer before any deployment begins
- **Runner token hygiene** — stale GitHub Actions runner registrations are cleared and a fresh registration token is obtained each time `setup.sh` runs
- **No exposed database port** — PostgreSQL port `5432` is never mapped to the host; it is only accessible within the internal Docker network

---

## Logging

| Log | Location | Contents |
|---|---|---|
| Setup log | `/var/log/setup.log` | Full output of `setup.sh` execution on the FABRIC node |
| Actions runner log | `/var/log/actions-runner.log` | GitHub Actions runner stdout/stderr |
| FABRIC client log | `fabric_config/fablib.log` | FABRIC Python library (INFO level) |
| Container logs | `docker logs <container>` | Per-service container output |

To tail the setup log during deployment:

```bash
ssh -F fabric_config/ssh_config ubuntu@<node-ip> "tail -f /var/log/setup.log"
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
│   ├── refresh_token.py            # FABRIC token refresh
│   └── tunnel_connect.py           # Open SSH tunnel terminal tabs
├── nginx/
│   └── nginx.conf                  # Reverse proxy routing rules
├── containerd/
│   └── config.toml                 # containerd runtime config
├── docker_config/
│   └── daemon.json                 # Docker daemon config (systemd cgroup driver)
├── docker-compose.yml              # Container orchestration definition
├── install_docker.sh               # Docker CE + Compose installation script
├── setup.sh                        # App deployment + runner setup script
├── requirements.txt                # Python dependencies (fabrictestbed-extensions)
└── .gitignore
```
