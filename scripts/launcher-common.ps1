$ErrorActionPreference = 'Stop'
$ProxyRoot = Split-Path -Parent $PSScriptRoot

function Get-ProxyPort {
    $taskOptionsPath = Join-Path $ProxyRoot 'proxy-options.json'
    if (-not (Test-Path -LiteralPath $taskOptionsPath)) { return 8787 }
    $taskOptions = Get-Content -LiteralPath $taskOptionsPath -Raw | ConvertFrom-Json
    if (-not $taskOptions.PSObject.Properties['port']) { return 8787 }
    $taskPort = $taskOptions.port
    if (($taskPort -isnot [int] -and $taskPort -isnot [long]) -or $taskPort -lt 1 -or $taskPort -gt 65535) {
        throw 'Invalid proxy option: port'
    }
    return [int]$taskPort
}

function Resolve-ProxyPython {
    param([string]$Preferred)
    $taskCandidates = @($Preferred, $env:COPILOT_PROXY_PYTHON,
        (Join-Path $ProxyRoot 'runtime\python\python.exe'),
        (Join-Path $env:USERPROFILE '.cache\codex-runtimes\codex-primary-runtime\dependencies\python\python.exe'))
    $taskOnPath = Get-Command python.exe -ErrorAction SilentlyContinue
    if ($taskOnPath -and $taskOnPath.Source -notlike '*\WindowsApps\*') { $taskCandidates += $taskOnPath.Source }
    foreach ($taskCandidate in $taskCandidates) {
        if ($taskCandidate -and (Test-Path -LiteralPath $taskCandidate -PathType Leaf)) {
            $taskResult = & $taskCandidate -c "import sys, sqlite3, ctypes; print('PYTHON_OK' if sys.version_info >= (3,11) else 'TOO_OLD')" 2>$null
            if ($LASTEXITCODE -eq 0 -and $taskResult -eq 'PYTHON_OK') { return (Resolve-Path -LiteralPath $taskCandidate).Path }
            if ($taskCandidate -eq $Preferred) { throw 'The selected Python must support Python 3.11+, sqlite3 and ctypes.' }
        }
    }
    throw 'Python 3.11+ was not found. Extract the complete portable ZIP, or set COPILOT_PROXY_PYTHON to python.exe.'
}

function Resolve-ProxyClaude {
    foreach ($taskCandidate in @($env:COPILOT_PROXY_CLAUDE, (Join-Path $ProxyRoot 'runtime\claude\claude.exe'))) {
        if ($taskCandidate -and (Test-Path -LiteralPath $taskCandidate -PathType Leaf)) { return (Resolve-Path -LiteralPath $taskCandidate).Path }
    }
    $taskCommand = Get-Command claude -ErrorAction SilentlyContinue
    if ($taskCommand) { return $taskCommand.Source }
    throw 'Claude Code was not found. Extract the complete portable ZIP, or install Claude Code.'
}

function Get-ProxyHealth {
    param([int]$Port = (Get-ProxyPort), [ValidateSet('/health','/livez')][string]$Path = '/health')
    $taskResponse = $null
    try {
        $taskRequest = [Net.HttpWebRequest]::Create("http://127.0.0.1:$Port$Path")
        $taskRequest.Proxy = $null
        $taskRequest.Timeout = 2000
        $taskRequest.ReadWriteTimeout = 2000
        try { $taskResponse = $taskRequest.GetResponse() }
        catch [Net.WebException] { $taskResponse = $_.Exception.Response }
        if (-not $taskResponse) { return $null }
        $taskReader = New-Object IO.StreamReader($taskResponse.GetResponseStream())
        try { return ($taskReader.ReadToEnd() | ConvertFrom-Json) } finally { $taskReader.Dispose() }
    } catch { return $null }
    finally { if ($taskResponse) { $taskResponse.Dispose() } }
}

function Enter-ProxyLifecycle {
    $taskHasher = [Security.Cryptography.SHA256]::Create()
    try { $taskDigest = $taskHasher.ComputeHash([Text.Encoding]::UTF8.GetBytes($ProxyRoot.ToLowerInvariant())) }
    finally { $taskHasher.Dispose() }
    $taskName = 'Local\CopilotProxy-' + ([BitConverter]::ToString($taskDigest).Replace('-',''))
    $taskMutex = New-Object Threading.Mutex($false, $taskName)
    try {
        try { $taskAcquired = $taskMutex.WaitOne(45000) }
        catch [Threading.AbandonedMutexException] { $taskAcquired = $true }
        if (-not $taskAcquired) { throw 'Another proxy start or stop is still running.' }
        return $taskMutex
    } catch { $taskMutex.Dispose(); throw }
}

function Assert-ProxyPortAvailable {
    param([int]$Port)
    $taskListener = New-Object Net.Sockets.TcpListener([Net.IPAddress]::Loopback, $Port)
    try {
        $taskListener.ExclusiveAddressUse = $true
        $taskListener.Start()
    } catch {
        $taskCause = $_.Exception.GetBaseException()
        if ($taskCause -is [Net.Sockets.SocketException]) {
            # Fixed marker allows the credential helper to report this failure
            # without forwarding arbitrary child-process output or credentials.
            throw ('COPILOT_PROXY_PORT_UNAVAILABLE:{0}:{1}. Local port cannot be bound; check Windows reserved ports or an existing listener.' -f $Port, $taskCause.NativeErrorCode)
        }
        throw
    } finally { $taskListener.Stop() }
}

function Get-OwnedProxyProcess {
    param([switch]$IgnoreStalePid)
    $taskPidFile = Join-Path $ProxyRoot 'server.pid'
    if (-not (Test-Path -LiteralPath $taskPidFile)) { return $null }
    $taskProcessId = 0
    if (-not [int]::TryParse((Get-Content -LiteralPath $taskPidFile -Raw), [ref]$taskProcessId) -or $taskProcessId -le 0) {
        if ($IgnoreStalePid) { return $null }
        throw 'Invalid proxy PID record; refusing to stop a process.'
    }
    $taskProcess = Get-CimInstance Win32_Process -Filter "ProcessId=$taskProcessId"
    if ($taskProcess) {
        # Also recognize a worker started from the pre-1.1.20 root layout.
        $taskScript = '(?:' + [regex]::Escape((Join-Path $ProxyRoot 'src\server.py')) + '|' +
                      [regex]::Escape((Join-Path $ProxyRoot 'server.py')) + ')'
        if ($taskProcess.CommandLine -notmatch ('(?:^|\s)"?' + $taskScript + '"?(?:\s|$)')) {
            # Windows can reuse the recorded PID after a reboot or process exit.
            # Startup treats this as an absent old worker; stop remains strict.
            # Do not remove the file here: the new supervisor replaces it.
            if ($IgnoreStalePid) { return $null }
            throw 'PID belongs to another process; refusing to stop it.'
        }
    }
    return $taskProcess
}
