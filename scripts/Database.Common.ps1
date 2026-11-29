function Resolve-MySqlBin {
    param([string]$Directory)

    if (-not $Directory) {
        $client = Get-Command mysql.exe -ErrorAction SilentlyContinue
        if (-not $client) {
            throw 'MySQL client was not found. Supply -MySqlBin with the installed MySQL bin directory.'
        }
        $Directory = Split-Path -Parent $client.Source
    }
    $Directory = (Resolve-Path -LiteralPath $Directory).Path
    foreach ($file in @('mysqld.exe', 'mysql.exe', 'mysqladmin.exe')) {
        if (-not (Test-Path -LiteralPath (Join-Path $Directory $file) -PathType Leaf)) {
            throw "Missing $file in $Directory."
        }
    }
    return $Directory
}

function New-DatabasePassword {
    $bytes = New-Object byte[] 36
    $rng = [Security.Cryptography.RandomNumberGenerator]::Create()
    try {
        $rng.GetBytes($bytes)
        return [Convert]::ToBase64String($bytes).Replace('+', '-').Replace('/', '_')
    } finally {
        $rng.Dispose()
    }
}

function Get-DatabaseSecret {
    param([string]$Name)

    $path = Join-Path $RuntimeDir "$Name.secret"
    if (-not (Test-Path -LiteralPath $path -PathType Leaf)) {
        Write-RuntimeFile $path (New-DatabasePassword)
    }
    $password = [IO.File]::ReadAllText($path)
    if ($password -cnotmatch '\A[A-Za-z0-9_-]{48}\z') {
        throw "Invalid local credential file for $Name."
    }
    return $password
}

function Get-RootOptionPath {
    Join-Path $RuntimeDir 'mysql-root.cnf'
}

function Invoke-LocalMySql {
    param([string]$File, [string[]]$Arguments, [string]$Sql)

    $previousLoginFile = $env:MYSQL_TEST_LOGIN_FILE
    $env:MYSQL_TEST_LOGIN_FILE = Join-Path $RuntimeDir 'unused.mysql-login'
    try {
        $optionPath = Get-RootOptionPath
        if ($Sql) {
            $Sql | & $File "--defaults-file=$optionPath" @Arguments 2>$null
        } else {
            & $File "--defaults-file=$optionPath" @Arguments 2>$null
        }
        if ($LASTEXITCODE -ne 0) {
            throw "The isolated MySQL client failed with exit code $LASTEXITCODE."
        }
    } finally {
        $env:MYSQL_TEST_LOGIN_FILE = $previousLoginFile
    }
}

function Start-LocalDatabase {
    param([string]$Bin, [bool]$InitializeAccounts)

    if (-not (Get-OwnedProcess 'mysql')) {
        $baseDir = Split-Path -Parent $Bin
        $mysqlLog = Join-Path $RuntimeDir 'mysql.server.log'
        $tempDir = Join-Path $RuntimeDir 'mysql-tmp'
        if (-not (Test-Path -LiteralPath $tempDir -PathType Container)) {
            New-Item -ItemType Directory -Path $tempDir | Out-Null
        }
        $arguments = @('--no-defaults', '--no-monitor', "--basedir=`"$baseDir`"", "--datadir=`"$DataDir`"",
            '--bind-address=127.0.0.1', "--port=$DbPort", '--mysqlx=OFF', '--skip-log-bin',
            '--innodb-buffer-pool-size=128M', '--max-connections=50', '--secure-file-priv=NULL',
            '--local-infile=OFF', '--tls-version=TLSv1.2', "--tmpdir=`"$tempDir`"", "--log-error=`"$mysqlLog`"")
        if ($InitializeAccounts) {
            $initPath = Join-Path $RuntimeDir 'mysql-root-init.sql'
            if (-not (Test-Path -LiteralPath $initPath -PathType Leaf)) {
                $rootPassword = Get-DatabaseSecret 'mysql-root'
                Write-RuntimeFile $initPath "ALTER USER 'root'@'localhost' IDENTIFIED BY '$rootPassword';`n"
            }
            $arguments += "--init-file=`"$initPath`""
        }
        Start-OwnedProcess -Name 'mysql' -File (Join-Path $Bin 'mysqld.exe') -Arguments $arguments `
            -Directory $RuntimeDir -Port $DbPort | Out-Null
    }

    Wait-OwnedService 'mysql' { Test-LoopbackPort $DbPort } 40
    $client = Join-Path $Bin 'mysql.exe'
    $connected = Invoke-LocalMySql $client @('--batch', '--skip-column-names', '--execute=SELECT 1')
    if ($connected -ne '1') {
        throw "Cannot authenticate to the isolated MySQL instance. Inspect $RuntimeDir\mysql.server.log."
    }
}

function Stop-LocalDatabase {
    $process = Get-OwnedProcess 'mysql'
    if (-not $process) {
        return
    }
    $bin = Split-Path -Parent $process.Path
    $admin = Join-Path $bin 'mysqladmin.exe'
    Invoke-LocalMySql $admin @('--shutdown-timeout=30', 'shutdown')
    if (-not $process.WaitForExit(35000)) {
        throw 'MySQL failed to stop gracefully. The data files and process record were retained.'
    }
    Remove-Item -LiteralPath (Get-ProcessRecordPath 'mysql') -Force
    Write-Host 'Stopped isolated MySQL.'
}

function Initialize-LocalSchema {
    param([string]$Bin, [switch]$TestDatabase)

    $schema = 'testfusion_ai'
    $user = 'testfusion_user'
    $migrationUser = 'testfusion_migrate'
    $envPath = Join-Path $ProjectRoot '.env'
    $migrationEnvPath = Join-Path $RuntimeDir 'migration.env'
    if ($TestDatabase) {
        $schema = 'testfusion_ai_test'
        $user = 'testfusion_user_test'
        $migrationUser = 'testfusion_migrate_test'
        $envPath = Join-Path $RuntimeDir 'test.env'
        $migrationEnvPath = Join-Path $RuntimeDir 'test-migration.env'
    }

    $password = Get-DatabaseSecret $user
    $migrationPassword = Get-DatabaseSecret $migrationUser
    $databaseSettings = [ordered]@{
        DB_HOST = '127.0.0.1'
        DB_PORT = "$DbPort"
        DB_NAME = $schema
        DB_USER = $user
        DB_PASSWORD = $password
    }
    if (Test-Path -LiteralPath $envPath) {
        if ((Get-Item -LiteralPath $envPath -Force).Attributes -band [IO.FileAttributes]::ReparsePoint) {
            throw 'The application environment file cannot be a junction or symbolic link.'
        }
        $envLines = Get-Content -LiteralPath $envPath
        foreach ($key in $databaseSettings.Keys) {
            $setting = @($envLines | Where-Object { $_ -match "^\s*$key\s*=" })
            if ($setting.Count -ne 1 -or $setting[0] -cne "$key=$($databaseSettings[$key])") {
                throw "Existing $envPath has a different $key setting. No file was overwritten."
            }
        }
    }

    $database = '`' + $schema + '`'
    $scopedGrant = '`' + $schema.Replace('_', '\_') + '`'
    $sql = @"
CREATE DATABASE IF NOT EXISTS $database CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;
CREATE USER IF NOT EXISTS '$user'@'127.0.0.1' IDENTIFIED BY '$password';
CREATE USER IF NOT EXISTS '$migrationUser'@'127.0.0.1' IDENTIFIED BY '$migrationPassword';
GRANT SELECT, INSERT, UPDATE, DELETE ON $scopedGrant.* TO '$user'@'127.0.0.1';
GRANT SELECT, INSERT, UPDATE, DELETE, CREATE, ALTER, DROP, INDEX, REFERENCES ON $scopedGrant.* TO '$migrationUser'@'127.0.0.1';
"@
    $client = Join-Path $Bin 'mysql.exe'
    Invoke-LocalMySql $client @('--batch') -Sql $sql

    if (-not (Test-Path -LiteralPath $envPath)) {
        $lines = @('APP_ENV=development', 'APP_HOST=127.0.0.1', "APP_PORT=$ApiPort",
            'REGISTRATION_ENABLED=true', 'REGISTRATION_REVIEW_REQUIRED=false')
        foreach ($key in $databaseSettings.Keys) {
            $lines += "$key=$($databaseSettings[$key])"
        }
        Write-RuntimeFile $envPath (($lines -join "`n") + "`n")
    }
    if (-not (Test-Path -LiteralPath $migrationEnvPath)) {
        Write-RuntimeFile $migrationEnvPath (
            "MIGRATION_DB_USER=$migrationUser`nMIGRATION_DB_PASSWORD=$migrationPassword`n"
        )
    }
    Write-Host "Verified isolated schema $schema on 127.0.0.1:$DbPort."
}

function Initialize-LocalDatabase {
    param([string]$MySqlBin, [switch]$IncludeTestDatabase)

    $bin = Resolve-MySqlBin $MySqlBin
    $cluster = Join-Path $RuntimeDir 'mysql.initialized'
    $rootOptionPath = Get-RootOptionPath
    $fresh = -not (Test-Path -LiteralPath $cluster -PathType Leaf)
    if ($fresh -and (Test-LoopbackPort $DbPort) -and -not (Get-OwnedProcess 'mysql')) {
        throw "Cannot initialize MySQL because 127.0.0.1:$DbPort is already in use."
    }
    if (Test-Path -LiteralPath $DataDir -PathType Container) {
        if ((Get-Item -LiteralPath $DataDir -Force).Attributes -band [IO.FileAttributes]::ReparsePoint) {
            throw 'The MySQL data directory cannot be a junction or symbolic link.'
        }
    }
    $initLog = Join-Path $RuntimeDir 'mysql.initialize.log'
    $dataReady = Join-Path $RuntimeDir 'mysql.data-ready'
    if (-not (Test-Path -LiteralPath $dataReady -PathType Leaf)) {
        if ((Test-Path -LiteralPath $DataDir) -and (Get-ChildItem -LiteralPath $DataDir -Force)) {
            throw 'The unverified MySQL data directory is non-empty. Its contents were preserved.'
        }
        $basedir = Split-Path -Parent $bin
        $mysqld = Join-Path $bin 'mysqld.exe'
        & $mysqld --no-defaults "--basedir=$basedir" "--datadir=$DataDir" "--log-error=$initLog" --initialize
        if ($LASTEXITCODE -ne 0) {
            throw "MySQL initialization failed. Inspect $initLog as the local Windows owner."
        }
        Write-RuntimeFile $dataReady 'Initialized with a random temporary root password.'
    }
    if (-not (Test-Path -LiteralPath $rootOptionPath -PathType Leaf)) {
        $rootPassword = Get-DatabaseSecret 'mysql-root'
        Write-RuntimeFile $rootOptionPath (
            "[client]`nprotocol=tcp`nhost=127.0.0.1`nport=$DbPort`nuser=root`npassword=$rootPassword`n" +
            "ssl-mode=REQUIRED`nconnect-timeout=3`n"
        )
    }

    Start-LocalDatabase $bin $fresh
    if ($fresh) {
        Write-RuntimeFile $cluster 'TestFusion AI isolated MySQL instance.'
        foreach ($basename in @('mysql-root-init.sql', 'mysql.initialize.log')) {
            $path = Join-Path $RuntimeDir $basename
            if (Test-Path -LiteralPath $path) {
                Remove-Item -LiteralPath $path -Force
            }
        }
    }
    Initialize-LocalSchema $bin
    if ($IncludeTestDatabase) {
        Initialize-LocalSchema $bin -TestDatabase
    }
}
