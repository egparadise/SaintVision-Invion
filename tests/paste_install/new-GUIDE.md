3. 관리자가 아닌 보통 PowerShell 창을 새로 **하나만** 열고 확인합니다.

```powershell
$F = '<Test-AgentsStopped.ps1의 경로>'; if ((Get-FileHash -LiteralPath $F).Hash -ne '<승인 해시>') { throw '중단: 승인된 파일이 아닙니다' }; powershell.exe -NoProfile -ExecutionPolicy Bypass -File $F
```

| 마지막 줄 | 할 일 |
