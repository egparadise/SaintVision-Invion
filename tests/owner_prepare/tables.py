"""The tables PowerShell wrote, read by the product's own readers."""
import pathlib,sys
sys.path[:0]=["tools","deploy/lan"]
from node_issuance_authority import parse
from renewal_relay import decode
folder=pathlib.Path(sys.argv[1])
assert set(parse((folder/"recovery-owners.json").read_bytes()))=={"node1","node4"}
assert set(decode((folder/"issuance-transfer.json").read_bytes()))=={"node2","node3"} and set(decode((folder/"relay-hosts.json").read_bytes())["hosts"])=={"node1","node2","node3","node4"}
print("RESULT the product readers take all tables")
