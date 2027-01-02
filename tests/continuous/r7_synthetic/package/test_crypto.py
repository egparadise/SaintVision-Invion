"""Synthetic GPG decryption and corrupt ciphertext rejection, no actual backup."""
import os, pathlib, shutil, subprocess as sp, tempfile
import restore
P=pathlib.Path
gpg=shutil.which("gpg") or "C:/Program Files/Git/usr/bin/gpg.exe"
with tempfile.TemporaryDirectory(prefix="sv-gpg-") as td:
    d=P(td);home=d/"keys";home.mkdir(mode=0o700)
    def path_for_gpg(p):
        return ("/"+p.drive[0].lower()+p.as_posix()[2:]) if os.name=="nt" else str(p)
    def run(*args):
        sp.run([gpg,"--homedir",path_for_gpg(home),"--batch",*args],check=True,stdout=sp.DEVNULL,stderr=sp.DEVNULL,timeout=60)
    try:
        run("--pinentry-mode","loopback","--passphrase","","--quick-generate-key","restore-fixture","rsa2048","encrypt","1d")
        plain=d/"fixture";plain.write_bytes(os.urandom(8192))
        cipher=d/"archive.gpg"
        run("--recipient","restore-fixture","--encrypt","--output",path_for_gpg(cipher),path_for_gpg(plain))
        restore.decrypt_to(d/"decoded",path_for_gpg(cipher),path_for_gpg(home),gpg)
        assert restore.digest(d/"decoded")==restore.digest(plain)
        cipher.write_bytes(cipher.read_bytes()[:30])
        try:restore.decrypt_to(d/"bad",path_for_gpg(cipher),path_for_gpg(home),gpg)
        except (sp.CalledProcessError,ValueError):pass
        else:raise AssertionError()
    finally:
        ctl=pathlib.Path(gpg).with_name("gpgconf.exe" if os.name=="nt" else "gpgconf")
        if ctl.exists():sp.run([str(ctl),"--homedir",path_for_gpg(home),"--kill","gpg-agent"],capture_output=True)
assert not d.exists()
print("GPG good/corrupt and plaintext removal PASS")

