"""The 서명 장비 program itself. Only the node inside 서명 장비's own Docker Desktop is a stand-in."""
import json
import sys
sys.path.insert(0, "/opt/pc5/fieldtrial")
import sv_round


def node5(cfg, kind, nonce, batch):
    if kind == "install":
        assert (sv_round.TRUST / "renewal-node5" / batch / "inspect-install/rotation.json").is_file()
    return {"nodeId": cfg["nodes"]["node5"], "nonce": nonce, "nodeSignature": "3" * 128}


sv_round.node5 = node5
try:
    sv_round.main()
except (Exception, KeyboardInterrupt) as error:
    sys.exit("중단: " + (str(error) if type(error) is ValueError else type(error).__name__))
