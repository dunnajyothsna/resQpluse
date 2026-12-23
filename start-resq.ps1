# resQ+ One-Command Windows Startup Script (PowerShell)
# Launches the Flask + SQLite backend (port 5000) and Vite React frontend (port 5173)
# in separate PowerShell windows.

$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
$BackendDir = Join-Path $Root "backend"
$FrontendDir = Join-Path $Root "frontend"

# Ensure SQLite DB is seeded on first run
if (-not (Test-Path (Join-Path $BackendDir "resq.db"))) {
    Write-Host "[resQ+] First run detected — seeding demo SQLite database..." -ForegroundColor Cyan
    Push-Location $BackendDir
    python seed.py --demo
    Pop-Location
}

Write-Host "[resQ+] Starting Flask Backend on http://127.0.0.1:5000 ..." -ForegroundColor Green
Start-Process powershell -ArgumentList "-NoExit", "-Command", "Set-Location '$BackendDir'; python app.py"

Start-Sleep -Seconds 2

Write-Host "[resQ+] Starting React Vite Frontend on http://localhost:5173 ..." -ForegroundColor Green
Start-Process powershell -ArgumentList "-NoExit", "-Command", "Set-Location '$FrontendDir'; npm run dev"

Write-Host "[resQ+] Done! Open http://localhost:5173/login in your browser." -ForegroundColor Yellow
