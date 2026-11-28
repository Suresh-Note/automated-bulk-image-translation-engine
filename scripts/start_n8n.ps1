$n8n = Get-Command -Name n8n.cmd -CommandType Application -ErrorAction SilentlyContinue
if (-not $n8n) {
    throw 'Install n8n with npm.cmd install --global n8n@2.'
}

$port = if ($env:N8N_PORT) { $env:N8N_PORT } else { '5678' }
if ($port -notmatch '^\d{1,5}$' -or [int]$port -lt 1 -or [int]$port -gt 65535) { throw 'Check N8N_PORT.' }
$url = "http://127.0.0.1:$port"
$listeners = netstat.exe -ano | Select-String "^\s*TCP\s+(\S+):$port\s+\S+\s+LISTENING\b"
foreach ($listener in $listeners) {
    if ($listener.Matches.Groups[1].Value -notin @('127.0.0.1', '[::1]')) {
        throw "The process on port $port is listening outside loopback. Stop it before starting this project's n8n."
    }
}
$readiness = $null
try {
    $readiness = Invoke-RestMethod -Uri "$url/healthz/readiness" -TimeoutSec 2 -ErrorAction Stop
} catch {
    # Start n8n below when no ready editor responds.
}
if ($readiness.status -eq 'ok') {
    Write-Output "n8n is already running at $url."
    return
}

$previousListenAddress = $env:N8N_LISTEN_ADDRESS
$previousUserFolder = $env:N8N_USER_FOLDER
try {
    $env:N8N_LISTEN_ADDRESS = '127.0.0.1'
    if (-not $env:N8N_USER_FOLDER) {
        $projectRoot = Split-Path -Parent $PSScriptRoot
        $projectFolder = Join-Path $projectRoot '.local'
        $existingProject = Test-Path -LiteralPath (Join-Path $projectFolder '.n8n/database.sqlite') -PathType Leaf
        $existingDefault = Test-Path -LiteralPath (Join-Path $env:USERPROFILE '.n8n/database.sqlite') -PathType Leaf
        if ($existingProject -or -not $existingDefault) {
            $env:N8N_USER_FOLDER = $projectFolder
        }
    }
    & $n8n.Source start
    exit $LASTEXITCODE
} finally {
    $env:N8N_LISTEN_ADDRESS = $previousListenAddress
    $env:N8N_USER_FOLDER = $previousUserFolder
}
