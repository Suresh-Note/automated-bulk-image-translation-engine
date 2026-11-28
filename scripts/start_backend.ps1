param([switch]$Background)

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'

function Test-TranslationBackend([string]$BackendUrl) {
    try {
        $api = Invoke-RestMethod -Uri "$BackendUrl/openapi.json" -TimeoutSec 2 -ErrorAction Stop
    } catch {
        return $false
    }
    if ($api.info.title -eq 'Image Text Translate' -and $api.info.version -ne '0.4.3') {
        throw "An older Image Text Translate backend is running at $BackendUrl. Close that backend and launch again."
    }
    return $api.info.title -eq 'Image Text Translate' -and [bool]$api.paths.'/session'.get
}

$projectRoot = Split-Path -Parent $PSScriptRoot
$venv = Join-Path $projectRoot '.venv'
$python = Join-Path $venv 'Scripts\python.exe'
if (-not (Test-Path -LiteralPath $python -PathType Leaf)) {
    if (-not (Get-Command py.exe -ErrorAction SilentlyContinue)) {
        throw 'Install Python 3.13 with the Windows Python launcher to create the project virtual environment.'
    }
    Write-Host 'Creating the project Python environment...'
    & py.exe -3.13 -m venv $venv
    if ($LASTEXITCODE -ne 0 -or -not (Test-Path -LiteralPath $python -PathType Leaf)) {
        throw "Could not create the Python environment at $venv. Check the Python error above."
    }
}

Push-Location -LiteralPath $projectRoot
try {
    $probe = @'
try:
    import cryptography
    import python_multipart
    from backend.main import SETTINGS
except ImportError:
    raise SystemExit(10)
print(SETTINGS.backend_port)
print(int(SETTINGS.chrome_cdp))
'@
    $backendPort, $chromeCdp = & $python -B -c $probe
    if ($LASTEXITCODE -eq 10) {
        Write-Host 'Installing missing project Python dependencies...'
        & $python -m pip install --disable-pip-version-check --retries 2 -r (Join-Path $projectRoot 'requirements.txt')
        if ($LASTEXITCODE -ne 0) { throw 'Could not install the Python dependencies. Check the pip error above.' }
        $backendPort, $chromeCdp = & $python -B -c $probe
    }
    if ($LASTEXITCODE -ne 0) {
        throw 'The backend could not load. Check the project Python environment and .env settings.'
    }

    $backendUrl = "http://127.0.0.1:$backendPort"
    if ($chromeCdp -eq '1') {
        $debugUrl = 'http://127.0.0.1:9222/json/version'
        try {
            $null = Invoke-RestMethod -Uri $debugUrl -TimeoutSec 2 -ErrorAction Stop
        } catch {
            $profileDir = Join-Path $projectRoot '.local\translate-chrome'
            $arguments = @('--remote-debugging-address=127.0.0.1', '--remote-debugging-port=9222',
                ('--user-data-dir="' + $profileDir + '"'), '--no-first-run', '--no-default-browser-check', 'about:blank')
            Start-Process -FilePath "$env:ProgramFiles\Google\Chrome\Application\chrome.exe" -ArgumentList $arguments -WindowStyle Hidden -ErrorAction Stop
            $ready = $false
            foreach ($attempt in 1..20) {
                try {
                    $ready = [bool](Invoke-RestMethod -Uri $debugUrl -TimeoutSec 1 -ErrorAction Stop).webSocketDebuggerUrl
                } catch { Start-Sleep -Milliseconds 250 }
                if ($ready) { break }
            }
            if (-not $ready) { throw 'Could not reach the dedicated Chrome instance on port 9222.' }
        }
    }
    if (Test-TranslationBackend $backendUrl) {
        Write-Output "Image Text Translate is already running at $backendUrl."
        Write-Output "API docs are available at $backendUrl/docs"
        exit 0
    }

    if ($Background) {
        $logDirectory = Join-Path $projectRoot '.local'
        New-Item -Path $logDirectory -ItemType Directory -Force -ErrorAction Stop | Out-Null
        $logPrefix = Join-Path $logDirectory ('backend-' + [guid]::NewGuid().ToString('N'))
        $backendLog = "$logPrefix.stderr.log"
        $startOptions = @{
            FilePath = $python
            ArgumentList = @('-m', 'backend.main')
            WorkingDirectory = $projectRoot
            WindowStyle = 'Hidden'
            PassThru = $true
            ErrorAction = 'Stop'
            RedirectStandardOutput = "$logPrefix.stdout.log"
            RedirectStandardError = $backendLog
        }
        $backend = Start-Process @startOptions
        $deadline = [datetime]::UtcNow.AddSeconds(30)
        do {
            if (Test-TranslationBackend $backendUrl) {
                Write-Output "Image Text Translate is ready at $backendUrl."
                exit 0
            }
            if ($backend.HasExited) {
                Get-Content -LiteralPath $backendLog -Tail 12 | Write-Host
                throw "The backend exited before startup completed. See $backendLog"
            }
            Start-Sleep -Milliseconds 500
        } while ([datetime]::UtcNow -lt $deadline)
        throw "The backend did not become ready within 30 seconds. See $backendLog"
    }

    & $python -m backend.main
    exit $LASTEXITCODE
} finally {
    Pop-Location
}
