#!/usr/bin/env python3
"""
Open Windows Terminal tabs for SSH, tunnel, and runner log.
Fetches the SSH command live from the FABRIC slice — no env vars needed.

Usage:
    python fabric/tunnel_connect.py
"""

import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

# fabrictestbed_extensions requires HOME; on Windows only USERPROFILE is set
if "HOME" not in os.environ and "USERPROFILE" in os.environ:
    os.environ["HOME"] = os.environ["USERPROFILE"]

# Windows fix: NamedTemporaryFile exclusive lock workaround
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

sys.path.insert(0, str(Path(__file__).parent))
from fabric_deploy import load_fabric_rc, SLICE_NAME, NODE_NAME
load_fabric_rc(FABRIC_DIR / "fabric_rc")

from fabrictestbed_extensions.fablib.fablib import FablibManager

fablib = FablibManager(token_location=str(FABRIC_DIR / "tokens.json"))
slice_obj = fablib.get_slice(SLICE_NAME)
slice_obj.update()
try:
    node = slice_obj.get_node(NODE_NAME)
except Exception:
    nodes = slice_obj.get_nodes()
    if not nodes:
        print("ERROR: No nodes found in slice.")
        sys.exit(1)
    node = nodes[0]
    print(f"Warning: node '{NODE_NAME}' not found — using '{node.get_name()}'")

ssh_cmd    = node.get_ssh_command().strip('"')
tunnel_cmd = ssh_cmd.replace("ssh ", "ssh -L 8080:localhost:80 ", 1)

print(f"SSH    : {ssh_cmd}")
print(f"Tunnel : {tunnel_cmd}")


# Patch ssh_config so IdentityFile lines have Windows absolute paths.
ssh_cfg_path     = FABRIC_DIR / "ssh_config"
bastion_key_path = FABRIC_DIR / "fabric_bastion_key"
slice_key_path   = FABRIC_DIR / "slice_key"
if ssh_cfg_path.exists() and bastion_key_path.exists():
    bastion_key_win = str(bastion_key_path).replace("\\", "/")
    slice_key_win   = str(slice_key_path).replace("\\", "/") if slice_key_path.exists() else ""
    patched = ssh_cfg_path.read_text()
    patched = re.sub(
        r"(?m)^(\s*IdentityFile[ \t]*).*$",
        lambda m: m.group(1).rstrip() + " " + bastion_key_win,
        patched,
        count=1,
    )
    if slice_key_win and "slice_key" not in patched:
        patched = patched.rstrip("\n") + (
            f"\n     IdentityFile {slice_key_win}"
            f"\n     IdentitiesOnly yes\n"
        )
    ssh_cfg_path.write_text(patched)
    print(f"Patched ssh_config: bastion → {bastion_key_win}")

tunnel_log_cmd = f"{tunnel_cmd} -t 'sudo tail -F /var/log/actions-runner.log'"

proj_dir = str(Path(__file__).parent.parent)

print("\nOpening terminals...")
# Open one tab with a vertical split: left = interactive shell, right = tunnel + log
# -d sets the working directory so relative fabric_config/ paths in ssh_cmd resolve correctly
subprocess.Popen([
    "wt.exe", "new-tab", "-d", proj_dir, "--",
    "powershell.exe", "-NoExit", "-Command", ssh_cmd,
    ";", "split-pane", "-V", "-d", proj_dir, "--",
    "powershell.exe", "-NoExit", "-Command", tunnel_log_cmd,
])
print(f"App URL : http://localhost:8080")
