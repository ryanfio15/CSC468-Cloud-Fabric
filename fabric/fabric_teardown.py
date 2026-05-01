#!/usr/bin/env python3
"""Delete a FABRIC slice created by fabric_deploy.py."""

import argparse
import os
import sys
from pathlib import Path

if "HOME" not in os.environ and "USERPROFILE" in os.environ:
    os.environ["HOME"] = os.environ["USERPROFILE"]

FABRIC_DIR = Path(__file__).parent / "fabric_config"
TOKEN_LOCATION = str(FABRIC_DIR / "tokens.json")


def load_fabric_rc(fabric_rc: Path):
    if not fabric_rc.exists():
        print(f"ERROR: fabric_rc not found at {fabric_rc}")
        sys.exit(1)
    fabric_dir = fabric_rc.parent
    abs_prefix = str(fabric_dir).replace("\\", "/")
    config = {}
    for line in fabric_rc.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export "):]
        key, _, value = line.partition("=")
        config[key.strip()] = value.strip()
    for key, value in list(config.items()):
        if value.startswith("fabric_config/"):
            config[key] = str(fabric_dir / value[len("fabric_config/"):])
        elif "fabric_config/" in value:
            config[key] = value.replace("fabric_config/", abs_prefix + "/")
    os.environ.update(config)


load_fabric_rc(FABRIC_DIR / "fabric_rc")

from fabrictestbed_extensions.fablib.fablib import FablibManager

SLICE_NAME = "ai-code-review"


def main():
    p = argparse.ArgumentParser(description="Tear down FABRIC slice")
    p.add_argument("--slice-name", default=SLICE_NAME)
    args = p.parse_args()

    fablib = FablibManager(token_location=TOKEN_LOCATION)
    try:
        slice_obj = fablib.get_slice(name=args.slice_name)
        slice_obj.delete()
        print(f"Slice '{args.slice_name}' deleted.")
    except Exception as e:
        print(f"Error deleting slice: {e}")


if __name__ == "__main__":
    main()
