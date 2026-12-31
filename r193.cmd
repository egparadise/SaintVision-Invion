$ErrorActionPreference='Stop'
.\service.ps1 -Action Install -ApprovedWrapperSHA256 $WrapperHash -ApprovedDatabaseSHA256 $CandidateHash
