$discovery=Invoke-RestMethod -Uri $ApprovedDiscoveryUri -TimeoutSec 10 -ErrorAction Stop
if ($discovery.issuer -cne $ApprovedIssuer) { throw 'Issuer mismatch' }
