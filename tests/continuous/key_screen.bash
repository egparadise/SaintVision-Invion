set -eu
test -f /run/trial-login.pub && test ! -L /run/trial-login.pub
ssh-keygen -lf /run/trial-login.pub
