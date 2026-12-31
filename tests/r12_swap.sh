printf '%s  %s\n' '63d0d25f4e2865b85d1984c5e87baa139ed56a5b397c88d23d934e46bbc284ec' 'tests/rollback-01b1-restore.sh' | sha256sum -c - \
  && bash 'tests/rollback-01b1-restore.sh'
