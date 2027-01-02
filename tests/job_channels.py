def frame(script):
    return ("(\n"+script.rstrip("\n")+"\n); exit $?\n").encode()
