& {
$ErrorActionPreference='Stop'
Set-StrictMode -Version 2
$step='<look 또는 back>'
$line='<look이면 none, back이면 아침에 적은 마지막 줄 전체>'
$node='<none 또는 6장 back 때 이미 만든 node5의 노드 ID>'
if ($step -cnotin 'look','back' -or ($step -ceq 'look' -and ($line -cne 'none' -or $node -cne 'none'))) { throw '중단: look에는 두 칸 모두 none을 적습니다' }
if ($node -cne 'none' -and $node -cnotmatch '\Anod_[0-9A-HJKMNP-TV-Z]{26}\z') { throw '중단: 노드 번호를 확인합니다' }
$want=@()
if ($step -ceq 'back' -and $line -cne 'PC5_OTHERS_NONE') {
  if ($line -cnotmatch '\APC5_BEFORE( [0-9a-f]{64}:[A-Za-z0-9][A-Za-z0-9_.-]*)+\z') { throw '중단: 아침의 마지막 줄을 그대로 적습니다' }
  $want=@($line.Split(' ') | Select-Object -Skip 1)
  if (@($want | ForEach-Object { $_.Split(':')[0] } | Sort-Object -Unique).Count -ne $want.Count) { throw '중단: 번호가 중복됩니다' }
}
$docker=Join-Path $env:ProgramFiles 'Docker\Docker\resources\bin\docker.exe'
function Read-PC5Engine {
  $rows=& $docker '--host=npipe:////./pipe/dockerDesktopLinuxEngine' @args
  if ($LASTEXITCODE -ne 0) { throw '중단: Docker Desktop을 읽지 못했습니다' }
  $rows
}
function Read-PC5List {
  $ids=@(Read-PC5Engine ps -q --no-trunc | Sort-Object)
  if (@($ids | Where-Object { $_ -cnotmatch '\A[0-9a-f]{64}\z' }).Count -or @($ids | Sort-Object -Unique).Count -ne $ids.Count) { throw '중단: 컨테이너 번호가 올바르지 않습니다' }
  $ids
}
$ids=@(Read-PC5List)
$rows=@()
$own=0
foreach ($id in $ids) {
  $json=Read-PC5Engine inspect $id | Out-String
  $objects=@(($json | ConvertFrom-Json))
  if ($objects.Count -ne 1) { throw '중단: 한 컨테이너씩 읽지 못했습니다' }
  $r=$objects[0]
  if ($r.Id -cne $id -or $r.Name -cnotmatch '\A/[A-Za-z0-9][A-Za-z0-9_.-]*\z' -or !$r.Path) { throw '중단: 컨테이너 정보가 바뀌었습니다' }
  $s=$r.State
  if ($s.Status -cne 'running' -or $s.Running -isnot [bool] -or !$s.Running -or $s.Paused -isnot [bool] -or $s.Paused -or $s.Restarting -isnot [bool] -or $s.Restarting) { throw '중단: 정상 실행 중이 아닙니다. 멈추거나 켜지 말고 알립니다' }
  if (($r.Path -split '[/\\]')[-1] -ieq 'inv-node') {
    $own++
    if ($step -cne 'back' -or $node -ceq 'none' -or @($r.Args) -cnotcontains $node -or $own -gt 1) { throw '중단: 노드 프로그램이 켜져 있습니다. 아무것도 멈추지 말고 알립니다' }
    continue
  }
  $rows+=($id+':'+$r.Name.Substring(1))
}
if ((@(Read-PC5List) -join ' ') -cne ($ids -join ' ')) { throw '중단: 확인하는 사이 목록이 바뀌었습니다' }
if ($step -ceq 'look') {
  if ($ids.Count -eq 0) { 'PC5_OTHERS_NONE' } else { 'PC5_BEFORE '+($rows -join ' ') }
  return
}
if (($rows -join ' ') -cne ($want -join ' ')) { throw '중단: 아침의 번호와 이름이 일치하지 않습니다. 다른 것을 켜거나 끄지 말고 알립니다' }
'PC5_OTHERS_BACK '+$rows.Count
}
