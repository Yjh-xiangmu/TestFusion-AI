<#
.SYNOPSIS
Initializes the project-owned MySQL instance on 127.0.0.1:3307.
.PARAMETER MySqlBin
Directory containing the installed mysqld.exe, mysql.exe and mysqladmin.exe. Defaults to the mysql.exe directory on PATH.
.PARAMETER IncludeTestDatabase
Also provisions the separate testfusion_ai_test schema and its own credentials.
#>
[CmdletBinding()]
param([string]$MySqlBin, [switch]$IncludeTestDatabase)

. (Join-Path $PSScriptRoot 'Runtime.Common.ps1')
. (Join-Path $PSScriptRoot 'Database.Common.ps1')

Invoke-WithRuntimeLock {
    Initialize-RuntimeDirectory
    Initialize-LocalDatabase $MySqlBin -IncludeTestDatabase:$IncludeTestDatabase
}
