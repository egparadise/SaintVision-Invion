printf '%s  %s\n' '8fc0fab42b9b483d600aff8265b4a3a4e8f3f517bf1d6e2c7e57f92098862c65' 'tests/rollback-01b1-swapback.sh' | sha256sum -c - \
  && bash 'tests/rollback-01b1-swapback.sh'
