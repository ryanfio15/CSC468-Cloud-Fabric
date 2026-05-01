import os, sys
from pathlib import Path


os.environ.setdefault("HOME", os.environ.get("USERPROFILE", ""))
sys.path.insert(0, str(Path(__file__).parent))
from fabric_deploy import load_fabric_rc
load_fabric_rc(Path(__file__).parent / "fabric_config/fabric_rc")
from fabrictestbed_extensions.fablib.fablib import FablibManager
fablib = FablibManager(token_location=str(Path(__file__).parent / "fabric_config/tokens.json"))
s = fablib.get_slice(os.environ["FABRIC_SLICE_NAME"])
print("State  :", s.get_state())
nodes = s.get_nodes()
print("Nodes  :", [n.get_name() for n in nodes])
if nodes:
    from fabric_deploy import NODE_NAME
    node = nodes[0]
    for n in nodes:
        if n.get_name() == NODE_NAME:
            node = n
            break
    ssh_cmd = node.get_ssh_command().strip('"')
    tunnel_cmd = ssh_cmd.replace("ssh ", "ssh -L 8080:localhost:80 ", 1)
    print("SSH    :", ssh_cmd)
    print("Tunnel :", tunnel_cmd)
    print("App URL: http://localhost:8080  (after running Tunnel)")
else:
    print("No nodes found — slice may still be provisioning or in an error state.")