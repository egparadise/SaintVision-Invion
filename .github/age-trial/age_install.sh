#!/usr/bin/env bash
# Single-script field gate for official Ubuntu `age` package installation, verification, and removal.
# Built on .work/age-install-review/age-gate.sh (0a3f5205) for SaintVision 02-stage preparation.
# Usage:
#   bash age_install.sh plan-online
#   bash age_install.sh install-online
#   bash age_install.sh fetch-offline <out-dir>
#   bash age_install.sh plan-offline <bundle-dir> <expected-sha256>
#   bash age_install.sh install-offline <bundle-dir> <expected-sha256>
#   bash age_install.sh verify
#   bash age_install.sh remove
# Exit codes: 0=PASS, 1=STOP (mismatch/plan violation/restart/pending/verify failure), 2=UNKNOWN (unreadable/env/usage)
set -euo pipefail
export LC_ALL=C
umask 077

POST_APT=0
STATE_DIR="/var/lib/saintvision-age-install"
APT_SOURCES_MAIN="/etc/apt/sources.list"
APT_SOURCES_DIR="/etc/apt/sources.list.d"
UBUNTU_KEYRING="/usr/share/keyrings/ubuntu-archive-keyring.gpg"

stop() {
  if [[ "$POST_APT" -eq 1 ]]; then
    echo "STOP: $* — DO NOT RE-RUN, REPORT IMMEDIATELY" >&2
  else
    echo "STOP: $*" >&2
  fi
  exit 1
}

unknown() {
  if [[ "$POST_APT" -eq 1 ]]; then
    echo "UNKNOWN: $* — DO NOT RE-RUN, REPORT IMMEDIATELY" >&2
  else
    echo "UNKNOWN: $*" >&2
  fi
  exit 2
}

_CLEANUP_PATHS=()
cleanup() {
  local p
  for p in "${_CLEANUP_PATHS[@]+"${_CLEANUP_PATHS[@]}"}"; do
    [[ -n "$p" ]] && rm -rf "$p"
  done
}
trap cleanup EXIT

act="${1:-}"
[[ -n "$act" ]] || unknown "usage: $0 {plan-online|install-online|fetch-offline|plan-offline|install-offline|verify|remove}"

os_codename() {
  test -r /etc/os-release || unknown "cannot read /etc/os-release"
  # shellcheck disable=SC1091
  . /etc/os-release
  [[ "${ID:-}" == "ubuntu" ]] || stop "unsupported OS ID=${ID:-unknown} (Ubuntu only)"
  case "${VERSION_CODENAME:-}" in
    jammy|noble|resolute) printf '%s' "$VERSION_CODENAME" ;;
    *) stop "unsupported Ubuntu codename=${VERSION_CODENAME:-unknown} (only jammy/noble/resolute)" ;;
  esac
}

installed_status() {
  LC_ALL=C dpkg-query -W -f='${db:Status-Status}' age 2>/dev/null || true
}

installed_version() {
  LC_ALL=C dpkg-query -W -f='${Version}' age 2>/dev/null || true
}

verify_installed_files() {
  local st
  st="$(installed_status)"
  [[ "$st" == "installed" ]] || stop "age dpkg status=$st"
  LC_ALL=C dpkg --verify age || stop "dpkg --verify age failed"
  [[ -f /usr/bin/age && ! -L /usr/bin/age && -x /usr/bin/age ]] || stop "/usr/bin/age missing or invalid"
  [[ -f /usr/bin/age-keygen && ! -L /usr/bin/age-keygen && -x /usr/bin/age-keygen ]] || stop "/usr/bin/age-keygen missing or invalid"
  local perms
  perms="$(LC_ALL=C stat -c '%U:%G %a' /usr/bin/age /usr/bin/age-keygen)" || unknown "cannot stat /usr/bin/age"
  while IFS= read -r line; do
    [[ "$line" == "root:root 755" ]] || stop "unexpected permissions on age binary: $line"
  done <<< "$perms"
}

check_apt_signature_policy() {
  local cfg
  cfg="$(LC_ALL=C apt-config dump)" || unknown "apt-config dump failed"
  if LC_ALL=C grep -Eiq '^(Acquire::AllowInsecureRepositories|Acquire::AllowDowngradeToInsecureRepositories|Acquire::AllowWeakRepositories|APT::Get::AllowUnauthenticated)[[:space:]]+"(true|1|yes)";' <<< "$cfg"; then
    stop "APT signature verification is disabled in apt-config"
  fi
  if LC_ALL=C grep -Eiq '^Acquire::Check-Valid-Until[[:space:]]+"(false|0|no)";' <<< "$cfg"; then
    stop "APT Check-Valid-Until is disabled in apt-config"
  fi

  local files=() f
  [[ -e "$APT_SOURCES_MAIN" ]] && files+=("$APT_SOURCES_MAIN")
  if [[ -d "$APT_SOURCES_DIR" ]]; then
    shopt -s nullglob
    for f in "$APT_SOURCES_DIR"/*.list "$APT_SOURCES_DIR"/*.sources; do
      files+=("$f")
    done
    shopt -u nullglob
  fi
  for f in "${files[@]+"${files[@]}"}"; do
    [[ -r "$f" ]] || unknown "cannot read APT source file: $f"
    local stripped
    stripped="$(LC_ALL=C sed 's/#.*$//' "$f")"
    if LC_ALL=C grep -Eiq '(trusted|allow-insecure|allow-weak|allow-downgrade-to-insecure)[[:space:]]*=[[:space:]]*(yes|true|1)' <<< "$stripped"; then
      stop "APT source disables signature verification (option=yes): $f"
    fi
    if LC_ALL=C grep -Eiq '^[[:space:]]*(Trusted|Allow-Insecure|Allow-Weak|Allow-Downgrade-To-Insecure)[[:space:]]*:[[:space:]]*(yes|true|1)([[:space:]]|$)' <<< "$stripped"; then
      stop "APT source disables signature verification (DEB822 header): $f"
    fi
    if LC_ALL=C grep -Eiq '(check-valid-until[[:space:]]*=[[:space:]]*(no|false|0)|^[[:space:]]*Check-Valid-Until[[:space:]]*:[[:space:]]*(no|false|0)([[:space:]]|$))' <<< "$stripped"; then
      stop "APT source disables Check-Valid-Until: $f"
    fi
  done
}

verify_release_signature() {
  local codename="$1" prefix="$2"
  [[ -f "$UBUNTU_KEYRING" && -r "$UBUNTU_KEYRING" ]] || unknown "Ubuntu archive keyring missing or unreadable: $UBUNTU_KEYRING"
  local verifier=""
  if command -v sqv >/dev/null 2>&1; then
    verifier="sqv"
  elif command -v gpgv >/dev/null 2>&1; then
    verifier="gpgv"
  else
    unknown "neither sqv nor gpgv is available to verify Ubuntu APT signatures"
  fi

  local inrel="${prefix}_InRelease"
  local rel="${prefix}_Release"
  local relgpg="${prefix}_Release.gpg"
  local verified_txt=""
  if [[ -f "$inrel" && -r "$inrel" ]]; then
    verified_txt="$(mktemp)" || unknown "cannot create temp file for signature verification"
    _CLEANUP_PATHS+=("$verified_txt")
    if [[ "$verifier" == "gpgv" ]]; then
      LC_ALL=C gpgv --keyring "$UBUNTU_KEYRING" --output "$verified_txt" "$inrel" >/dev/null 2>&1 \
        || stop "Ubuntu archive signature verification failed for $inrel"
    else
      LC_ALL=C sqv --keyring "$UBUNTU_KEYRING" --cleartext --output "$verified_txt" "$inrel" >/dev/null 2>&1 \
        || stop "Ubuntu archive signature verification failed for $inrel"
    fi
  elif [[ -f "$rel" && -r "$rel" && -f "$relgpg" && -r "$relgpg" ]]; then
    if [[ "$verifier" == "gpgv" ]]; then
      LC_ALL=C gpgv --keyring "$UBUNTU_KEYRING" "$relgpg" "$rel" >/dev/null 2>&1 \
        || stop "Ubuntu archive signature verification failed for $rel"
    else
      LC_ALL=C sqv --keyring "$UBUNTU_KEYRING" "$relgpg" "$rel" >/dev/null 2>&1 \
        || stop "Ubuntu archive signature verification failed for $rel"
    fi
    verified_txt="$rel"
  else
    stop "no signed InRelease or Release+Release.gpg found for $prefix"
  fi

  LC_ALL=C grep -Eq '^Origin:[[:space:]]+Ubuntu[[:space:]]*$' "$verified_txt" \
    || stop "signed Release Origin is not Ubuntu ($prefix)"
  LC_ALL=C grep -Eq '^Label:[[:space:]]+Ubuntu[[:space:]]*$' "$verified_txt" \
    || stop "signed Release Label is not Ubuntu ($prefix)"
  LC_ALL=C grep -Eq "^Codename:[[:space:]]+${codename}[[:space:]]*$" "$verified_txt" \
    || stop "signed Release Codename does not match $codename ($prefix)"
  LC_ALL=C grep -Eq "^Suite:[[:space:]]+${codename}(-(updates|security))?[[:space:]]*$" "$verified_txt" \
    || stop "signed Release Suite does not match $codename ($prefix)"
}

check_ubuntu_signed_origin() {
  local codename="$1" candidate="$2" policy_out="$3"
  check_apt_signature_policy

  local origin_lines
  origin_lines="$(LC_ALL=C awk -v ver="$candidate" '
    $1 == "***" && $2 == ver { in_blk = 1; next }
    $1 == ver && $2 ~ /^[0-9]+$/ { in_blk = 1; next }
    in_blk && $1 ~ /^[0-9]+$/ { print; next }
    in_blk { exit }
  ' <<< "$policy_out")"
  [[ -n "$origin_lines" ]] || unknown "cannot read APT origin for age=$candidate"

  local all_policy targets
  all_policy="$(LC_ALL=C apt-cache policy)" || unknown "apt-cache policy failed"
  targets="$(LC_ALL=C apt-get indextargets)" || unknown "apt-get indextargets failed"

  local official_count=0 line
  while IFS= read -r line; do
    [[ -n "$line" ]] || continue
    if LC_ALL=C grep -Eq '^[[:space:]]*[0-9]+[[:space:]]+/var/lib/dpkg/status([[:space:]]|$)' <<< "$line"; then
      continue
    fi

    local uri suite_comp arch pkg_word suite comp
    read -r _ uri suite_comp arch pkg_word _ <<< "$line"
    [[ -n "$uri" && -n "$suite_comp" && -n "$arch" && "$pkg_word" == "Packages" ]] \
      || stop "unexpected APT policy origin line for age=$candidate: $line"
    suite="${suite_comp%%/*}"
    comp="${suite_comp#*/}"
    [[ "$comp" == "universe" ]] || stop "candidate age=$candidate is not in universe component: $line"
    case "$suite" in
      "$codename"|"$codename-updates"|"$codename-security") ;;
      *) stop "candidate age=$candidate suite=$suite does not match $codename" ;;
    esac

    # Match this exact entry in full `apt-cache policy` and verify its release metadata (o=Ubuntu, l=Ubuntu, n=$codename, a=$suite, c=universe)
    local rel_meta
    rel_meta="$(LC_ALL=C awk -v u="$uri" -v sc="$suite_comp" -v a="$arch" '
      $1 ~ /^[0-9]+$/ && $2 == u && $3 == sc && $4 == a && $5 == "Packages" { hit = 1; next }
      hit && $1 == "release" { print $2; exit }
      hit && $1 ~ /^[0-9]+$/ { exit }
    ' <<< "$all_policy")"
    [[ -n "$rel_meta" ]] || stop "missing signed release metadata in apt-cache policy for $uri $suite_comp"

    local has_o=0 has_l=0 has_n=0 has_a=0 has_c=0 kv
    IFS=',' read -r -a kvs <<< "$rel_meta"
    for kv in "${kvs[@]}"; do
      case "$kv" in
        "o=Ubuntu") has_o=1 ;;
        "l=Ubuntu") has_l=1 ;;
        "n=$codename") has_n=1 ;;
        "a=$suite") has_a=1 ;;
        "c=universe") has_c=1 ;;
      esac
    done
    if [[ "$has_o" -ne 1 || "$has_l" -ne 1 || "$has_n" -ne 1 || "$has_a" -ne 1 || "$has_c" -ne 1 ]]; then
      stop "non-Ubuntu release metadata for age=$candidate ($uri $suite_comp): $rel_meta"
    fi

    # Locate the cached Packages file via default `apt-get indextargets` stanzas and cryptographically verify its InRelease / Release+Release.gpg
    local uri_norm="${uri%/}"
    local pkg_files
    pkg_files="$(LC_ALL=C awk -v u="$uri_norm" -v s="$suite" -v c="$comp" -v a="$arch" '
      function flush() {
        sub(/\/+$/, "", repo_uri);
        if (created == "Packages" && repo_uri == u && (st == s || cn == s) && cmp == c && ar == a && fn != "") {
          print fn;
        }
        created = repo_uri = st = cn = cmp = ar = fn = "";
      }
      /^[[:space:]]*$/ { flush(); next }
      {
        idx = index($0, ":");
        if (idx > 0) {
          k = tolower(substr($0, 1, idx - 1));
          v = substr($0, idx + 1);
          sub(/^[[:space:]]+/, "", v);
          sub(/[[:space:]]+$/, "", v);
          if (k == "created-by") created = v;
          else if (k == "repo-uri") repo_uri = v;
          else if (k == "suite") st = v;
          else if (k == "codename") cn = v;
          else if (k == "component") cmp = v;
          else if (k == "architecture") ar = v;
          else if (k == "filename") fn = v;
        }
      }
      END { flush(); }
    ' <<< "$targets")"
    [[ -n "$pkg_files" ]] || unknown "cannot locate cached APT index target for $uri $suite_comp ($arch)"

    local pf prefix
    while IFS= read -r pf; do
      [[ -n "$pf" ]] || continue
      prefix="${pf%"_${comp}_binary-${arch}_Packages"*}"
      [[ "$prefix" != "$pf" && -n "$prefix" ]] || unknown "cannot derive Release path from index target: $pf"
      verify_release_signature "$codename" "$prefix"
    done <<< "$pkg_files"

    official_count=$((official_count + 1))
  done <<< "$origin_lines"
  [[ "$official_count" -ge 1 ]] || stop "no verified Ubuntu signed universe origin for age=$candidate"
}

check_plan_exact() {
  local want="$1"
  shift
  local plan got
  plan="$(LC_ALL=C "$@" -s 2>&1)" || unknown "apt-get simulation failed: $(tail -n 3 <<< "$plan")"
  got="$(LC_ALL=C awk '/^(Inst|Remv|Purg) /{print $1" "$2}' <<< "$plan")"
  [[ "$got" == "$want" ]] || stop "plan changes more than age: $(tr '\n' ';' <<< "$got")"
}

snapshot_units() {
  local out d_load c_load
  d_load="$(LC_ALL=C systemctl show docker -p LoadState --value --no-pager)" || return 1
  c_load="$(LC_ALL=C systemctl show containerd -p LoadState --value --no-pager)" || return 1
  [[ -n "$d_load" && -n "$c_load" ]] || return 1
  if [[ "$d_load" == "not-found" && "$c_load" == "not-found" ]] && ! command -v docker >/dev/null 2>&1; then
    echo "NO_DOCKER_NO_CONTAINERD"
    return 0
  fi
  out="$(LC_ALL=C systemctl show docker containerd -p Id -p LoadState -p MainPID -p InvocationID -p ActiveEnterTimestampMonotonic --no-pager)" || return 1
  [[ -n "$out" ]] || return 1
  printf '%s\n' "$out"
}

snapshot_containers() {
  local d_load ids
  d_load="$(LC_ALL=C systemctl show docker -p LoadState --value --no-pager)" || return 1
  if [[ "$d_load" == "not-found" ]] && ! command -v docker >/dev/null 2>&1; then
    echo "NO_DOCKER"
    return 0
  fi
  command -v docker >/dev/null 2>&1 || return 1
  ids="$(LC_ALL=C sudo docker ps -aq --no-trunc)" || return 1
  if [[ -z "$ids" ]]; then
    echo "NO_CONTAINERS"
    return 0
  fi
  local lines=() line
  while IFS= read -r cid; do
    [[ -n "$cid" ]] || continue
    line="$(LC_ALL=C sudo docker inspect --format '{{.Id}} {{.State.Status}} {{.State.StartedAt}} {{.State.Pid}} {{.RestartCount}}' "$cid")" || return 1
    lines+=("$line")
  done <<< "$ids"
  printf '%s\n' "${lines[@]}" | LC_ALL=C sort
}

snapshot_other_packages() {
  local out
  out="$(LC_ALL=C dpkg-query -W -f='${binary:Package} ${Version} ${db:Status-Abbrev}\n')" || return 1
  [[ -n "$out" ]] || return 1
  grep -v '^age ' <<< "$out" || true
}

check_unfinished_pending() {
  local pending="$STATE_DIR/pending"
  if [[ -L "$STATE_DIR" ]]; then
    POST_APT=1
    unknown "state directory $STATE_DIR is a symlink"
  fi
  if [[ ! -e "$pending" && ! -L "$pending" ]]; then
    return 0
  fi
  POST_APT=1
  if [[ -L "$pending" || ! -d "$pending" ]]; then
    unknown "unfinished prior age attempt marker ($pending) is invalid"
  fi

  local meta b_units b_boxes b_pkgs cur_units cur_boxes cur_pkgs
  meta="$(sudo cat "$pending/meta" 2>/dev/null)" || unknown "unfinished prior age attempt exists ($pending) and cannot be read"
  b_units="$(sudo cat "$pending/before_units" 2>/dev/null)" || unknown "unfinished prior age attempt exists ($pending) and before_units cannot be read"
  b_boxes="$(sudo cat "$pending/before_boxes" 2>/dev/null)" || unknown "unfinished prior age attempt exists ($pending) and before_boxes cannot be read"
  b_pkgs="$(sudo cat "$pending/before_pkgs" 2>/dev/null)" || unknown "unfinished prior age attempt exists ($pending) and before_pkgs cannot be read"

  cur_units="$(snapshot_units)" || unknown "unfinished prior age attempt ($meta) exists and current docker/containerd state cannot be read"
  cur_boxes="$(snapshot_containers)" || unknown "unfinished prior age attempt ($meta) exists and current Docker containers cannot be read"
  cur_pkgs="$(snapshot_other_packages)" || unknown "unfinished prior age attempt ($meta) exists and current package list cannot be read"

  [[ "$b_pkgs" == "$cur_pkgs" ]] || stop "unfinished prior age attempt ($meta): another package changed"
  [[ "$b_units" == "$cur_units" ]] || stop "unfinished prior age attempt ($meta): docker or containerd restarted"
  [[ "$b_boxes" == "$cur_boxes" ]] || stop "unfinished prior age attempt ($meta): a container changed or restarted"
  stop "unfinished prior age attempt exists ($meta; no service/container/other-package drift detected — investigate before clearing $pending)"
}

record_pending_start() {
  local action="$1" target="$2" b_units="$3" b_boxes="$4" b_pkgs="$5"
  local pending="$STATE_DIR/pending"
  local stage="$STATE_DIR/pending.tmp.$$"
  local ts
  ts="$(LC_ALL=C date -u +%Y-%m-%dT%H:%M:%SZ)" || unknown "cannot read UTC timestamp"

  sudo install -d -m 755 -o root -g root "$STATE_DIR" || unknown "cannot create state directory $STATE_DIR"
  if [[ -e "$pending" || -L "$pending" ]]; then
    POST_APT=1
    unknown "pending state $pending already exists"
  fi
  sudo install -d -m 700 -o root -g root "$stage" || unknown "cannot create staging pending directory"
  printf 'action=%s target=%s started=%s\n' "$action" "$target" "$ts" | sudo tee "$stage/meta" >/dev/null || { sudo rm -rf "$stage"; unknown "cannot write pending meta"; }
  printf '%s\n' "$b_units" | sudo tee "$stage/before_units" >/dev/null || { sudo rm -rf "$stage"; unknown "cannot write pending before_units"; }
  printf '%s\n' "$b_boxes" | sudo tee "$stage/before_boxes" >/dev/null || { sudo rm -rf "$stage"; unknown "cannot write pending before_boxes"; }
  printf '%s\n' "$b_pkgs" | sudo tee "$stage/before_pkgs" >/dev/null || { sudo rm -rf "$stage"; unknown "cannot write pending before_pkgs"; }
  sudo chmod 600 "$stage/meta" "$stage/before_units" "$stage/before_boxes" "$stage/before_pkgs" || { sudo rm -rf "$stage"; unknown "cannot chmod pending files"; }
  sudo mv -T "$stage" "$pending" || { sudo rm -rf "$stage"; unknown "cannot commit pending directory $pending"; }
  POST_APT=1
}

clear_pending_success() {
  sudo rm -rf "$STATE_DIR/pending" || unknown "completed action succeeded but failed to clear $STATE_DIR/pending"
  POST_APT=0
}

run_apt_guarded() {
  local logf rc=0
  logf="$(mktemp)" || unknown "cannot create temp log"
  _CLEANUP_PATHS+=("$logf")
  if sudo env LC_ALL=C NEEDRESTART_MODE=l DEBIAN_FRONTEND=noninteractive "$@" -y >"$logf" 2>&1; then
    return 0
  else
    rc=$?
    tail -n 10 "$logf" >&2
    return "$rc"
  fi
}

check_post_apt_state() {
  local op_label="$1" apt_rc="$2" b_units="$3" b_boxes="$4" b_pkgs="$5"
  local a_units a_boxes a_pkgs
  a_units="$(snapshot_units)" || unknown "cannot read docker/containerd units after $op_label (apt_rc=$apt_rc)"
  a_boxes="$(snapshot_containers)" || unknown "cannot read Docker containers after $op_label (apt_rc=$apt_rc)"
  a_pkgs="$(snapshot_other_packages)" || unknown "cannot read package list after $op_label (apt_rc=$apt_rc)"

  [[ "$b_pkgs" == "$a_pkgs" ]] || stop "another package changed during $op_label (apt_rc=$apt_rc)"
  [[ "$b_units" == "$a_units" ]] || stop "docker or containerd restarted during $op_label (apt_rc=$apt_rc)"
  [[ "$b_boxes" == "$a_boxes" ]] || stop "a container changed or restarted during $op_label (apt_rc=$apt_rc)"
  if [[ "$apt_rc" -ne 0 ]]; then
    stop "apt-get execution failed during $op_label (exit $apt_rc; no service/container/other-package drift detected)"
  fi
}

smoke_roundtrip() {
  local tmp pub plain
  tmp="$(mktemp -d)" || unknown "cannot create temp dir"
  _CLEANUP_PATHS+=("$tmp")
  /usr/bin/age-keygen -o "$tmp/smoke.key" >/dev/null 2>&1 || stop "age-keygen failed"
  pub="$(/usr/bin/age-keygen -y "$tmp/smoke.key")" || stop "age-keygen -y failed"
  printf 'saintvision-age-smoke\n' | /usr/bin/age -r "$pub" -o "$tmp/smoke.age" || stop "age encrypt failed"
  plain="$(/usr/bin/age --decrypt --identity "$tmp/smoke.key" "$tmp/smoke.age")" || stop "age decrypt failed"
  [[ "$plain" == "saintvision-age-smoke" ]] || stop "age roundtrip mismatch"
}

find_single_offline_deb() {
  local dir="$1" expected_sha="$2"
  [[ -n "$dir" && "$dir" == /* ]] || unknown "offline bundle dir must be an absolute path"
  [[ -d "$dir" && ! -L "$dir" ]] || unknown "offline bundle dir missing or symlink"
  [[ "$expected_sha" =~ ^[0-9a-f]{64}$ ]] || unknown "expected SHA-256 must be 64 lowercase hex chars"
  local debs=()
  shopt -s nullglob
  debs=("$dir"/age_*.deb)
  shopt -u nullglob
  [[ "${#debs[@]}" -eq 1 ]] || stop "expected exactly 1 age_*.deb in bundle dir, found ${#debs[@]}"
  local deb="${debs[0]}"
  [[ -f "$deb" && ! -L "$deb" ]] || stop "offline .deb is not a regular file"
  printf '%s  %s\n' "$expected_sha" "$deb" | LC_ALL=C sha256sum -c - >/dev/null || stop "offline .deb SHA-256 mismatch"
  local pkg arch host_arch
  pkg="$(LC_ALL=C dpkg-deb -f "$deb" Package)" || unknown "cannot read Package field"
  arch="$(LC_ALL=C dpkg-deb -f "$deb" Architecture)" || unknown "cannot read Architecture field"
  host_arch="$(LC_ALL=C dpkg --print-architecture)" || unknown "cannot read host architecture"
  [[ "$pkg" == "age" ]] || stop "unexpected .deb Package=$pkg"
  [[ "$arch" == "$host_arch" ]] || stop "architecture mismatch: deb=$arch host=$host_arch"
  printf '%s' "$deb"
}

case "$act" in
  plan-online|install-online)
    check_unfinished_pending
    codename="$(os_codename)"
    policy_out="$(LC_ALL=C apt-cache policy age)" || unknown "apt-cache policy age failed"
    v="$(LC_ALL=C awk '/Candidate:/{print $2; exit}' <<< "$policy_out")"
    [[ -n "$v" && "$v" != "(none)" ]] || unknown "no candidate version for age (run sudo apt-get update and check universe)"
    check_ubuntu_signed_origin "$codename" "$v" "$policy_out"

    have="$(installed_status)"
    if [[ "$have" == "installed" ]]; then
      inst_v="$(installed_version)"
      [[ "$inst_v" == "$v" ]] || stop "installed age=$inst_v differs from expected candidate=$v"
      verify_installed_files
      echo "ALREADY_INSTALLED age=$inst_v"
      exit 0
    fi

    cmd=(apt-get install --no-remove --no-upgrade "age=$v")
    check_plan_exact "Inst age" "${cmd[@]}"
    if [[ "$act" == "plan-online" ]]; then
      echo "PLAN_ONLINE_OK codename=$codename version=$v"
      exit 0
    fi

    b_units="$(snapshot_units)" || unknown "cannot read docker/containerd units before install"
    b_boxes="$(snapshot_containers)" || unknown "cannot read Docker containers before install"
    b_pkgs="$(snapshot_other_packages)" || unknown "cannot read package list before install"

    record_pending_start "$act" "$v" "$b_units" "$b_boxes" "$b_pkgs"

    apt_rc=0
    run_apt_guarded "${cmd[@]}" || apt_rc=$?
    check_post_apt_state "age install" "$apt_rc" "$b_units" "$b_boxes" "$b_pkgs"

    verify_installed_files
    [[ "$(installed_version)" == "$v" ]] || stop "installed version mismatch after install"
    smoke_roundtrip
    clear_pending_success
    echo "AGE_INSTALL_ONLINE_OK version=$v"
    ;;

  fetch-offline)
    out_dir="${2:-}"
    [[ -n "$out_dir" && "$out_dir" == /* ]] || unknown "usage: $0 fetch-offline <absolute-new-out-dir>"
    [[ ! -e "$out_dir" && ! -L "$out_dir" ]] || stop "out-dir already exists: $out_dir"
    codename="$(os_codename)"
    check_apt_signature_policy
    sudo env LC_ALL=C apt-get update >/dev/null || unknown "sudo apt-get update failed"
    policy_out="$(LC_ALL=C apt-cache policy age)" || unknown "apt-cache policy age failed"
    v="$(LC_ALL=C awk '/Candidate:/{print $2; exit}' <<< "$policy_out")"
    [[ -n "$v" && "$v" != "(none)" ]] || unknown "no candidate version for age"
    check_ubuntu_signed_origin "$codename" "$v" "$policy_out"
    apt_sha="$(LC_ALL=C apt-cache show "age=$v" | awk '/^SHA256:/{print $2; exit}')"
    [[ "$apt_sha" =~ ^[0-9a-f]{64}$ ]] || unknown "cannot read signed APT SHA256 for age=$v"
    mkdir -p "$out_dir"
    (cd "$out_dir" && LC_ALL=C apt-get download "age=$v" >/dev/null) || stop "apt-get download failed"
    deb="$(find_single_offline_deb "$out_dir" "$apt_sha")"
    echo "AGE_FETCH_OFFLINE_OK codename=$codename version=$v file=$(basename "$deb") sha256=$apt_sha"
    ;;

  plan-offline|install-offline)
    check_unfinished_pending
    bundle_dir="${2:-}"
    expected_sha="${3:-}"
    [[ -n "$bundle_dir" && -n "$expected_sha" ]] || unknown "usage: $0 $act <absolute-bundle-dir> <expected-sha256>"
    os_codename >/dev/null
    deb="$(find_single_offline_deb "$bundle_dir" "$expected_sha")"
    deb_v="$(LC_ALL=C dpkg-deb -f "$deb" Version)" || unknown "cannot read Version from .deb"
    [[ -n "$deb_v" ]] || unknown "empty .deb Version"

    have="$(installed_status)"
    if [[ "$have" == "installed" ]]; then
      inst_v="$(installed_version)"
      [[ "$inst_v" == "$deb_v" ]] || stop "installed age=$inst_v differs from offline deb=$deb_v"
      verify_installed_files
      echo "ALREADY_INSTALLED age=$inst_v"
      exit 0
    fi

    # Do NOT pass --no-download: Ubuntu 24.04/26.04 apt-get fails with exit 100 on local .deb when --no-download is set.
    cmd=(apt-get install --no-remove --no-upgrade "$deb")
    check_plan_exact "Inst age" "${cmd[@]}"
    if [[ "$act" == "plan-offline" ]]; then
      echo "PLAN_OFFLINE_OK version=$deb_v sha256=$expected_sha"
      exit 0
    fi

    b_units="$(snapshot_units)" || unknown "cannot read docker/containerd units before install"
    b_boxes="$(snapshot_containers)" || unknown "cannot read Docker containers before install"
    b_pkgs="$(snapshot_other_packages)" || unknown "cannot read package list before install"

    record_pending_start "$act" "$deb_v" "$b_units" "$b_boxes" "$b_pkgs"

    apt_rc=0
    run_apt_guarded "${cmd[@]}" || apt_rc=$?
    check_post_apt_state "offline age install" "$apt_rc" "$b_units" "$b_boxes" "$b_pkgs"

    verify_installed_files
    [[ "$(installed_version)" == "$deb_v" ]] || stop "installed version mismatch after offline install"
    smoke_roundtrip
    clear_pending_success
    echo "AGE_INSTALL_OFFLINE_OK version=$deb_v"
    ;;

  verify)
    check_unfinished_pending
    verify_installed_files
    smoke_roundtrip
    ver="$(/usr/bin/age --version)"
    kver="$(/usr/bin/age-keygen --version)"
    echo "AGE_VERIFY_OK dpkg=$(installed_version) age=$ver keygen=$kver"
    ;;

  remove)
    check_unfinished_pending
    have="$(installed_status)"
    if [[ -z "$have" || "$have" == "not-installed" || "$have" == "config-files" ]]; then
      if [[ -e /usr/bin/age || -e /usr/bin/age-keygen ]]; then
        stop "dpkg says not installed ($have) but /usr/bin/age* still exists"
      fi
      echo "ALREADY_REMOVED"
      exit 0
    fi

    cmd=(apt-get remove --purge age)
    check_plan_exact "Purg age" "${cmd[@]}"

    b_units="$(snapshot_units)" || unknown "cannot read docker/containerd units before remove"
    b_boxes="$(snapshot_containers)" || unknown "cannot read Docker containers before remove"
    b_pkgs="$(snapshot_other_packages)" || unknown "cannot read package list before remove"

    record_pending_start "$act" "$(installed_version)" "$b_units" "$b_boxes" "$b_pkgs"

    apt_rc=0
    run_apt_guarded "${cmd[@]}" || apt_rc=$?
    check_post_apt_state "age remove" "$apt_rc" "$b_units" "$b_boxes" "$b_pkgs"

    if [[ -e /usr/bin/age || -e /usr/bin/age-keygen ]]; then
      stop "/usr/bin/age or /usr/bin/age-keygen still exists after purge"
    fi
    have_after="$(installed_status)"
    case "$have_after" in
      ""|not-installed) ;;
      *) stop "age still present in dpkg status=$have_after" ;;
    esac
    clear_pending_success
    echo "AGE_REMOVE_OK"
    ;;

  *)
    unknown "unknown action: $act"
    ;;
esac
