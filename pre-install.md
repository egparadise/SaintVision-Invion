### NB-222a (Linux 노드 PC `root`. 설치 전 점검. 그 PC에 설치하기 바로 전마다. 터미널: `NB-T0`)

읽기만 한다. 설치와 마감 사이에 그 PC가 스스로 꺼지거나 다시 시작하면 그 노드를 잃을 수 있어서 먼저 본다. `HOURS`에는 첫 갱신이면 `4`, 둘째부터는 `6`을 적는다.

```bash
( start || exit
HOURS='<4 또는 6>'
[ "$(id -u)" = 0 ] && [[ $HOURS =~ ^[46]$ ]] || { echo '중단: root 셸에서 HOURS를 고쳐 다시 붙입니다' >&2; exit 2; }
BAD=0; bad() { BAD=$((BAD+1)); printf '위험: %s\n  할 일: %s\n' "$1" "$2"; }
LOGIND="$(busctl get-property org.freedesktop.login1 /org/freedesktop/login1 org.freedesktop.login1.Manager ScheduledShutdown IdleAction LidClosed OnExternalPower)" || { echo '중단: 전원 상태를 읽지 못했습니다' >&2; exit 2; }
mapfile -t L <<<"$LOGIND"; [ ${#L[@]} = 4 ] || { echo '중단: 전원 상태를 읽지 못했습니다' >&2; exit 2; }
[[ ${L[0]} = '(st) "" '* ]] || bad '예약된 종료나 재시작이 있습니다' 'sudo shutdown -c 로 취소합니다'
[ "${L[1]}" = 's "ignore"' ] || bad '오래 쓰지 않으면 꺼지거나 잠들게 돼 있습니다' '/etc/systemd/logind.conf 의 IdleAction 을 ignore 로 바꿉니다'
[ "${L[2]}" = 'b false' ] || bad '노트북 뚜껑이 닫혀 있습니다' '뚜껑을 엽니다. 마감할 때까지 닫지 않습니다'
[ "${L[3]}" = 'b true' ] || bad '전원이 연결돼 있지 않습니다' '전원 어댑터를 꽂습니다'
if [ "$(systemctl is-active display-manager.service || true)" = active ] && [ "$(systemctl is-enabled suspend.target || true)" != masked ]; then bad '화면이 있는 PC라 자동 절전이 될 수 있습니다' 'sudo systemctl mask sleep.target suspend.target hibernate.target. 갱신이 끝나면 mask를 unmask로 바꿔 되돌립니다'; fi
CONF="$(apt-config dump)"; on() { ! grep -qiE "^$1 \"(0|no|false|off|)\";" <<<"$CONF" && grep -q "^$1 " <<<"$CONF"; }
if on 'Unattended-Upgrade::Automatic-Reboot' && [ -e /run/reboot-required ]; then bad '업데이트 뒤 자동 재시작이 기다리고 있습니다' '지금 다시 시작해 끝낸 뒤 이 점검부터 다시 합니다. 이미 이 PC에 설치했으면 다시 시작하지 말고 알립니다'; fi
NOW="$(date +%s)"
for t in apt-daily.timer apt-daily-upgrade.timer; do
  if [ "$(systemctl is-active "$t" || true)" = active ]; then
    AT="$(systemctl show -P NextElapseUSecRealtime "$t")"; S="$(date -d "$AT" +%s 2>/dev/null || echo 0)"
    [ "$S" -gt $((NOW+HOURS*3600)) ] || bad "자동 업데이트($t)가 ${HOURS}시간 안에 돕니다: ${AT:-알 수 없음}" "sudo systemctl stop $t. 갱신이 끝나면 stop을 start로 바꿔 되돌립니다"
  fi; done
if pgrep -x 'apt|apt-get|dpkg|unattended-upgr|snap-confine' >/dev/null; then bad '지금 설치나 업데이트가 돌고 있습니다' '끝날 때까지 기다립니다. 끄지 않습니다'; fi
PLAN="$(grep -rhsE '^[^#]*(/|[[:space:]])(reboot|shutdown|poweroff|halt)([[:space:]]|$)' /etc/crontab /etc/cron.d /var/spool/cron/crontabs || true)"
[ -z "$PLAN" ] || bad "예약 작업에 종료나 재시작이 있습니다: ${PLAN:0:160}" '그 시각이 갱신 중인지 봅니다. 갱신 중이면 시각을 옮깁니다'
[ $BAD = 0 ] || { echo "INSTALL_NOT_SAFE $BAD"; exit 3; }
echo "INSTALL_WINDOW_OK $(hostname) ${HOURS}시간"
)
```

**정답**: `INSTALL_WINDOW_OK`. `INSTALL_NOT_SAFE`가 나오면 그 PC와 남은 PC의 설치를 시작하지 않는다. 적힌 일을 사용자가 직접 하고 같은 블록을 다시 붙인다. 이 블록은 설정을 바꾸지 않는다. 정전, 사람이 직접 끄는 것, 다른 관리 도구가 하는 재시작은 알아내지 못한다.

### NB-222b (PC5 PowerShell. 설치 전 점검. PC5 노드에 설치하기 바로 전마다)

읽기만 한다. 관리자 창이 아니어도 된다.

```powershell
& {
$ErrorActionPreference = 'Stop'
$hours = '<첫 갱신이면 4, 둘째부터는 6>'
if ($hours -cnotmatch '^[46]$') { throw '중단: 시간을 확인하세요' }
$until = [DateTime]::UtcNow.AddHours([int]$hours)
$bad = New-Object System.Collections.Generic.List[string]
foreach ($k in 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\WindowsUpdate\Auto Update\RebootRequired', 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Component Based Servicing\RebootPending') {
  if (Test-Path -LiteralPath $k) { $bad.Add('업데이트 뒤 재시작이 기다리고 있습니다. 할 일: 이 PC에 아직 설치하지 않았으면 지금 다시 시작하고 이 점검부터 다시 합니다. 이미 설치했으면 다시 시작하지 말고 알립니다'); break }
}
$ux = Get-ItemProperty -LiteralPath 'HKLM:\SOFTWARE\Microsoft\WindowsUpdate\UX\Settings'
$end = [DateTime]::MinValue
if ($ux.PSObject.Properties['PauseUpdatesExpiryTime']) { [void][DateTime]::TryParse([string]$ux.PauseUpdatesExpiryTime, [Globalization.CultureInfo]::InvariantCulture, ([Globalization.DateTimeStyles]::AssumeUniversal -bor [Globalization.DateTimeStyles]::AdjustToUniversal), [ref]$end) }
if ($end -le $until) { $bad.Add('Windows 업데이트가 멈춰 있지 않습니다. 할 일: 설정 > Windows 업데이트 > 업데이트 일시 중지를 1주로 합니다. 갱신이 끝나면 다시 시작을 누릅니다') }
foreach ($w in @('STANDBYIDLE', '절전'), @('HIBERNATEIDLE', '최대 절전')) {
  $out = & powercfg.exe /qh SCHEME_CURRENT SUB_SLEEP $w[0]
  $hex = @([regex]::Matches(($out -join "`n"), '0x[0-9a-fA-F]{8}') | ForEach-Object { [Convert]::ToUInt32($_.Value, 16) })
  if ($LASTEXITCODE -or $hex.Count -lt 2) { throw ('중단: ' + $w[1] + ' 설정을 읽지 못했습니다') }
  if ($hex[$hex.Count - 2] -ne 0) { $bad.Add('전원을 꽂아도 ' + $w[1] + '에 들어갑니다. 할 일: 제어판 > 전원 옵션 > 고급 전원 설정의 절전에서 ' + $w[1] + '을 안 함으로 바꿉니다') }
}
Add-Type -AssemblyName System.Windows.Forms
if ([Windows.Forms.SystemInformation]::PowerStatus.PowerLineStatus -ne 'Online') { $bad.Add('전원이 연결돼 있지 않습니다. 할 일: 전원 어댑터를 꽂고, 마감할 때까지 뚜껑을 닫지 않습니다') }
if ($bad.Count) { $bad | ForEach-Object { '위험: ' + $_ }; throw ('INSTALL_NOT_SAFE ' + $bad.Count) }
"INSTALL_WINDOW_OK PC5 $($hours)시간"
}
```

**정답**: `INSTALL_WINDOW_OK PC5`. 로그아웃하거나 Docker Desktop을 끄거나 업데이트해도 PC5 노드가 멈춘다. 갱신이 끝날 때까지 하지 않는다.

### NB-223 (PC5 PowerShell. 설치 직전의 시간 확인)

`NB-174`의 `round`가 `ROUND READY`를 낸 뒤 10분 안에 설치를 마쳐야 한다. **노드마다 설치 바로 전에 `round`를 새로 하고, `ROUND READY`를 본 지 3분이 넘었으면 시작하지 않고 `round`부터 다시 한다.** 다시 하면 이미 기록된 노드도 함께 다시 검사받는다. 겹침 시간은 `NB-179`로 본다. 한 대를 이탈시켜 마감까지 가려면 승인 대기 10분을 포함해 시간이 더 든다. 남은 겹침이 1시간보다 적으면 새 노드의 설치를 시작하지 않고 알린다.
