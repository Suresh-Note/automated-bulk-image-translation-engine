param([switch]$ReuseImages)
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
Push-Location -LiteralPath $root
try {
    docker desktop start --timeout 120
    if ($LASTEXITCODE -ne 0) { throw 'Docker Desktop did not start. Check its engine status.' }
    $folder = New-Item -ItemType Directory -Force -Path '.local/chrome-downloads'
    $env:DOCKER_WINDOWS_CHROME_DIR = $folder.FullName
    $profile = Join-Path $root '.local\translate-chrome'
    $debugUrl = 'http://127.0.0.1:9222/json/version'
    try {
        $browser = Invoke-RestMethod $debugUrl -TimeoutSec 2
    } catch {
        $chrome = Join-Path $env:ProgramFiles 'Google\Chrome\Application\chrome.exe'
        Start-Process -FilePath $chrome -ArgumentList @(
            '--remote-debugging-address=127.0.0.1', '--remote-debugging-port=9222',
            ('--user-data-dir="' + $profile + '"'), '--no-first-run',
            '--no-default-browser-check', 'about:blank'
        ) -WindowStyle Hidden
        $browser = $null
        foreach ($attempt in 1..30) {
            try { $browser = Invoke-RestMethod $debugUrl -TimeoutSec 1 } catch {}
            if ($browser.webSocketDebuggerUrl) { break }
            Start-Sleep -Milliseconds 250
        }
    }
    if (!$browser.webSocketDebuggerUrl) { throw 'Dedicated desktop Chrome did not start.' }
    $options = if ($ReuseImages) { @() } else { @('--build') }
    docker compose -f compose.yaml -f compose.windows-chrome.yaml up --wait @options
    if ($LASTEXITCODE -ne 0) { throw 'Docker Compose startup failed.' }
} finally {
    Pop-Location
}
