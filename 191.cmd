# PC5 관리자 PowerShell. 검토된 최종 B와 비공개 네트워크, 두 서비스가 없는 최초 설치에서만 Install.
$ErrorActionPreference='Stop'
.\service.ps1 -Action Install -ApprovedWrapperSHA256 $WrapperHash -ApprovedDatabaseSHA256 $CandidateHash
$check=@{ApprovedWrapperSHA256=$WrapperHash;ApprovedDatabaseSHA256=$CandidateHash;ReleaseApprovalSHA256=$ApprovalHash;VerifierPython=$Python;VerifierPythonSHA256=$PythonHash;SiteSHA256=$SiteHash}
.\service.ps1 -Action VerifyRestore @check
.\service.ps1 -Action StartIsolated @check
# 여기서 격리 시작 증거, 방화벽 차단, 독립 grant를 확인한 뒤에만 Publish.
.\service.ps1 -Action Publish -ApprovedWrapperSHA256 $WrapperHash -ApprovedDatabaseSHA256 $CandidateHash -ApprovedGatewayConfigSHA256 $FreezeHash -ReleaseApprovalSHA256 $ApprovalHash -VerifierPython $Python -VerifierPythonSHA256 $PythonHash -SiteSHA256 $SiteHash
