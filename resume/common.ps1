$ErrorActionPreference='Stop'
$Pins=@{
 '174'='bbb64c07c01ab4cd5d06846c4093c7437548e2369970ffbb9ba4a4b75bc9f20a'
 '261'='c784795a0c3af20efaf3077789805dd0f9f110beafa25d2d5d732ba37065fb29'
 '173'='60d04376fe2d44ea1e46765f8a18aedf4bdce9ceb98af92676175146c63d953e'
 '235a'='c43a1f05d28b0453c00216b8e737ac1eace04de52ef7e38c1792ebe446213b9d'
 '142b'='5c2a32b5f250a609bfff97f6f4840749004e324b4ae96bd4e3d0b0c165182da1'
 '258b'='7c9f15afe44d8a4e4e6254fa27f29714a4cbfe48fc4f096e2f4346aeb630cb95'
}
function Get-Hex([byte[]]$data) {
 $h=[Security.Cryptography.SHA256]::Create()
 try {return [BitConverter]::ToString($h.ComputeHash($data)).Replace('-','').ToLowerInvariant()} finally {$h.Dispose()}
}
function Assert-StopText([string]$lines) {
 $parts=$lines.Split([char]10)
 if ($parts[0] -cnotmatch '\ASVSTOP1 ([1-9][0-9]{1,4}) ([0-9a-f]{64})\z'){throw '헤더 오류'}
 $long=[int]$Matches[1];$sum=$Matches[2]
 if ($parts.Count -ne (1+[Math]::Ceiling($long/64))){throw '줄 수 오류'}
 for ($i=1;$i -lt $parts.Count;$i++){
  if($parts[$i].Length -ne [Math]::Min(64,$long-64*($i-1)) -or $parts[$i] -cnotmatch '\A[A-Za-z0-9+/=]+\z'){throw '자료 줄 오류'}
 }
 $body=-join $parts[1..($parts.Count-1)]
 if ((Get-Hex ([Text.Encoding]::ASCII.GetBytes($body))) -cne $sum -or [Convert]::ToBase64String([Convert]::FromBase64String($body)) -cne $body){throw '전달 지문 오류'}
}
function Get-Body([string]$id,[hashtable]$fields) {
 if(!$Pins.ContainsKey($id)){throw '미등록'}
 $raw=[IO.File]::ReadAllBytes("$PSScriptRoot\blocks\$id.txt")
 if((Get-Hex $raw) -cne $Pins[$id]){throw '원문 오류'}
 $original=[Text.UTF8Encoding]::new($false,$true).GetString($raw)
 $filled=$original
 $seen=@{}
 $edits=@()
 $slots=[regex]::Matches($original,'(?m)^\$(\w+) = (?:''|@''\n)(<[^<>\n]+>)')
 if($slots.Count -ne $fields.Count){throw '칸 수 오류'}
 foreach($m in $slots){
  $name=$m.Groups[1].Value;$tag=$m.Groups[2]
  if(!$fields.ContainsKey($name) -or $seen.ContainsKey($name) -or $fields[$name] -isnot [string]){throw '등록 오류'}
  $seen[$name]=$true;$v=$fields[$name]
  if($name -ceq 'lines' -and $id -ceq '258b'){Assert-StopText $v}
  else {
   $pattern=switch -Regex ($name) {
    '^(python|copy|repo|tool)$' {'[A-Za-z]:\\[A-Za-z0-9가-힣_. -]+(?:\\[A-Za-z0-9가-힣_. -]+)*'}
    '^(tenant|epoch)$' {'[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12}'}
    '^node$' {'nod_[0-9A-HJKMNP-TV-Z]{26}'}
    '^slot$' {'node[1-5]'}
    '^step$' {'look|first|boot-node[1-4]|finalize'}
    '^grant$' {'relay'}
    '^line$' {'none'}
    '^(nonce|without)$' {'-'}
    '^batch$' {'-|[a-f0-9]{64}'}
    '^(want|sha|container|request)$' {'[a-f0-9]{64}'}
    default {throw '형식 미등록'}
   }
   if ($v.Length -gt 256 -or $v -cnotmatch ("\A(?:"+$pattern+")\z") -or $v.Contains('..')){throw "칸 형식 오류 $name"}
  }
  $edits+=@{i=$tag.Index;l=$tag.Length;old=$tag.Value;v=$v}
 }
 for($k=$edits.Count-1;$k -ge 0;$k--){$e=$edits[$k];$filled=$filled.Remove($e.i,$e.l).Insert($e.i,$e.v)}
 $undo=$filled
 foreach($e in $edits){$undo=$undo.Remove($e.i,$e.v.Length).Insert($e.i,$e.old)}
 if($filled -cmatch '<[^<>\n]+>' -or (Get-Hex ([Text.Encoding]::UTF8.GetBytes($undo))) -cne $Pins[$id]){throw '원복 오류'}
 return $filled
}
