$roles=@{MonitorAccount=$Monitor;OperatorAccount=$Owner;DeputyAccount=$Deputy;WebAccount=$Web}
.\s01-directories.ps1 @roles -Provision
.\s01-directories.ps1 @roles
