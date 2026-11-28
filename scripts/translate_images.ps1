# ============================================================
#  Image Text Translate -- Fully Automatic One-Click Runner
#  Run translate_images.cmd batch to translate the input folder.
# ============================================================
$ErrorActionPreference = 'Stop'

function Write-Step([string]$text) {
    Write-Host ""
    Write-Host "  >> $text" -ForegroundColor Cyan
}

function Write-OK([string]$text) {
    Write-Host "     [OK] $text" -ForegroundColor Green
}

function Write-Info([string]$text) {
    Write-Host "     $text" -ForegroundColor Gray
}

$projectRoot = Split-Path -Parent $PSScriptRoot
Push-Location -LiteralPath $projectRoot
try {
    Write-Host ""
    Write-Host "============================================" -ForegroundColor Yellow
    Write-Host "   IMAGE TEXT TRANSLATE -- AUTO RUNNER" -ForegroundColor Yellow
    Write-Host "============================================" -ForegroundColor Yellow

    # ---- Read settings ----
    $python = Join-Path $projectRoot '.venv\Scripts\python.exe'
    if (-not (Test-Path -LiteralPath $python -PathType Leaf)) {
        throw "Virtual environment not found. Run:  py -3.13 -m venv .venv  then  .\.venv\Scripts\python.exe -m pip install -r requirements.txt"
    }

    $configJson = & $python -B -c 'import json; from backend.config import SETTINGS; print(json.dumps(dict(port=SETTINGS.backend_port, data_dir=str(SETTINGS.data_dir), chrome_cdp=int(SETTINGS.chrome_cdp))))'
    if ($LASTEXITCODE -ne 0) { throw 'Could not read backend settings from config.py.' }
    $config = $configJson | ConvertFrom-Json
    $api = "http://127.0.0.1:$($config.port)"
    $inputFolder   = Join-Path $config.data_dir 'input'
    $resultsFolder = Join-Path $config.data_dir 'translated_png'

    # ==================================================
    # STEP 1 -- Start Chrome (only when CDP mode is on)
    # ==================================================
    Write-Step "STEP 1 -- Browser"
    if ($config.chrome_cdp -eq 1) {
        $debugUrl    = 'http://127.0.0.1:9222/json/version'
        $chromeReady = $false
        try {
            $info = Invoke-RestMethod -Uri $debugUrl -TimeoutSec 2 -ErrorAction Stop
            if ($info.webSocketDebuggerUrl) { $chromeReady = $true }
        } catch { }

        if ($chromeReady) {
            Write-OK "Chrome is already running on port 9222."
        } else {
            Write-Info "Launching Chrome with remote debugging on port 9222..."
            $profileDir = Join-Path $projectRoot '.local\translate-chrome'
            $chromePath = "$env:ProgramFiles\Google\Chrome\Application\chrome.exe"
            if (-not (Test-Path $chromePath)) {
                $chromePath = "$env:LOCALAPPDATA\Google\Chrome\Application\chrome.exe"
            }
            if (-not (Test-Path $chromePath)) {
                throw "Chrome not found. Install Google Chrome or set TRANSLATION_CHROME_CDP=false in .env to use Firefox."
            }
            $chromeArgs = @(
                '--remote-debugging-address=127.0.0.1',
                '--remote-debugging-port=9222',
                "--user-data-dir=`"$profileDir`"",
                '--no-first-run',
                '--no-default-browser-check',
                '--start-maximized',
                'about:blank'
            )
            Start-Process -FilePath $chromePath -ArgumentList $chromeArgs -ErrorAction Stop

            Write-Info "Waiting for Chrome to be ready..."
            $deadline = [datetime]::UtcNow.AddSeconds(20)
            while ([datetime]::UtcNow -lt $deadline) {
                try {
                    $info = Invoke-RestMethod -Uri $debugUrl -TimeoutSec 1 -ErrorAction Stop
                    if ($info.webSocketDebuggerUrl) { $chromeReady = $true; break }
                } catch { }
                Start-Sleep -Milliseconds 500
            }
            if (-not $chromeReady) {
                throw "Chrome did not become ready within 20 seconds. Check Chrome installation."
            }
            Write-OK "Chrome is ready."
        }
    } else {
        Write-OK "Using Firefox (Playwright). No Chrome needed."
    }

    # ==================================================
    # STEP 2 -- Start the backend (auto, in background)
    # ==================================================
    Write-Step "STEP 2 -- Backend API"
    & (Join-Path $PSScriptRoot 'start_backend.ps1') -Background
    if ($LASTEXITCODE -ne 0) { throw "Backend failed to start. Check .local\ logs for details." }
    Write-OK "Backend is running at $api"

    # ==================================================
    # STEP 3 -- Scan input folder
    # ==================================================
    Write-Step "STEP 3 -- Scanning input folder"
    $inputs = Invoke-RestMethod -Uri "$api/inputs" -TimeoutSec 15
    $files  = @($inputs.files)

    if ($files.Count -eq 0) {
        [IO.Directory]::CreateDirectory($resultsFolder) | Out-Null
        Write-Host ""
        Write-Host "  No images found in: $inputFolder" -ForegroundColor Yellow
        Write-Host "  Add JPG, JPEG, PNG or WebP files and double-click this script again." -ForegroundColor Yellow
        exit 0
    }
    if ($files.Count -gt $inputs.max_batch_size) {
        throw "Found $($files.Count) images but max batch size is $($inputs.max_batch_size). Remove extra files from input\."
    }
    Write-OK "Found $($files.Count) image(s) ready for translation."

    # ==================================================
    # STEP 4 -- Submit batch for translation
    # ==================================================
    Write-Step "STEP 4 -- Submitting translation batch"
    $body  = @{ files = $files; source_language = 'auto'; target_language = 'en' } | ConvertTo-Json -Compress
    $batch = Invoke-RestMethod -Method Post -Uri "$api/batches" -ContentType 'application/json; charset=utf-8' -Body $body -TimeoutSec 120
    $batchUrl = "$api/batches/$($batch.id)"
    Write-OK "Batch ID: $($batch.id)"
    Write-Info "Track progress: $batchUrl"

    # ==================================================
    # STEP 5 -- Poll until all images are processed
    # ==================================================
    Write-Step "STEP 5 -- Translating images (this may take a while...)"
    $lastProgress = ''
    while ($true) {
        $counts   = $batch.counts
        $finished = $batch.total - $counts.pending - $counts.running
        $bar      = "[$finished/$($batch.total)] pending=$($counts.pending) running=$($counts.running) review=$($counts.needs_review) failed=$($counts.failed)"
        if ($bar -ne $lastProgress) {
            Write-Host "     $bar" -ForegroundColor DarkCyan
            $lastProgress = $bar
        }
        if (-not $batch.poll) { break }
        Start-Sleep -Seconds 5
        $batch = Invoke-RestMethod -Uri $batchUrl -TimeoutSec 15
    }
    Write-Info "Batch status: $($batch.status)"

    # ==================================================
    # STEP 6 -- Export PNG copies and open results folder
    # ==================================================
    Write-Step "STEP 6 -- Exporting translated PNGs"
    $pngCount = & $python -B -m backend.export_png $batch.id
    if ($LASTEXITCODE -ne 0) { throw "PNG export failed for batch $($batch.id). See the error above." }
    Write-OK "Exported $pngCount PNG(s) to: $resultsFolder"

    if ([int]$pngCount -gt 0) {
        Write-Info "Opening results folder..."
        Invoke-Item -LiteralPath $resultsFolder
    }

    # ==================================================
    # FINAL SUMMARY
    # ==================================================
    $batch  = Invoke-RestMethod -Uri $batchUrl -TimeoutSec 15
    $counts = $batch.counts
    Write-Host ""
    Write-Host "============================================" -ForegroundColor Yellow
    Write-Host "   DONE -- SUMMARY" -ForegroundColor Yellow
    Write-Host "============================================" -ForegroundColor Yellow
    Write-Host "  Batch ID   : $($batch.id)" -ForegroundColor White
    Write-Host "  Status     : $($batch.status)" -ForegroundColor White
    Write-Host "  To review  : $($counts.needs_review)" -ForegroundColor White
    Write-Host "  Succeeded  : $($counts.succeeded)" -ForegroundColor Green
    Write-Host "  Reused     : $($counts.reused)" -ForegroundColor Green
    if ($counts.failed -gt 0) {
        Write-Host "  Failed     : $($counts.failed)" -ForegroundColor Red
    } else {
        Write-Host "  Failed     : 0" -ForegroundColor Green
    }
    Write-Host "  CSV Report : $($batch.links.report_csv)" -ForegroundColor Gray
    if ($batch.links.zip) {
        Write-Host "  ZIP        : $($batch.links.zip)" -ForegroundColor Gray
    }
    Write-Host ""

    $blocked = $batch.status -in @('queued', 'running') -and $batch.provider_pause
    if ($batch.status -eq 'paused' -or $blocked) {
        $reason = if ($batch.pause_reason) { $batch.pause_reason } else { $batch.provider_pause.pause_reason }
        Write-Warning "Batch is paused: $reason"
        exit 1
    }
    if ($counts.failed -gt 0) { exit 1 }
    exit 0

} catch {
    Write-Host ""
    Write-Host "  [ERROR] $($_.Exception.Message)" -ForegroundColor Red
    Write-Host ""
    exit 1
} finally {
    Pop-Location
}
