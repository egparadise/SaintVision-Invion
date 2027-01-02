& {
$ErrorActionPreference = 'Stop'
$who = '<본인 이름>'
$login = '<로그인이 됐습니까: 예, 아니요, 못 봄 중 하나>'
$nodes = '<다섯 노드가 모두 켜짐으로 보였습니까: 예, 아니요, 못 봄 중 하나>'
$logout = '<로그아웃한 뒤 로그인 화면으로 돌아왔습니까: 예, 아니요, 못 봄 중 하나>'
if (($who + $login + $nodes + $logout) -match '[<>"]' -or !$who.Trim()) { throw '중단: 채우지 않은 값이 있습니다' }
foreach ($v in $login, $nodes, $logout) { if ($v -cnotin '예', '아니요', '못 봄') { throw '중단: 예, 아니요, 못 봄 중 하나로 적습니다' } }
Set-Clipboard -Value (@('사람이 눈으로 본 기록. 인수 항목 14번의 통과가 아니다.', "적은 사람: $who", "적은 시각(UTC): $([DateTime]::UtcNow.ToString('yyyy-MM-ddTHH:mm:ssZ'))", '화면 주소: https://127.0.0.1:18443', '후보: 825de23c349467ee959921bf426ded0194bdb7a8', "로그인: $login", "다섯 노드: $nodes", "로그아웃: $logout") -join "`n")
Get-Clipboard -Raw
'EYE_CHECK_COPIED'
}
