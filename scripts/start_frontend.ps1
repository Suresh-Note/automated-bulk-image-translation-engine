param([switch]$Docker)
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$projectRoot = Split-Path -Parent $PSScriptRoot
$frontend = Join-Path $projectRoot 'frontend'
$url = 'http://127.0.0.1:3000'

function Test-TranslationFrontend {
    try {
        $health = Invoke-RestMethod -Uri "$url/api/health" -TimeoutSec 5 -ErrorAction Stop
        if ($health.status -ne 'ok') { return $false }
        $page = Invoke-WebRequest -Uri $url -UseBasicParsing -TimeoutSec 5 -ErrorAction Stop
        return $page.StatusCode -eq 200 -and $page.Content -match '<title>Image Translate</title>'
    } catch {
        return $false
    }
}

function Test-FrontendListener {
    $client = [Net.Sockets.TcpClient]::new()
    try {
        return $client.ConnectAsync('127.0.0.1', ([uri]$url).Port).Wait(500) -and $client.Connected
    } catch {
        return $false
    } finally {
        $client.Dispose()
    }
}

function Start-FrontendServer {
    if (-not (Get-Command npm.cmd -ErrorAction SilentlyContinue)) {
        throw 'Install Node.js with npm to start the frontend.'
    }
    $packages = Get-Content -LiteralPath (Join-Path $frontend 'package.json') -Raw | ConvertFrom-Json
    $modules = Join-Path $frontend 'node_modules'
    $missing = @($packages.dependencies.PSObject.Properties.Name) + @($packages.devDependencies.PSObject.Properties.Name) |
        Where-Object { -not (Test-Path -LiteralPath (Join-Path $modules "$_\package.json") -PathType Leaf) }
    if ($missing) {
        $frontendPath = Get-Item -LiteralPath $frontend -Force
        $modulesPath = Get-Item -LiteralPath $modules -Force -ErrorAction SilentlyContinue
        if ($frontendPath.FullName -ne $frontend -or ($frontendPath.Attributes -band [IO.FileAttributes]::ReparsePoint) -or
            ($modulesPath -and ($modulesPath.FullName -ne $modules -or ($modulesPath.Attributes -band [IO.FileAttributes]::ReparsePoint)))) {
            throw 'The frontend dependencies must be installed inside this project folder.'
        }
        Write-Host 'Installing missing frontend dependencies...'
        Push-Location -LiteralPath $frontend
        try {
            & npm.cmd ci --no-audit --no-fund
            if ($LASTEXITCODE -ne 0) { throw 'Could not install the frontend dependencies. Check the npm error above.' }
        } finally {
            Pop-Location
        }
    }

    Write-Output 'Starting the frontend...'
    $logDirectory = Join-Path $projectRoot '.local'
    New-Item -Path $logDirectory -ItemType Directory -Force | Out-Null
    $logPrefix = Join-Path $logDirectory ('frontend-' + [guid]::NewGuid().ToString('N'))
    $startOptions = @{
        FilePath = $env:ComSpec
        ArgumentList = '/d /c npm.cmd run dev -- --port 3000'
        WorkingDirectory = $frontend
        WindowStyle = 'Hidden'
        PassThru = $true
        RedirectStandardOutput = "$logPrefix.stdout.log"
        RedirectStandardError = "$logPrefix.stderr.log"
    }
    $process = Start-Process @startOptions
    $deadline = [datetime]::UtcNow.AddSeconds(45)
    $ready = $false
    do {
        $ready = Test-TranslationFrontend
        if ($ready -or $process.HasExited) { break }
        Start-Sleep -Milliseconds 500
    } while ([datetime]::UtcNow -lt $deadline)
    if (-not $ready) {
        Get-Content -LiteralPath "$logPrefix.stderr.log" -Tail 12 | Write-Host
        throw "The frontend did not become ready at $url. See $logPrefix.stdout.log and $logPrefix.stderr.log."
    }
}

function Start-NativeFrontend {
    & (Join-Path $PSScriptRoot 'start_backend.ps1') -Background
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
    if (Test-TranslationFrontend) { return }
    if (Test-FrontendListener) {
        $deadline = [datetime]::UtcNow.AddSeconds(45)
        while (Test-FrontendListener) {
            if (Test-TranslationFrontend) { return }
            if ([datetime]::UtcNow -ge $deadline) {
                throw "Port 3000 is listening, but Image Translate did not respond at $url. Check the process using port 3000."
            }
            Start-Sleep -Milliseconds 500
        }
    }
    Start-FrontendServer
}

# Serialize startup across repeated clicks while the services are coming online.
$startup = [Threading.Mutex]::new($false, 'Local\ImageTextTranslate.Frontend')
$ownsStartup = $false
try {
    try {
        $ownsStartup = $startup.WaitOne([TimeSpan]::FromMinutes(5))
    } catch [Threading.AbandonedMutexException] {
        $ownsStartup = $true
    }
    if (-not $ownsStartup) { throw 'Another Image Translate launcher is still starting. See its window for progress.' }

    if ($Docker) {
        & (Join-Path $PSScriptRoot 'start_docker.ps1') -ReuseImages
        $binding = docker compose -f (Join-Path $projectRoot 'compose.yaml') port frontend 3000
        if ($LASTEXITCODE -ne 0 -or $binding -notmatch '^127\.0\.0\.1:(\d+)$') {
            throw 'Could not determine the local Docker frontend port.'
        }
        $url = "http://127.0.0.1:$($Matches[1])"
        if (-not (Test-TranslationFrontend)) { throw "Image Translate did not respond at $url." }
    } else {
        Start-NativeFrontend
    }
} finally {
    if ($ownsStartup) { $startup.ReleaseMutex() }
    $startup.Dispose()
}

Write-Output "Opening Image Translate at $url"
$existingWindows = $null
try {
    if (-not ('ImageTranslate.BrowserWindow' -as [type])) {
        Add-Type -Namespace ImageTranslate -Name BrowserWindow -MemberDefinition @'
private delegate bool WindowCallback(IntPtr window, IntPtr state);
[DllImport("user32.dll")] private static extern bool EnumWindows(WindowCallback callback, IntPtr state);
[DllImport("user32.dll")] private static extern bool IsWindowVisible(IntPtr window);
[DllImport("user32.dll")] private static extern bool IsZoomed(IntPtr window);
[DllImport("user32.dll")] private static extern bool ShowWindowAsync(IntPtr window, int command);
[DllImport("user32.dll", CharSet = CharSet.Unicode)]
private static extern int GetWindowText(IntPtr window, System.Text.StringBuilder text, int length);
[DllImport("user32.dll", CharSet = CharSet.Unicode)]
private static extern int GetClassName(IntPtr window, System.Text.StringBuilder text, int length);

public static IntPtr[] FindFrontendWindows() {
    var windows = new System.Collections.Generic.List<IntPtr>();
    EnumWindows(delegate(IntPtr window, IntPtr state) {
        if (!IsWindowVisible(window)) return true;
        var kind = new System.Text.StringBuilder(64);
        GetClassName(window, kind, kind.Capacity);
        if (kind.ToString() != "Chrome_WidgetWin_1" && kind.ToString() != "MozillaWindowClass") return true;
        var title = new System.Text.StringBuilder(256);
        GetWindowText(window, title, title.Capacity);
        if (title.ToString().StartsWith("Image Translate", StringComparison.Ordinal))
            windows.Add(window);
        return true;
    }, IntPtr.Zero);
    return windows.ToArray();
}

public static bool Maximize(IntPtr window) {
    const int SW_MAXIMIZE = 3;
    return IsZoomed(window) || ShowWindowAsync(window, SW_MAXIMIZE);
}
'@
    }
    $existingWindows = @([ImageTranslate.BrowserWindow]::FindFrontendWindows())
} catch {
    Write-Verbose "Using the browser's startup window placement."
}

$programFilesX86 = [Environment]::GetEnvironmentVariable('ProgramFiles(x86)')
$browser = @(
    "$programFilesX86\Microsoft\Edge\Application\msedge.exe"
    "$env:ProgramFiles\Microsoft\Edge\Application\msedge.exe"
    "$env:ProgramFiles\Google\Chrome\Application\chrome.exe"
    "$env:LOCALAPPDATA\Google\Chrome\Application\chrome.exe"
) | Where-Object { Test-Path -LiteralPath $_ -PathType Leaf } | Select-Object -First 1
if ($browser) {
    try {
        Start-Process -FilePath $browser -ArgumentList @('--new-window', '--start-maximized', $url) -WindowStyle Maximized
    } catch {
        Start-Process -FilePath $url -WindowStyle Maximized
    }
} else {
    Start-Process -FilePath $url -WindowStyle Maximized
}

if ($null -ne $existingWindows) {
    # An existing browser process can ignore startup placement on new windows.
    $deadline = [datetime]::UtcNow.AddSeconds(8)
    do {
        foreach ($window in [ImageTranslate.BrowserWindow]::FindFrontendWindows()) {
            if ($window -notin $existingWindows -and [ImageTranslate.BrowserWindow]::Maximize($window)) {
                return
            }
        }
        Start-Sleep -Milliseconds 200
    } while ([datetime]::UtcNow -lt $deadline)
}
