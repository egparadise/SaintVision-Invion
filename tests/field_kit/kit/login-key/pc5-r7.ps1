param([Parameter(Mandatory=$true)][ValidateSet('create','fixture','backup')][string]$Mode)
$ErrorActionPreference='Stop'
$parent=[Environment]::GetFolderPath('LocalApplicationData')
$root=Join-Path $parent 'SV-Cold-R7'
$bash='C:\Program Files\Git\bin\bash.exe'
if ($parent -notmatch '^C:\\Users\\[^\\]+\\AppData\\Local$' -or (Get-Volume -DriveLetter C).FileSystem -ne 'NTFS'){throw 'Local NTFS required'}
function Check-Directory([string]$Path) {
  for ($p=Get-Item -LiteralPath $Path; $null -ne $p; $p=$p.Parent) {
    if ($p.Attributes -band [IO.FileAttributes]::ReparsePoint){throw 'Redirected directory'}
  }
}
Check-Directory $parent
$sid=[Security.Principal.WindowsIdentity]::GetCurrent().User
if ($Mode -ne 'create'){Check-Directory (Join-Path $parent 'SV-Cipher-R7')}
if ($Mode -eq 'create') {
  $null=New-Item -ItemType Directory -Path $root
  $acl=New-Object Security.AccessControl.DirectorySecurity
  $acl.SetOwner($sid)
  $acl.SetAccessRuleProtection($true,$false)
  $acl.AddAccessRule([Security.AccessControl.FileSystemAccessRule]::new($sid,'FullControl','ContainerInherit,ObjectInherit','None','Allow'))
  Set-Acl -LiteralPath $root -AclObject $acl
}
Check-Directory $root
function Check-Owner([string]$Path) {
  $a=Get-Acl -LiteralPath $Path
  $rules=@($a.GetAccessRules($true,$true,[Security.Principal.SecurityIdentifier]))
  if ($a.GetOwner([Security.Principal.SecurityIdentifier]).Value -ne $sid.Value -or !$rules.Count -or @($rules|Where-Object {$_.IdentityReference.Value -ne $sid.Value}).Count){throw 'Unexpected ACL'}
}
function Check-Tree([string]$Path) {
  $entry=Get-Item -Force -LiteralPath $Path
  if ($entry.Attributes -band [IO.FileAttributes]::ReparsePoint){throw 'Redirected path'}
  Check-Owner $Path
  if ($entry.PSIsContainer) {
    Get-ChildItem -Force -LiteralPath $Path | ForEach-Object {Check-Tree $_.FullName}
  }
}
Check-Tree $root
if ($Mode -ne 'create'){Check-Directory (Join-Path $root 'gpg-r7')}
if (!(Get-Acl -LiteralPath $root).AreAccessRulesProtected){throw 'Inherited permissions'}
$script=@'
set -euo pipefail
exec 2>/dev/null
umask 077
export PATH=/usr/bin:/bin
export LC_ALL=C
K="$PWD/gpg-r7"
export GNUPGHOME="$K"
test -x /usr/bin/pinentry-w32.exe
if [ "$1" = create ]; then
  mkdir -m 700 "$K"
  printf '%s\n' 'pinentry-program /usr/bin/pinentry-w32.exe' 'enforce-passphrase-constraints' 'min-passphrase-len 16' 'no-allow-loopback-pinentry' 'no-allow-external-cache' > "$K/gpg-agent.conf"
fi
test -d "$K"
test ! -L "$K"
gpgconf --homedir "$K" --kill gpg-agent
trap 'gpgconf --homedir "$K" --kill gpg-agent' EXIT
gpgconf --homedir "$K" --check-options gpg-agent >/dev/null
G=(gpg --homedir "$K" --no-options --no-tty --pinentry-mode ask)
if [ "$1" = create ]; then
  "${G[@]}" --quick-generate-key 'Cold Backup R7' rsa3072 cert 2y
  F=$("${G[@]}" --with-colons --list-keys | awk -F: '$1=="fpr"{print $10;exit}')
  [[ "$F" =~ ^[A-F0-9]{40}$ ]]
  "${G[@]}" --quick-add-key "$F" rsa3072 encrypt 2y
  files=("$K"/private-keys-v1.d/*.key)
  test "${#files[@]}" = 2
  for file in "${files[@]}"; do grep -aq '^Key: (protected-private-key' "$file"; done
  fps=$("${G[@]}" --with-colons --with-subkey-fingerprint --list-keys "$F" | awk -F: '$1=="fpr"{print $10}')
  test "$(printf '%s\n' "$fps" | grep -Ec '^[A-F0-9]{40}$')" = 2
  test "$(printf '%s\n' "$fps" | head -1)" = "$F"
  printf 'PUBLIC fingerprints (primary, encryption)\n%s\n' "$fps"
  "${G[@]}" --armor --output public-r7.asc --export "$F"
else
  test ! -L ../SV-Cipher-R7
  cd ../SV-Cipher-R7
  if [ "$1" = fixture ]; then
    file=fixture.gpg
    sum=fixture.sha256
    test "$(cat "$sum")" = "$(printf '%s\n' 'r7 synthetic round trip' | sha256sum | cut -d' ' -f1)  fixture.txt"
  else
    file=data.tar.gpg
    sum=plain.sha256
    test "$(cat cipher.sha256)" = "$(sha256sum data.tar.gpg)"
    [[ "$(cat "$sum")" =~ ^[0-9a-f]{64}'  -'$ ]]
  fi
  got=$("${G[@]}" --output - --decrypt "$file" | sha256sum)
  test "${got%% *}" = "$(cut -d' ' -f1 "$sum")"
fi
gpgconf --homedir "$K" --kill gpg-agent
trap - EXIT
'@
Push-Location -LiteralPath $root
try {
  $encoded=[Convert]::ToBase64String([Text.Encoding]::ASCII.GetBytes($script.Replace("`r",'')))
  & $bash --noprofile --norc -c "set -o pipefail; echo $encoded | /usr/bin/base64 -d | /usr/bin/bash --noprofile --norc -s -- $Mode"
  if ($LASTEXITCODE -ne 0){throw 'GPG failed'}
  Check-Tree $root
  if (!(Get-Acl -LiteralPath $root).AreAccessRulesProtected){throw 'Inherited permissions'}
  Write-Host "$Mode OK"
} finally {Pop-Location}
