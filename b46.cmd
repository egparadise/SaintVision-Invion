# 각 값은 독립 승인서에서 가져온다. 검증 대상에서 즉석 계산한 값은 사용하지 않는다.
$review = @{ ApprovedWrapperSHA256=$wrapperHash; ApprovedDatabaseSHA256=$candidateDbHash
             SiteSHA256=$approvedSiteHash; ReleaseApprovalSHA256=$releaseApprovalHash; VerifierPython=$pythonPath
             VerifierPythonSHA256=$pythonHash }
.\service.ps1 VerifyRestore @review
.\service.ps1 StartIsolated @review
# PC3의 현재 쓰기 차단, 포트와 PID, 양쪽 기동 차단 정책을 재확인한 승인 창 안에서만 실행
.\service.ps1 Publish @review -ApprovedGatewayConfigSHA256 $approvedConfigHash
