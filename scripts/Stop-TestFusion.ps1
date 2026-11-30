<#
.SYNOPSIS
Stops the project web processes and gracefully stops its isolated MySQL instance.
#>
[CmdletBinding()]
param()

. (Join-Path $PSScriptRoot 'Runtime.Common.ps1')
. (Join-Path $PSScriptRoot 'Database.Common.ps1')

Invoke-WithRuntimeLock {
    if (-not (Test-Path -LiteralPath $RuntimeDir -PathType Container)) {
        Write-Host 'TestFusion AI has not been started.'
        return
    }
    Initialize-RuntimeDirectory
    Stop-OwnedWebProcess 'admin'
    Stop-OwnedWebProcess 'web'
    Stop-OwnedWebProcess 'api-worker'
    Stop-OwnedWebProcess 'api'
    Stop-OwnedWebProcess 'api-demo'
    Stop-LocalDatabase
    $modePath = Join-Path $RuntimeDir 'active-profile.txt'
    if (Test-Path -LiteralPath $modePath) {
        Remove-Item -LiteralPath $modePath -Force
    }
    Write-Host 'TestFusion AI is stopped.'
}
