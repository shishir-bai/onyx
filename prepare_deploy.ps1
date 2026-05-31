param([switch]$SkipPatchCheck)

$ErrorActionPreference = "Stop"
$backendDir = "c:\Users\rmcsh\Documents\baudhikAI\opensource\forks\onyx\backend"
$outputDir = "c:\Users\rmcsh\Documents\baudhikAI\opensource\forks\onyx\deploy_packages"

# Patch registry validation. A failed Re-apply Check almost always means an
# upstream merge dropped one of our patches. Catching it before SFTP avoids
# shipping a broken backend. Skip with -SkipPatchCheck for emergency rebuilds.

if (-not $SkipPatchCheck) {
    Write-Host "=== Patch Registry Check ===" -ForegroundColor Cyan
    $checkScript = "c:\Users\rmcsh\Documents\baudhikAI\opensource\forks\onyx\fork\scripts\check_patches.ps1"
    & $checkScript
    if ($LASTEXITCODE -ne 0) {
        Write-Host "Patch check failed. Re-apply lost patches per fork/governance/PATCHES.md." -ForegroundColor Red
        Write-Host "To bypass for an emergency build: prepare_deploy.ps1 -SkipPatchCheck" -ForegroundColor Yellow
        exit $LASTEXITCODE
    }
    Write-Host ""
}

if (Test-Path $outputDir) { Remove-Item -Recurse -Force $outputDir }
New-Item -ItemType Directory -Path $outputDir | Out-Null

Write-Host "=== Backend Package ===" -ForegroundColor Cyan
$backendStaging = Join-Path $outputDir "backend_staging"
New-Item -ItemType Directory -Path $backendStaging | Out-Null

foreach ($dir in @("alembic", "alembic_tenants", "assets", "ee", "keys", "onyx", "scripts", "shared_configs", "static")) {
    $src = Join-Path $backendDir $dir
    if (Test-Path $src) { Copy-Item -Recurse -Force $src (Join-Path $backendStaging $dir); Write-Host "  $dir/" }
}
foreach ($file in @("alembic.ini", "supervisord.conf")) {
    $src = Join-Path $backendDir $file
    if (Test-Path $src) { Copy-Item -Force $src (Join-Path $backendStaging $file); Write-Host "  $file" }
}
Copy-Item -Recurse -Force (Join-Path $backendDir "requirements") (Join-Path $backendStaging "requirements")
Write-Host "  requirements/"

$backendZip = Join-Path $outputDir "backend_app.zip"
Compress-Archive -Path "$backendStaging\*" -DestinationPath $backendZip -Force
Remove-Item -Recurse -Force $backendStaging

$size = [math]::Round((Get-Item $backendZip).Length/1MB, 1)
Write-Host "Done: backend_app.zip ($size MB)" -ForegroundColor Green
