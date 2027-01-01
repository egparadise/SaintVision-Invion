"""The terminal itself: exit codes, questions, and an unanswered question must be told apart."""
from terminal import Terminal, block, check, finish
t = Terminal()
check("zero", t.paste("true")[0] == 0)
rc, out = t.paste("bash -euo pipefail -c '\n echo \"확인\"\n exit 7\n' </dev/null"); check("seven and output", rc == 7 and "\n확인" in out, out)
t.paste(block("T0"))
ask = "( start || exit\nsure 'x' NAME why echo DONE\n)"
rc, out = t.paste(ask, answer=lambda n: "NAME " + n); check("right answer", rc == 0 and "\nDONE" in out, out)
rc, out = t.paste(ask, answer=lambda n: "NAME " + str((int(n) + 1) % 10000)); check("wrong answer", rc == 2 and "\nDONE" not in out, out)
rc, out = t.paste(ask, limit=3); check("no answer", rc is None, out)
finish()
