"""Run here once, never in CI: the unchanged owner_vault.pack seals throwaway test keys. The keys and the passphrase are forgotten."""
import secrets, sys
from pathlib import Path
from cryptography.hazmat.primitives import serialization as s
from cryptography.hazmat.primitives.asymmetric import ec
sys.path[:0] = sys.argv[1:3]; import owner_vault
here = Path(__file__).parent; tenant = "11111111-1111-4111-8111-111111111111"
def key(): return ec.generate_private_key(ec.SECP256R1()).private_bytes(s.Encoding.PEM, s.PrivateFormat.PKCS8, s.BestAvailableEncryption(secrets.token_bytes(32)))
for name, role, keys in (("box-pc2-a", "pc2", ("root", "issuer")), ("box-pc2-b", "pc2", ("root", "issuer")), ("box-pc5-a", "pc5", ("bootstrap", "transfer", "operator", "enable")), ("box-pc5-b", "pc5", ("bootstrap", "transfer", "operator", "enable"))):
    word = secrets.token_bytes(32); raw = owner_vault.pack(role, tenant, {k: key() for k in keys}, word); owner_vault.unpack(raw, role, tenant, word); (here / (name + ".json")).write_bytes(raw); print(name, len(raw))
