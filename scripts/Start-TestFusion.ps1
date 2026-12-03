<#
.SYNOPSIS
Migrates the local database, builds the applications and starts the TestFusion AI local preview.
.PARAMETER InstallDependencies
Creates backend\.venv if required and installs the Python and npm locked dependencies locally.
.PARAMETER MySqlBin
Directory containing mysqld.exe, mysql.exe and mysqladmin.exe. Defaults to the mysql.exe directory on PATH.
.PARAMETER TestDatabase
Uses the separate testfusion_ai_test schema and starts the loopback API demo. Stop before changing profiles.
#>
[CmdletBinding()]
param([switch]$InstallDependencies, [string]$MySqlBin, [switch]$TestDatabase)

. (Join-Path $PSScriptRoot 'Runtime.Common.ps1')
. (Join-Path $PSScriptRoot 'Database.Common.ps1')

function Invoke-CheckedCommand {
    param([string]$Directory, [string]$File, [string[]]$Arguments, [string]$Operation)

    Push-Location -LiteralPath $Directory
    try {
        & $File @Arguments
        if ($LASTEXITCODE -ne 0) {
            throw "$Operation failed with exit code $LASTEXITCODE."
        }
    } finally {
        Pop-Location
    }
}

Invoke-WithRuntimeLock {
    Initialize-RuntimeDirectory
    $backend = Join-Path $ProjectRoot 'backend'
    $frontend = Join-Path $ProjectRoot 'frontend'
    $adminFrontend = Join-Path $ProjectRoot 'admin-frontend'
    $python = Join-Path $backend '.venv\Scripts\python.exe'
    $applicationEnv = Join-Path $ProjectRoot '.env'
    $migrationEnv = Join-Path $RuntimeDir 'migration.env'
    $profile = 'local'
    if ($TestDatabase) {
        $profile = 'test'
        $applicationEnv = Join-Path $RuntimeDir 'test.env'
        $migrationEnv = Join-Path $RuntimeDir 'test-migration.env'
    }
    $modePath = Join-Path $RuntimeDir 'active-profile.txt'
    $applications = @(
        @{ Name = 'api'; Url = "http://127.0.0.1:$ApiPort/api/v1/health/ready"; Port = $ApiPort },
        @{ Name = 'web'; Url = "http://127.0.0.1:$UserPort/"; Port = $UserPort; Directory = $frontend },
        @{ Name = 'admin'; Url = "http://127.0.0.1:$AdminPort/"; Port = $AdminPort; Directory = $adminFrontend }
    )
    $active = @($applications | Where-Object { Get-OwnedProcess $_.Name })
    if (Get-OwnedProcess 'api-demo') { $active += 'api-demo' }
    if (Get-OwnedProcess 'api-worker') { $active += 'api-worker' }
    if ($active.Count -gt 0) {
        if (-not (Test-Path -LiteralPath $modePath) -or [IO.File]::ReadAllText($modePath) -ne $profile) {
            throw 'Stop TestFusion AI before changing the running database profile.'
        }
        if ($InstallDependencies) {
            throw 'Stop TestFusion AI before replacing application dependencies.'
        }
    }

    $npm = (Get-Command npm.cmd -ErrorAction Stop).Source
    $node = (Get-Command node.exe -ErrorAction Stop).Source
    if ($InstallDependencies) {
        if (-not (Test-Path -LiteralPath $python -PathType Leaf)) {
            $systemPython = (Get-Command python.exe -ErrorAction Stop).Source
            Invoke-CheckedCommand $backend $systemPython @('-m', 'venv', '.venv') 'Create backend virtual environment'
        }
        Invoke-CheckedCommand $backend $python @('-m', 'pip', 'install', '--disable-pip-version-check',
            '--no-cache-dir', '-r', 'requirements.lock') 'Install Python locked dependencies'
        $cache = Join-Path $RuntimeDir 'npm-cache'
        foreach ($directory in @($frontend, $adminFrontend)) {
            Invoke-CheckedCommand $directory $npm @('ci', '--no-fund', '--no-audit', '--cache', $cache) 'Install npm locked dependencies'
        }
    }
    if (-not (Test-Path -LiteralPath $python -PathType Leaf)) {
        throw 'The backend virtual environment is missing. Run Start-TestFusion.ps1 -InstallDependencies.'
    }
    foreach ($app in @($applications | Where-Object { $_.Name -ne 'api' })) {
        $app.Vite = Join-Path $app.Directory 'node_modules\vite\bin\vite.js'
        if (-not (Test-Path -LiteralPath $app.Vite -PathType Leaf)) {
            throw 'Frontend dependencies are missing. Run Start-TestFusion.ps1 -InstallDependencies.'
        }
        if (-not (Get-OwnedProcess $app.Name)) {
            Invoke-CheckedCommand $app.Directory $npm @('run', 'build') "Build $($app.Name)"
        }
    }
    if ($active.Count -eq 0) {
        if (Test-Path -LiteralPath $modePath) {
            Remove-Item -LiteralPath $modePath -Force
        }
        Write-RuntimeFile $modePath $profile
    }

    $variables = @('TF_ENV_FILE', 'MIGRATION_DB_USER', 'MIGRATION_DB_PASSWORD', 'DB_HOST', 'DB_PORT',
        'DB_NAME', 'DB_USER', 'DB_PASSWORD', 'TESTFUSION_API_TARGET', 'API_TEST_DEMO_ENABLED',
        'API_TEST_DEMO_TOKEN', 'API_TEST_PUBLIC_READ_ENABLED', 'AI_CONFIG_ENCRYPTION_KEY')
    $saved = @{}
    foreach ($name in $variables) {
        $saved[$name] = [Environment]::GetEnvironmentVariable($name, 'Process')
        Remove-Item -LiteralPath "Env:$name" -ErrorAction SilentlyContinue
    }
    $started = [Collections.Generic.List[string]]::new()
    $dbWasRunning = [bool](Get-OwnedProcess 'mysql')
    try {
        $env:TF_ENV_FILE = $applicationEnv
        $env:TESTFUSION_API_TARGET = "http://127.0.0.1:$ApiPort"
        $env:API_TEST_DEMO_ENABLED = if ($TestDatabase) { 'true' } else { 'false' }
        $env:API_TEST_PUBLIC_READ_ENABLED = if ($saved['API_TEST_PUBLIC_READ_ENABLED']) { $saved['API_TEST_PUBLIC_READ_ENABLED'] } else { 'true' }
        Initialize-LocalDatabase $MySqlBin -IncludeTestDatabase:$TestDatabase
        if ($TestDatabase) {
            $env:API_TEST_DEMO_TOKEN = Get-DatabaseSecret 'api-demo-token'
            if (-not (Get-OwnedProcess 'api-demo')) {
                Start-OwnedProcess -Name 'api-demo' -File $python -Arguments @('-m', 'uvicorn', 'app.api_demo:app',
                    '--host', '127.0.0.1', '--port', "$DemoPort", '--no-proxy-headers', '--no-access-log') `
                    -Directory $backend -Port $DemoPort | Out-Null
                $started.Add('api-demo')
            }
            Wait-OwnedService 'api-demo' { Test-HttpReady "http://127.0.0.1:$DemoPort/health" -Json }
        }
        if (-not (Get-OwnedProcess 'api')) {
            $migration = Get-Content -LiteralPath $migrationEnv -Raw
            if ($migration -cnotmatch '\AMIGRATION_DB_USER=([a-z_]+)\r?\nMIGRATION_DB_PASSWORD=([A-Za-z0-9_-]{48})\r?\n\z') {
                throw 'The local migration credentials file is invalid.'
            }
            try {
                $env:MIGRATION_DB_USER = $Matches[1]
                $env:MIGRATION_DB_PASSWORD = $Matches[2]
                Invoke-CheckedCommand $backend $python @('-m', 'alembic', 'upgrade', 'head') 'Migrate MySQL'
            } finally {
                Remove-Item Env:MIGRATION_DB_USER,Env:MIGRATION_DB_PASSWORD -ErrorAction SilentlyContinue
            }
            $env:AI_CONFIG_ENCRYPTION_KEY = Get-LocalAiConfigKey $profile
            Start-OwnedProcess -Name 'api' -File $python -Arguments @('-m', 'uvicorn', 'app.main:app',
                '--host', '127.0.0.1', '--port', "$ApiPort", '--no-proxy-headers', '--no-access-log') `
                -Directory $backend -Port $ApiPort | Out-Null
            $started.Add('api')
        }
        Wait-OwnedService 'api' { Test-HttpReady $applications[0].Url -Json }
        if (-not (Get-OwnedProcess 'api-worker')) {
            $env:AI_CONFIG_ENCRYPTION_KEY = Get-LocalAiConfigKey $profile
            Start-OwnedProcess -Name 'api-worker' -File $python -Arguments @('-m', 'app.api_worker') -Directory $backend | Out-Null
            $started.Add('api-worker')
        }
        Remove-Item Env:API_TEST_DEMO_TOKEN,Env:AI_CONFIG_ENCRYPTION_KEY -ErrorAction SilentlyContinue
        $workerLog = Join-Path $RuntimeDir 'api-worker.err.log'
        Wait-OwnedService 'api-worker' {
            (Test-Path -LiteralPath $workerLog -PathType Leaf) -and
                (Select-String -LiteralPath $workerLog -SimpleMatch 'API test worker ready' -Quiet)
        }

        foreach ($app in @($applications | Where-Object { $_.Name -ne 'api' })) {
            if (-not (Get-OwnedProcess $app.Name)) {
                Start-OwnedProcess -Name $app.Name -File $node -Arguments @("`"$($app.Vite)`"", 'preview',
                    '--host', '127.0.0.1', '--port', "$($app.Port)", '--strictPort') `
                    -Directory $app.Directory -Port $app.Port | Out-Null
                $started.Add($app.Name)
            }
            Wait-OwnedService $app.Name {
                (Test-HttpReady $app.Url) -and (Test-HttpReady ($app.Url + 'api/v1/health/ready') -Json)
            }
        }
    } catch {
        $startupError = $_
        for ($index = $started.Count - 1; $index -ge 0; $index--) {
            try {
                Stop-OwnedWebProcess $started[$index]
            } catch {
                Write-Warning "Could not roll back $($started[$index]). $($_.Exception.Message)"
            }
        }
        if (-not $dbWasRunning) {
            try {
                Stop-LocalDatabase
            } catch {
                Write-Warning "Could not roll back the isolated database. $($_.Exception.Message)"
            }
        }
        throw $startupError
    } finally {
        foreach ($name in $variables) {
            if ($null -eq $saved[$name]) {
                Remove-Item -LiteralPath "Env:$name" -ErrorAction SilentlyContinue
            } else {
                [Environment]::SetEnvironmentVariable($name, $saved[$name], 'Process')
            }
        }
    }

    Write-Host "TestFusion AI is ready ($profile profile)."
    Write-Host "User site: http://127.0.0.1:$UserPort/"
    Write-Host "Admin site: http://127.0.0.1:$AdminPort/"
    Write-Host "API readiness: http://127.0.0.1:$ApiPort/api/v1/health/ready"
    Write-Host 'API batch worker: ready'
    if ($TestDatabase) { Write-Host "API test demo: http://127.0.0.1:$DemoPort/health" }
}
