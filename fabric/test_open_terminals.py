#!/usr/bin/env python3
"""
Standalone test for the 'open terminals' section of fabric_deploy.py (step 6).
Pass the SSH command printed by fabric_deploy as the first argument.

Usage:
    python fabric/test_open_terminals.py "ssh -i C:\\path\\to\\key -J bastion@host ubuntu@node_ip"
"""

import os
import re
import subprocess
import sys
from pathlib import Path


def to_wsl_path(win_path: str) -> str:
    result = subprocess.run(["wsl.exe", "wslpath", "-u", win_path],
                            capture_output=True, text=True)
    return result.stdout.strip()


def wsl_ssh_cmd(cmd: str) -> str:
    def replace_win_path(m):
        return to_wsl_path(m.group(0))
    return re.sub(r"[A-Za-z]:\\[^\s\"']+", replace_win_path, cmd)


def main():
    if len(sys.argv) < 2:
        print("Usage: python fabric/test_open_terminals.py \"<ssh command>\"")
        sys.exit(1)

    ssh_cmd = sys.argv[1].strip('"')
    tunnel_cmd = ssh_cmd.replace("ssh ", "ssh -L 8080:localhost:80 ", 1)

    print(f"SSH cmd   : {ssh_cmd}")
    print(f"Tunnel cmd: {tunnel_cmd}")

    wsl_cwd    = to_wsl_path(os.getcwd())
    wsl_ssh    = wsl_ssh_cmd(ssh_cmd)
    wsl_tunnel = wsl_ssh_cmd(tunnel_cmd)

    # Patch ssh_config in-place so IdentityFile paths use WSL-compatible absolute paths.
    # fablib regenerates ssh_config on each deploy, leaving IdentityFile lines blank,
    # and does not add a slice key entry to the wildcard host block.
    fabric_dir = Path(__file__).parent / "fabric_config"
    ssh_cfg_path = fabric_dir / "ssh_config"
    bastion_key_path = fabric_dir / "fabric_bastion_key"
    slice_key_path = fabric_dir / "slice_key"
    if ssh_cfg_path.exists() and bastion_key_path.exists():
        bastion_key_wsl = to_wsl_path(str(bastion_key_path))
        slice_key_wsl = to_wsl_path(str(slice_key_path)) if slice_key_path.exists() else ""
        patched = ssh_cfg_path.read_text()

        # Fix bastion host IdentityFile. count=1 ensures only the first IdentityFile
        # line (bastion section) is replaced, even when the value is blank.
        patched = re.sub(
            r"(?m)^(\s*IdentityFile[ \t]*).*$",
            lambda m: m.group(1).rstrip() + " " + bastion_key_wsl,
            patched,
            count=1,
        )

        # Ensure the wildcard host block has the slice key (fablib does not add this).
        if slice_key_wsl and "slice_key" not in patched:
            patched = patched.rstrip("\n") + (
                f"\n     IdentityFile {slice_key_wsl}"
                f"\n     IdentitiesOnly yes\n"
            )

        ssh_cfg_path.write_text(patched)
        print(f"Patched ssh_config: bastion → {bastion_key_wsl}")

    log_cmd    = f'{wsl_ssh} "tail -f /var/log/action-runner/log"'

    print(f"\nWSL cwd   : {wsl_cwd}")
    print(f"WSL ssh   : {wsl_ssh}")
    print(f"WSL tunnel: {wsl_tunnel}")
    print(f"Log cmd   : {log_cmd}")
    print("\nOpening terminals...")

    subprocess.Popen([
        "wt.exe", "new-tab",
        "wsl.exe", "bash", "-c",
        f"cd '{wsl_cwd}' && {log_cmd}; exec bash",
    ])
    subprocess.Popen([
        "wt.exe", "new-tab",
        "wsl.exe", "bash", "-c",
        f"cd '{wsl_cwd}' && {wsl_tunnel}; exec bash",
    ])

    print("Done — two new Windows Terminal tabs should have opened.")


if __name__ == "__main__":
    main()
