#!/bin/bash
set -eu
cd "$(dirname "$0")"
export SSH_ORIGINAL_COMMAND=host
date() { test "$*" = "-u +%Y-%m-%dT%H:%M:%SZ" && echo "$FIX_STAMP"; }
timedatectl() { test "$*" = "show -p NTPSynchronized" && echo "NTPSynchronized=$FIX_SYNC" && test "$FIX_FAIL" = 0; }
source ./sv-read-gate
