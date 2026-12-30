<#
.SYNOPSIS
    Launch Redeemed Intelligence (FastAPI backend + Vite React frontend).
.DESCRIPTION
    Windows PowerShell 5.1 startup script. Starts uvicorn on 127.0.0.1:8000
    and Vite dev server on 127.0.0.1:5173, and cleanly stops both on exit.
#>
[CmdletBinding()]
param(
    [switch]$Reload,
    [switch]$NoBrowser
)

$ErrorActionPreference = "Stop"

try {
    $Host.UI.RawUI.WindowTitle = "Redeemed Intelligence"
}
catch {
    # Ignore non-interactive hosts without a console window title
}

$RootDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$BackendDir = Join-Path $RootDir "backend"
$FrontendDir = Join-Path $RootDir "frontend"
$VenvPython = Join-Path $BackendDir ".venv\Scripts\python.exe"

if (-not (Test-Path $VenvPython)) {
    Write-Error "Backend virtual environment not found at $VenvPython. Create it with Python 3.13 and install backend\requirements.txt."
    exit 1
}

if (-not (Test-Path (Join-Path $FrontendDir "package.json"))) {
    Write-Error "Frontend package.json not found in $FrontendDir."
    exit 1
}

if (-not (Test-Path (Join-Path $FrontendDir "node_modules"))) {
    Write-Host "[REDEEMED] Installing frontend npm dependencies..." -ForegroundColor Yellow
    Push-Location $FrontendDir
    try {
        npm install
        if ($LASTEXITCODE -ne 0) {
            throw "npm install failed with exit code $LASTEXITCODE"
        }
    }
    finally {
        Pop-Location
    }
}

$npmCmd = (Get-Command npm.cmd -ErrorAction SilentlyContinue)
if (-not $npmCmd) {
    $npmCmd = (Get-Command npm -ErrorAction Stop)
}

$uvicornArgs = @("-m", "uvicorn", "backend.main:app", "--host", "127.0.0.1", "--port", "8000")
if ($Reload) {
    $uvicornArgs += "--reload"
}

# Stop any stale backend (:8000) or frontend (:5173) listeners left over from a previous run
$staleConns = Get-NetTCPConnection -LocalPort 8000,5173 -State Listen -ErrorAction SilentlyContinue
if ($staleConns) {
    $killedAny = $false
    $grouped = $staleConns | Where-Object { $_.OwningProcess -gt 0 -and $_.OwningProcess -ne $PID } | Group-Object -Property OwningProcess
    foreach ($grp in $grouped) {
        $ownerPid = [int]$grp.Name
        $ports = ($grp.Group | Select-Object -ExpandProperty LocalPort -Unique | Sort-Object) -join ", "
        $procInfo = Get-Process -Id $ownerPid -ErrorAction SilentlyContinue
        $procName = if ($procInfo) { $procInfo.ProcessName } else { "unknown" }
        Write-Host "[REDEEMED] Stopping stale listener on port(s) $ports (PID $ownerPid, $procName) from previous run..." -ForegroundColor Yellow
        try {
            taskkill /PID $ownerPid /T /F 2>&1 | Out-Null
        }
        catch {
            Stop-Process -Id $ownerPid -Force -ErrorAction SilentlyContinue
        }
        $killedAny = $true
    }
    if ($killedAny) {
        Start-Sleep -Milliseconds 400
    }
}

$backendProc = $null
$frontendProc = $null

Write-Host "============================================================" -ForegroundColor Yellow
Write-Host "  Redeemed Intelligence — Global OSINT & SIGINT Platform" -ForegroundColor Yellow
Write-Host "  Workspace   : $RootDir" -ForegroundColor Gray
Write-Host "  Backend API : http://127.0.0.1:8000  (docs: /docs)" -ForegroundColor Gray
Write-Host "  Frontend UI : http://127.0.0.1:5173" -ForegroundColor Gray
Write-Host "  Press Ctrl+C to stop both services." -ForegroundColor DarkGray
Write-Host "============================================================" -ForegroundColor Yellow

try {
    $env:PYTHONPATH = $RootDir
    $backendProc = Start-Process -FilePath $VenvPython `
        -ArgumentList $uvicornArgs `
        -WorkingDirectory $RootDir `
        -NoNewWindow `
        -PassThru

    $frontendArgs = @("run", "dev", "--", "--host", "127.0.0.1", "--port", "5173")
    $frontendProc = Start-Process -FilePath $npmCmd.Source `
        -ArgumentList $frontendArgs `
        -WorkingDirectory $FrontendDir `
        -NoNewWindow `
        -PassThru

    if (-not $NoBrowser) {
        Start-Sleep -Seconds 2
        Start-Process "http://127.0.0.1:5173" | Out-Null
    }

    while ($true) {
        Start-Sleep -Milliseconds 500
        if ($backendProc.HasExited) {
            Write-Warning "[REDEEMED] Backend process exited with code $($backendProc.ExitCode)."
            break
        }
        if ($frontendProc.HasExited) {
            Write-Warning "[REDEEMED] Frontend process exited with code $($frontendProc.ExitCode)."
            break
        }
    }
}
finally {
    Write-Host "`n[REDEEMED] Shutting down services..." -ForegroundColor Yellow
    if ($frontendProc -and -not $frontendProc.HasExited) {
        try {
            taskkill /PID $frontendProc.Id /T /F 2>&1 | Out-Null
        }
        catch {
            Stop-Process -Id $frontendProc.Id -Force -ErrorAction SilentlyContinue
        }
    }
    if ($backendProc -and -not $backendProc.HasExited) {
        try {
            taskkill /PID $backendProc.Id /T /F 2>&1 | Out-Null
        }
        catch {
            Stop-Process -Id $backendProc.Id -Force -ErrorAction SilentlyContinue
        }
    }
    Write-Host "[REDEEMED] All services stopped." -ForegroundColor Green
}
