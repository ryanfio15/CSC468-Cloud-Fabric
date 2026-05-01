#!/usr/bin/env python3
"""
FABRIC deployment script for AI Code Review System.
Replaces CloudLab's profile.py — provisions a FABRIC slice,
uploads repo files, installs Docker, and starts all containers.

Prerequisites:
    pip install fabrictestbed-extensions
    Copy fabric_config/fabric_rc.example to fabric_config/fabric_rc and fill in your values.
    Download FABRIC credentials (tokens.json, bastion key, slice key) from the portal
    and place them in fabric_config/. Never commit fabric_rc or credential files.

Usage:
    python fabric_deploy.py
    python fabric_deploy.py --site STAR
"""

import argparse
import os
import subprocess
import sys
import tempfile
from pathlib import Path

# fabrictestbed_extensions requires HOME; on Windows only USERPROFILE is set
if "HOME" not in os.environ and "USERPROFILE" in os.environ:
    os.environ["HOME"] = os.environ["USERPROFILE"]

# Windows fix: the fim/fabrictestbed library uses NamedTemporaryFile and then re-opens
# the file by name in the same process, which fails on Windows due to exclusive file
# locking. Patch NamedTemporaryFile to use delete=False and clean up on context exit.
if sys.platform == "win32":
    _OrigNTF = tempfile.NamedTemporaryFile

    class _WinSafeNTF:
        def __init__(self, *args, **kwargs):
            kwargs["delete"] = False
            self._f = _OrigNTF(*args, **kwargs)
            self.name = self._f.name

        def write(self, data):
            return self._f.write(data)

        def flush(self):
            return self._f.flush()

        def close(self):
            return self._f.close()

        def __enter__(self):
            return self

        def __exit__(self, *args):
            self._f.close()
            try:
                os.unlink(self.name)
            except OSError:
                pass

    tempfile.NamedTemporaryFile = _WinSafeNTF

FABRIC_DIR = Path(__file__).parent / "fabric_config"
TOKEN_LOCATION = str(FABRIC_DIR / "tokens.json")

from fabrictestbed_extensions.fablib.fablib import FablibManager


def load_fabric_rc(fabric_rc: Path) -> dict:
    """Parse fabric_rc export statements into a dict and apply them to os.environ.

    Relative 'fabric_config/...' paths are rewritten to absolute paths based on
    the directory containing the fabric_rc file, so the scripts work regardless of
    the working directory they are invoked from.
    """
    if not fabric_rc.exists():
        print(f"ERROR: fabric_rc not found at {fabric_rc}")
        print("Copy fabric_config/fabric_rc.example to fabric_config/fabric_rc and fill in your values.")
        sys.exit(1)

    import re as _re
    fabric_dir = fabric_rc.parent  # absolute path to fabric_config/
    abs_prefix = str(fabric_dir).replace("\\", "/")  # forward-slash form for embedding in strings

    config = {}
    for line in fabric_rc.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        # Strip leading 'export ' if present
        if line.startswith("export "):
            line = line[len("export "):]
        key, _, value = line.partition("=")
        config[key.strip()] = value.strip()

    # Rewrite relative 'fabric_config/...' paths to absolute paths so fablib
    # can locate credential files regardless of the script's working directory.
    for key, value in list(config.items()):
        if value.startswith("fabric_config/"):
            config[key] = str(fabric_dir / value[len("fabric_config/"):])
        elif "fabric_config/" in value:
            # Handles FABRIC_SSH_COMMAND_LINE which embeds the path inside a quoted string.
            config[key] = value.replace("fabric_config/", abs_prefix + "/")

    os.environ.update(config)

    required = {"GITHUB_TOKEN", "ANTHROPIC_API_KEY"}
    missing = required - config.keys()
    if missing:
        print(f"ERROR: fabric_rc is missing required keys: {', '.join(sorted(missing))}")
        sys.exit(1)

    return config


SLICE_NAME = "ai-code-review"
NODE_NAME  = "node0"
SITE       = "TACC"   # any available FABRIC site: TACC, STAR, WASH, SALT, etc.
CORES      = 2
RAM        = 8        # GB
DISK       = 50       # GB
REPO_DIR   = "/home/ubuntu/repo"


def parse_args():
    p = argparse.ArgumentParser(description="Deploy AI Code Review System to FABRIC")
    p.add_argument("--site",       default=SITE,       help=f"FABRIC site (default: {SITE})")
    p.add_argument("--slice-name", default=SLICE_NAME)
    return p.parse_args()


def upload_repo(node, local_root: Path):
    """Upload every file the remote setup scripts need."""
    files = [
        ("install_docker.sh",         f"{REPO_DIR}/install_docker.sh"),
        ("setup.sh",                  f"{REPO_DIR}/setup.sh"),
        ("docker-compose.yml",        f"{REPO_DIR}/docker-compose.yml"),
        ("nginx/nginx.conf",          f"{REPO_DIR}/nginx/nginx.conf"),
        ("docker_config/daemon.json", f"{REPO_DIR}/docker_config/daemon.json"),
        ("containerd/config.toml",    f"{REPO_DIR}/containerd/config.toml"),
    ]

    # Create remote directories (use posixpath so Windows doesn't mangle the slashes)
    import posixpath
    dirs = {posixpath.dirname(dst) for _, dst in files}
    node.execute("mkdir -p " + " ".join(sorted(dirs)))

    for local_rel, remote in files:
        node.upload_file(str(local_root / local_rel), remote)
        print(f"  uploaded  {local_rel}")


def main():
    args = parse_args()
    config = load_fabric_rc(FABRIC_DIR / "fabric_rc")

    import subprocess
    subprocess.run([sys.executable, str(Path(__file__).parent / "refresh_token.py")], check=True)

    fablib = FablibManager(token_location=TOKEN_LOCATION)
    fablib.verify_and_configure()

    # ── 1. Create slice ──────────────────────────────────────────────────────
    print(f"Creating slice '{args.slice_name}' at {args.site}...")
    slice_obj = fablib.new_slice(name=args.slice_name)

    node = slice_obj.add_node(
        name=NODE_NAME,
        site=args.site,
        cores=CORES,
        ram=RAM,
        disk=DISK,
        image="default_ubuntu_22",
    )
    # FABnetv4 gives the node outbound internet access (apt, GHCR, GitHub API)
    node.add_fabnet(net_type="IPv4")

    slice_obj.submit()
    print("Slice submitted — waiting for node to become reachable via SSH...")

    slice_obj.wait_ssh(progress=True)
    slice_obj.update()
    slice_obj.post_boot_config()

    node = slice_obj.get_node(name=NODE_NAME)
    mgmt_ip = node.get_management_ip()

    # ── 2. Upload repository files ───────────────────────────────────────────
    print("\nUploading repository files...")
    upload_repo(node, Path(__file__).parent.parent)

    # ── 3. Install Docker ────────────────────────────────────────────────────
    print("\nInstalling Docker (takes ~2 min)...")
    node.execute(f"chmod +x {REPO_DIR}/install_docker.sh && sudo bash {REPO_DIR}/install_docker.sh")

    # ── 4. Start containers ──────────────────────────────────────────────────
    print("\nStarting containers...")
    node.execute(
        f"chmod +x {REPO_DIR}/setup.sh && "
        f"export GITHUB_TOKEN='{config['GITHUB_TOKEN']}' API_KEY='{config['ANTHROPIC_API_KEY']}' && "
        f"sudo -E bash {REPO_DIR}/setup.sh"
    )

    # ── 5. Done ──────────────────────────────────────────────────────────────
    print("\n" + "=" * 60)
    print("Deployment complete!")
    ssh_cmd = node.get_ssh_command().strip('"')
    tunnel_cmd = ssh_cmd.replace("ssh ", "ssh -L 8080:localhost:80 ", 1)
    print(f"  SSH      : {ssh_cmd}")
    print(f"  Tunnel   : {tunnel_cmd}")
    print(f"  App URL  : http://localhost:8080  (visit after running tunnel)")
    print(f"  Teardown : python fabric/fabric_teardown.py --slice-name {args.slice_name}")
    print("=" * 60)


if __name__ == "__main__":
    main()
