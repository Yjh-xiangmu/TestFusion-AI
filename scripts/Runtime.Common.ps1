Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

$script:ProjectRoot = Split-Path -Parent $PSScriptRoot
$script:RuntimeDir = Join-Path $ProjectRoot 'storage\phase1'
$script:DataDir = Join-Path $RuntimeDir 'mysql'
$script:DbPort = 3307
$script:ApiPort = 8000
$script:DemoPort = 8001
$script:UserPort = 5173
$script:AdminPort = 5174

function Protect-RuntimePath {
    param([string]$Path, [switch]$Directory)

    $rights = 'F'
    if ($Directory) {
        $rights = '(OI)(CI)F'
    }
    $storageAcl = Get-Acl -LiteralPath (Split-Path -Parent $RuntimeDir)
    $workspaceOwner = $storageAcl.GetOwner([Security.Principal.SecurityIdentifier]).Value
    $identity = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
    $grants = @($identity, $workspaceOwner) | Select-Object -Unique | ForEach-Object { "*${_}:$rights" }
    $icacls = Join-Path $env:SystemRoot 'System32\icacls.exe'
    & $icacls $Path /grant:r @grants /inheritance:r | Out-Null
    if ($LASTEXITCODE -ne 0) {
        throw "Could not restrict local permissions on $Path."
    }
}

function Initialize-RuntimeDirectory {
    if ((Get-Item -LiteralPath (Split-Path -Parent $RuntimeDir) -Force).Attributes -band [IO.FileAttributes]::ReparsePoint) {
        throw 'The storage directory cannot be a junction or symbolic link.'
    }
    if (-not (Test-Path -LiteralPath $RuntimeDir -PathType Container)) {
        New-Item -ItemType Directory -Path $RuntimeDir | Out-Null
        Protect-RuntimePath $RuntimeDir -Directory
    }
    if ((Get-Item -LiteralPath $RuntimeDir -Force).Attributes -band [IO.FileAttributes]::ReparsePoint) {
        throw 'The runtime directory cannot be a junction or symbolic link.'
    }
}

function Write-RuntimeFile {
    param([string]$Path, [string]$Content)

    $tempPath = Join-Path $RuntimeDir ([Guid]::NewGuid().ToString('N') + '.tmp')
    try {
        [IO.File]::WriteAllText($tempPath, $Content, [Text.UTF8Encoding]::new($false))
        if ((Split-Path -Parent $Path) -ne $RuntimeDir) {
            Protect-RuntimePath $tempPath
        }
        [IO.File]::Move($tempPath, $Path)
    } finally {
        if (Test-Path -LiteralPath $tempPath) {
            Remove-Item -LiteralPath $tempPath -Force
        }
    }
}

function Get-LocalAiConfigKey {
    param([ValidateSet('local', 'test')][string]$Profile)

    $path = Join-Path $RuntimeDir "ai-config-$Profile.secret"
    if (-not (Test-Path -LiteralPath $path -PathType Leaf)) {
        $bytes = New-Object byte[] 32
        $rng = [Security.Cryptography.RandomNumberGenerator]::Create()
        try {
            $rng.GetBytes($bytes)
            $key = [Convert]::ToBase64String($bytes).Replace('+', '-').Replace('/', '_')
            Write-RuntimeFile $path $key
        } finally {
            $rng.Dispose()
        }
    }
    $key = [IO.File]::ReadAllText($path)
    if ($key -cnotmatch '\A[A-Za-z0-9_-]{43}=\z') {
        throw 'The local model configuration encryption key has an invalid format.'
    }
    return $key
}

function Invoke-WithRuntimeLock {
    param([scriptblock]$Action)

    $mutex = [Threading.Mutex]::new($false, 'Local\TestFusionAI.Phase1')
    try {
        try {
            $locked = $mutex.WaitOne(15000)
        } catch [Threading.AbandonedMutexException] {
            $locked = $true
        }
        if (-not $locked) {
            throw 'Another TestFusion AI start, stop or initialization is in progress.'
        }
        try {
            & $Action
        } finally {
            $mutex.ReleaseMutex()
        }
    } finally {
        $mutex.Dispose()
    }
}

function Test-LoopbackPort {
    param([int]$Port)

    $client = [Net.Sockets.TcpClient]::new()
    try {
        $connect = $client.ConnectAsync('127.0.0.1', $Port)
        return ($connect.Wait(300) -and $client.Connected)
    } catch {
        return $false
    } finally {
        $client.Dispose()
    }
}

function Get-ProcessRecordPath {
    param([string]$Name)
    Join-Path $RuntimeDir "$Name.process.json"
}

function Get-OwnedProcess {
    param([string]$Name)

    $recordPath = Get-ProcessRecordPath $Name
    if (-not (Test-Path -LiteralPath $recordPath -PathType Leaf)) {
        return
    }
    $record = Get-Content -LiteralPath $recordPath -Raw | ConvertFrom-Json
    $process = Get-Process -Id $record.id -ErrorAction SilentlyContinue
    if ($process -and -not $process.HasExited -and
        $process.StartTime.ToUniversalTime().Ticks.ToString() -eq $record.started) {
        if ($process.Path -ne $record.path) {
            throw "Cannot verify $Name process $($record.id) from this Windows account. Its record was retained."
        }
        return $process
    }
    Remove-Item -LiteralPath $recordPath -Force
}

function Start-OwnedProcess {
    param([string]$Name, [string]$File, [string[]]$Arguments, [string]$Directory, [int]$Port = 0)

    if (Get-OwnedProcess $Name) {
        throw "$Name is already running."
    }
    if ($Port -gt 0 -and (Test-LoopbackPort $Port)) {
        throw "Cannot start $Name because 127.0.0.1:$Port is already in use."
    }
    $stdout = Join-Path $RuntimeDir "$Name.out.log"
    $stderr = Join-Path $RuntimeDir "$Name.err.log"
    $executable = (Resolve-Path -LiteralPath $File).Path
    $process = Start-Process -FilePath $File -ArgumentList $Arguments -WorkingDirectory $Directory `
        -RedirectStandardOutput $stdout -RedirectStandardError $stderr -WindowStyle Hidden -PassThru
    try {
        $record = @{
            id = $process.Id
            path = $executable
            started = $process.StartTime.ToUniversalTime().Ticks.ToString()
        }
        Write-RuntimeFile (Get-ProcessRecordPath $Name) ($record | ConvertTo-Json -Compress)
        return $process
    } catch {
        if (-not $process.HasExited) {
            Stop-ProcessTree $process $Name
        }
        throw
    }
}

function Wait-OwnedService {
    param([string]$Name, [scriptblock]$Probe, [int]$Seconds = 30)

    $deadline = [DateTime]::UtcNow.AddSeconds($Seconds)
    while ([DateTime]::UtcNow -lt $deadline) {
        if (-not (Get-OwnedProcess $Name)) {
            throw "$Name exited. Inspect $RuntimeDir\$Name.err.log."
        }
        if (& $Probe) {
            return
        }
        Start-Sleep -Milliseconds 300
    }
    throw "$Name did not become ready. Inspect $RuntimeDir\$Name.err.log."
}

function Stop-ProcessTree {
    param([Diagnostics.Process]$Process, [string]$Name)

    if ($PSVersionTable.PSEdition -eq 'Core') {
        $Process.Kill($true)
    } else {
        if (-not ('TestFusionProcessTree' -as [type])) {
            Add-Type -Path (Join-Path $PSScriptRoot 'ProcessTree.Windows.cs')
        }
        [TestFusionProcessTree]::Stop($Process)
    }
    if (-not $Process.WaitForExit(15000)) {
        throw "$Name did not stop."
    }
}

function Stop-OwnedWebProcess {
    param([string]$Name)

    $process = Get-OwnedProcess $Name
    if ($process) {
        Stop-ProcessTree $process $Name
        Remove-Item -LiteralPath (Get-ProcessRecordPath $Name) -Force
        Write-Host "Stopped $Name."
    }
}

function Test-HttpReady {
    param([string]$Uri, [switch]$Json)

    try {
        $response = Invoke-WebRequest -Uri $Uri -UseBasicParsing -TimeoutSec 2
        return ($response.StatusCode -eq 200 -and
            (-not $Json -or [string]$response.Headers['Content-Type'] -match '^application/json(?:;|$)'))
    } catch {
        return $false
    }
}
