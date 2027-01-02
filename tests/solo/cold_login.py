import os
def put(path,raw):
    with path.open("xb") as f:
        os.fchmod(f.fileno(),0o600)
        f.write(raw)
