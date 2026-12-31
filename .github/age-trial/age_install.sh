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
# Exit codes: 0=PASS, 1=STOP (mismatch/plan violation/restart/verify failure), 2=UNKNOWN (unreadable/env/usage)
set -euo pipefail
export LC_ALL=C
umask 077

stop() { echo "STOP: $*" >&2; exit 1; }
unknown() { echo "UNKNOWN: $*" >&2; exit 2; }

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

check_official_ubuntu_origin() {
  local codename="$1" candidate="$2" policy_out="$3"
  local origin_lines
  origin_lines="$(LC_ALL=C awk -v ver="$candidate" '
    $1 == "***" && $2 == ver { in_blk = 1; next }
    $1 == ver && $2 ~ /^[0-9]+$/ { in_blk = 1; next }
    in_blk && $1 ~ /^[0-9]+$/ { print; next }
    in_blk { exit }
  ' <<< "$policy_out")"
  [[ -n "$origin_lines" ]] || unknown "cannot read APT origin for age=$candidate"
  local allowed_host_re='([a-z0-9-]+\.)?(archive|security)\.ubuntu\.com'
  if [[ -n "${AGE_ALLOWED_MIRROR_HOST:-}" ]]; then
    [[ "$AGE_ALLOWED_MIRROR_HOST" =~ ^[a-z0-9.-]+$ ]] || unknown "invalid AGE_ALLOWED_MIRROR_HOST"
    local esc="${AGE_ALLOWED_MIRROR_HOST//./\\.}"
    allowed_host_re="(${allowed_host_re}|${esc})"
  fi
  local official_count=0 line
  while IFS= read -r line; do
    [[ -n "$line" ]] || continue
    if grep -Eq '^[[:space:]]*[0-9]+[[:space:]]+/var/lib/dpkg/status([[:space:]]|$)' <<< "$line"; then
      continue
    fi
    if grep -Eq "https?://${allowed_host_re}/ubuntu[[:space:]]+${codename}(-(updates|security))?/universe[[:space:]]" <<< "$line"; then
      official_count=$((official_count + 1))
    else
      stop "non-official APT origin for age=$candidate: $line"
    fi
  done <<< "$origin_lines"
  [[ "$official_count" -ge 1 ]] || stop "no official Ubuntu universe origin for age=$candidate"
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

run_apt_guarded() {
  local logf
  logf="$(mktemp)" || unknown "cannot create temp log"
  _CLEANUP_PATHS+=("$logf")
  if ! sudo env LC_ALL=C NEEDRESTART_MODE=l DEBIAN_FRONTEND=noninteractive "$@" -y >"$logf" 2>&1; then
    tail -n 10 "$logf" >&2
    stop "apt-get execution failed"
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
    codename="$(os_codename)"
    policy_out="$(LC_ALL=C apt-cache policy age)" || unknown "apt-cache policy age failed"
    v="$(LC_ALL=C awk '/Candidate:/{print $2; exit}' <<< "$policy_out")"
    [[ -n "$v" && "$v" != "(none)" ]] || unknown "no candidate version for age (run sudo apt-get update and check universe)"
    check_official_ubuntu_origin "$codename" "$v" "$policy_out"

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

    run_apt_guarded "${cmd[@]}"

    a_units="$(snapshot_units)" || unknown "cannot read docker/containerd units after install"
    a_boxes="$(snapshot_containers)" || unknown "cannot read Docker containers after install"
    a_pkgs="$(snapshot_other_packages)" || unknown "cannot read package list after install"

    [[ "$b_pkgs" == "$a_pkgs" ]] || stop "another package changed during age install"
    [[ "$b_units" == "$a_units" ]] || stop "docker or containerd restarted during age install — DO NOT RE-RUN, REPORT IMMEDIATELY"
    [[ "$b_boxes" == "$a_boxes" ]] || stop "a container changed or restarted during age install — DO NOT RE-RUN, REPORT IMMEDIATELY"

    verify_installed_files
    [[ "$(installed_version)" == "$v" ]] || stop "installed version mismatch after install"
    smoke_roundtrip
    echo "AGE_INSTALL_ONLINE_OK version=$v"
    ;;

  fetch-offline)
    out_dir="${2:-}"
    [[ -n "$out_dir" && "$out_dir" == /* ]] || unknown "usage: $0 fetch-offline <absolute-new-out-dir>"
    [[ ! -e "$out_dir" && ! -L "$out_dir" ]] || stop "out-dir already exists: $out_dir"
    codename="$(os_codename)"
    sudo env LC_ALL=C apt-get update >/dev/null || unknown "sudo apt-get update failed"
    policy_out="$(LC_ALL=C apt-cache policy age)" || unknown "apt-cache policy age failed"
    v="$(LC_ALL=C awk '/Candidate:/{print $2; exit}' <<< "$policy_out")"
    [[ -n "$v" && "$v" != "(none)" ]] || unknown "no candidate version for age"
    check_official_ubuntu_origin "$codename" "$v" "$policy_out"
    apt_sha="$(LC_ALL=C apt-cache show "age=$v" | awk '/^SHA256:/{print $2; exit}')"
    [[ "$apt_sha" =~ ^[0-9a-f]{64}$ ]] || unknown "cannot read signed APT SHA256 for age=$v"
    mkdir -p "$out_dir"
    (cd "$out_dir" && LC_ALL=C apt-get download "age=$v" >/dev/null) || stop "apt-get download failed"
    deb="$(find_single_offline_deb "$out_dir" "$apt_sha")"
    echo "AGE_FETCH_OFFLINE_OK codename=$codename version=$v file=$(basename "$deb") sha256=$apt_sha"
    ;;

  plan-offline|install-offline)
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

    run_apt_guarded "${cmd[@]}"

    a_units="$(snapshot_units)" || unknown "cannot read docker/containerd units after install"
    a_boxes="$(snapshot_containers)" || unknown "cannot read Docker containers after install"
    a_pkgs="$(snapshot_other_packages)" || unknown "cannot read package list after install"

    [[ "$b_pkgs" == "$a_pkgs" ]] || stop "another package changed during offline age install"
    [[ "$b_units" == "$a_units" ]] || stop "docker or containerd restarted during offline age install — DO NOT RE-RUN, REPORT IMMEDIATELY"
    [[ "$b_boxes" == "$a_boxes" ]] || stop "a container changed or restarted during offline age install — DO NOT RE-RUN, REPORT IMMEDIATELY"

    verify_installed_files
    [[ "$(installed_version)" == "$deb_v" ]] || stop "installed version mismatch after offline install"
    smoke_roundtrip
    echo "AGE_INSTALL_OFFLINE_OK version=$deb_v"
    ;;

  verify)
    verify_installed_files
    smoke_roundtrip
    ver="$(/usr/bin/age --version)"
    kver="$(/usr/bin/age-keygen --version)"
    echo "AGE_VERIFY_OK dpkg=$(installed_version) age=$ver keygen=$kver"
    ;;

  remove)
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

    run_apt_guarded "${cmd[@]}"

    a_units="$(snapshot_units)" || unknown "cannot read docker/containerd units after remove"
    a_boxes="$(snapshot_containers)" || unknown "cannot read Docker containers after remove"
    a_pkgs="$(snapshot_other_packages)" || unknown "cannot read package list after remove"

    [[ "$b_pkgs" == "$a_pkgs" ]] || stop "another package changed during age remove"
    [[ "$b_units" == "$a_units" ]] || stop "docker or containerd restarted during age remove — DO NOT RE-RUN, REPORT IMMEDIATELY"
    [[ "$b_boxes" == "$a_boxes" ]] || stop "a container changed or restarted during age remove — DO NOT RE-RUN, REPORT IMMEDIATELY"

    if [[ -e /usr/bin/age || -e /usr/bin/age-keygen ]]; then
      stop "/usr/bin/age or /usr/bin/age-keygen still exists after purge"
    fi
    have_after="$(installed_status)"
    case "$have_after" in
      ""|not-installed) ;;
      *) stop "age still present in dpkg status=$have_after" ;;
    esac
    echo "AGE_REMOVE_OK"
    ;;

  *)
    unknown "unknown action: $act"
    ;;
esac
