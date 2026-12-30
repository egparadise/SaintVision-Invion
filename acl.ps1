function Set-PrivateTree([string]$Path, [string]$ServiceSid, [string]$Access, [switch]$VerifyOnly) {
    $admin = 'S-1-5-32-544'
    $expected = @{}
    $expected[$admin] = 'FullControl'
    $expected['S-1-5-18'] = 'FullControl'
    $expected[$ServiceSid] = $Access
    function Protect-Item($item) {
        if ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) { throw "Unexpected link at $($item.FullName)" }
        $acl = Get-Acl -LiteralPath $item.FullName
        $inherit = if ($item.PSIsContainer) { "ContainerInherit, ObjectInherit" } else { "None" }
        if (!$VerifyOnly) {
            $acl.SetAccessRuleProtection($true,$false)
            foreach ($ace in @($acl.Access)) { [void]$acl.RemoveAccessRuleSpecific($ace) }
            $acl.SetOwner([Security.Principal.SecurityIdentifier]$admin)
            foreach ($sid in $expected.Keys) {
                $rule = [Security.AccessControl.FileSystemAccessRule]::new(
                    [Security.Principal.SecurityIdentifier]$sid,$expected[$sid],$inherit,'None','Allow')
                $acl.AddAccessRule($rule)
            }
            $item.SetAccessControl($acl)
        }
        $actual = Get-Acl -LiteralPath $item.FullName
        $rules = $actual.GetAccessRules($true,$true,[Security.Principal.SecurityIdentifier])
        if (!$actual.AreAccessRulesProtected -or $rules.Count -ne 3 -or
            $actual.GetOwner([Security.Principal.SecurityIdentifier]).Value -ne $admin) { throw "ACL verification failed at $($item.FullName)" }
        foreach ($sid in $expected.Keys) {
            $entry = @($rules | Where-Object { $_.IdentityReference.Value -eq $sid })
            $wanted = [Security.AccessControl.FileSystemAccessRule]::new([Security.Principal.SecurityIdentifier]$sid,$expected[$sid],$inherit,'None','Allow')
            if ($entry.Count -ne 1 -or $entry[0].AccessControlType -ne 'Allow' -or $entry[0].IsInherited -or
                $entry[0].FileSystemRights -ne $wanted.FileSystemRights -or $entry[0].InheritanceFlags -ne $wanted.InheritanceFlags -or
                $entry[0].PropagationFlags -ne 'None') { throw "Unexpected ACL at $($item.FullName)" }
        }
        if ($item.PSIsContainer) {
            foreach ($child in (Get-ChildItem -LiteralPath $item.FullName -Force -ErrorAction Stop)) { Protect-Item $child }
        }
    }
    Protect-Item (Get-Item -LiteralPath $Path -Force -ErrorAction Stop)
}

function Test-PrivateTls([string]$Path, [string]$ServiceSid) {
    foreach ($file in 'server-key.pem','fullchain.pem') {
        if (!(Test-Path -LiteralPath (Join-Path $Path $file) -PathType Leaf)) {throw 'TLS file missing'}
    }
    Set-PrivateTree $Path $ServiceSid 'ReadAndExecute' -VerifyOnly
}
