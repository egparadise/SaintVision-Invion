$ErrorActionPreference='Stop'
$check=@{ApprovedWrapperSHA256=$WrapperHash;ApprovedDatabaseSHA256=$CandidateHash;ReleaseApprovalSHA256=$ApprovalHash;VerifierPython=$Python;VerifierPythonSHA256=$PythonHash;SiteSHA256=$SiteHash}
.\service.ps1 -Action VerifyRestore @check
.\service.ps1 -Action StartIsolated @check
