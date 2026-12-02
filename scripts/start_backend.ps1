param([switch]$Background, [switch]$RequireLocal)

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'

function Test-TranslationBackend([string]$BackendUrl, [string]$ApiVersion) {
    try {
        $api = Invoke-RestMethod -Uri "$BackendUrl/openapi.json" -TimeoutSec 2 -ErrorAction Stop
    } catch {
        return $false
    }
    if ($api.info.title -ne 'Image Text Translate') {
        throw "Another API is using $BackendUrl. Stop it or change BACKEND_PORT in .env."
    }
    if ($api.info.version -ne $ApiVersion) {
        throw "An older Image Text Translate backend is running at $BackendUrl. Close that backend and launch again."
    }
    return [bool]$api.paths.'/session'.get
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
    from pathlib import Path
    from playwright.sync_api import sync_playwright
    from backend.main import API_VERSION, SETTINGS
except ImportError:
    raise SystemExit(10)
print(SETTINGS.backend_port)
print(int(SETTINGS.chrome_cdp))
print(API_VERSION)
print(SETTINGS.auth_mode)
print(SETTINGS.browser_engine)
if not SETTINGS.chrome_cdp:
    with sync_playwright() as playwright:
        browser = getattr(playwright, SETTINGS.browser_engine)
        print(int(Path(browser.executable_path).is_file()))
'@
    $backendPort, $chromeCdp, $apiVersion, $authMode, $browserEngine, $browserInstalled = & $python -B -c $probe
    if ($LASTEXITCODE -eq 10) {
        Write-Host 'Installing missing project Python dependencies...'
        & $python -m pip install --disable-pip-version-check --retries 2 -r (Join-Path $projectRoot 'requirements.txt')
        if ($LASTEXITCODE -ne 0) { throw 'Could not install the Python dependencies. Check the pip error above.' }
        $backendPort, $chromeCdp, $apiVersion, $authMode, $browserEngine, $browserInstalled = & $python -B -c $probe
    }
    if ($LASTEXITCODE -ne 0) {
        throw 'The backend could not load. Check the project Python environment and .env settings.'
    }
    if ($RequireLocal -and $authMode -ne 'local') {
        throw 'The input-folder command requires AUTH_MODE=local. Use the signed-in web workspace for private batches.'
    }

    $backendUrl = "http://127.0.0.1:$backendPort"
    if ($chromeCdp -eq '1') {
        $debugUrl = 'http://127.0.0.1:9222/json/version'
        $ready = $false
        try {
            $ready = [bool](Invoke-RestMethod -Uri $debugUrl -TimeoutSec 2 -ErrorAction Stop).webSocketDebuggerUrl
        } catch { }
        if (-not $ready) {
            $programFilesX86 = [Environment]::GetEnvironmentVariable('ProgramFiles(x86)')
            $chrome = @(
                "$env:ProgramFiles\Google\Chrome\Application\chrome.exe"
                "$programFilesX86\Google\Chrome\Application\chrome.exe"
                "$env:LOCALAPPDATA\Google\Chrome\Application\chrome.exe"
            ) | Where-Object { Test-Path -LiteralPath $_ -PathType Leaf } | Select-Object -First 1
            if (-not $chrome) {
                throw 'Install Google Chrome, or set TRANSLATION_CHROME_CDP=false in .env to use the configured Playwright browser.'
            }
            $profileDir = Join-Path $projectRoot '.local\translate-chrome'
            $arguments = @('--remote-debugging-address=127.0.0.1', '--remote-debugging-port=9222',
                ('--user-data-dir="' + $profileDir + '"'), '--no-first-run', '--no-default-browser-check', 'about:blank')
            Start-Process -FilePath $chrome -ArgumentList $arguments -WindowStyle Hidden -ErrorAction Stop
            foreach ($attempt in 1..20) {
                try {
                    $ready = [bool](Invoke-RestMethod -Uri $debugUrl -TimeoutSec 1 -ErrorAction Stop).webSocketDebuggerUrl
                } catch { Start-Sleep -Milliseconds 250 }
                if ($ready) { break }
            }
            if (-not $ready) { throw 'Could not reach the dedicated Chrome instance on port 9222.' }
        }
    } elseif ($browserInstalled -ne '1') {
        Write-Output "Installing Playwright $browserEngine..."
        & $python -m playwright install $browserEngine
        if ($LASTEXITCODE -ne 0) { throw "Could not install Playwright ${browserEngine}. Check the error above." }
    }
    if (Test-TranslationBackend $backendUrl $apiVersion) {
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
            if (Test-TranslationBackend $backendUrl $apiVersion) {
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
