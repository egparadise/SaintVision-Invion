$ErrorActionPreference='Stop'
.\service.ps1 -Action Publish -ApprovedWrapperSHA256 $WrapperHash -ApprovedDatabaseSHA256 $CandidateHash -ApprovedGatewayConfigSHA256 $FreezeHash -ReleaseApprovalSHA256 $ApprovalHash -VerifierPython $Python -VerifierPythonSHA256 $PythonHash -SiteSHA256 $SiteHash
