# Claude invokes this as its credential helper. stdout must contain only the
# local placeholder; Copilot credentials never leave the proxy's auth provider.
$ErrorActionPreference = 'Stop'
try {
    . (Join-Path $PSScriptRoot 'launcher-common.ps1')
    $taskLive = Get-ProxyHealth -Path '/livez'
    if (-not $taskLive -or $taskLive.service -ne 'copilot-desktop-proxy') {
        # Windows PowerShell turns redirected native stderr into error records.
        # Capture them before restoring Stop so a safe startup marker is readable.
        try {
            $ErrorActionPreference = 'Continue'
            $taskOutput = & powershell.exe -NoLogo -NoProfile -NonInteractive -ExecutionPolicy Bypass -File (Join-Path $PSScriptRoot 'start.ps1') 2>&1
            $taskExitCode = $LASTEXITCODE
        } finally { $ErrorActionPreference = 'Stop' }
        if ($taskExitCode -ne 0) {
            if (($taskOutput | Out-String) -match 'COPILOT_PROXY_PORT_UNAVAILABLE:(\d{1,5}):(\d{1,5})') {
                [Console]::Error.WriteLine(('Local Copilot proxy port {0} is unavailable (Windows socket error {1}). Check reserved ports or another listener.' -f $Matches[1], $Matches[2]))
            }
            throw 'Proxy startup failed.'
        }
    }
    $taskLive = Get-ProxyHealth -Path '/livez'
    if ($taskLive.service -ne 'copilot-desktop-proxy') { throw 'Proxy is unavailable.' }
    [Console]::Out.WriteLine('local-copilot-placeholder')
    exit 0
} catch {
    [Console]::Error.WriteLine('The local Copilot proxy could not start. Run Check Setup.cmd.')
    exit 1
}
