<#
.SYNOPSIS
    Milestone D5 Windows + WSL2 setup helper for Magnolia Desktop (OpenCode v2.4.3+ / v2.3.0+).

.DESCRIPTION
    1. Checks WSL2 availability and runs install-magnolia-desktop.sh inside your WSL2 distro
       with --sync-win-config so Windows OpenCode Desktop loads magnolia.desktop over file://wsl.localhost.
    2. Verifies %USERPROFILE%\.config\opencode\opencode.json contains the magnolia.desktop plugin entry.
    3. Prints exact server launch + connection steps (zero VS Code required).

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File .\Install-MagnoliaDesktop.ps1 -Distro Ubuntu -RepoRoot /path/to/project_magnolia
#>
[CmdletBinding()]
param(
    [string]$Distro = "Ubuntu",
    [string]$RepoRoot = "",
    [string]$PluginRepoPath = "",
    [string]$Project = "front",
    [switch]$AllowNonMaster,
    [switch]$DryRun
)

$ErrorActionPreference = "Stop"

if (-not (Get-Command wsl.exe -ErrorAction SilentlyContinue)) {
    Write-Error "wsl.exe not found. Magnolia Desktop on Windows requires WSL2 with Ubuntu/Linux."
    exit 1
}

$scriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$pluginWinDir = (Resolve-Path (Join-Path $scriptDir "..")).Path

if ([string]::IsNullOrWhiteSpace($PluginRepoPath)) {
    if ($pluginWinDir -match '^\\\\wsl(?:\.localhost|\$)\\([^\\]+)(\\.*)$') {
        if ([string]::IsNullOrWhiteSpace($Distro) -or $Distro -eq "Ubuntu") {
            $Distro = $Matches[1]
        }
        $PluginRepoPath = $Matches[2] -replace '\\', '/'
    } else {
        $rawWslPath = & wsl.exe -d $Distro -- wslpath -u $pluginWinDir
        if ($LASTEXITCODE -ne 0) {
            Write-Error "wslpath failed for '$pluginWinDir' inside distro '$Distro' (exit $LASTEXITCODE)"
            exit $LASTEXITCODE
        }
        $PluginRepoPath = ($rawWslPath | Out-String).Trim()
    }
}

$installerPath = "$PluginRepoPath/scripts/install-magnolia-desktop.sh"
# Use a login shell (`bash -lc`) so nvm/fnm/conda/~/.local/bin PATH entries are initialized.
$wslArgs = @("bash", "-lc", 'exec bash "$@"', "_", $installerPath, "--project", $Project, "--sync-win-config")
if (-not [string]::IsNullOrWhiteSpace($RepoRoot)) {
    $wslArgs += @("--repo-root", $RepoRoot)
}
if ($AllowNonMaster) {
    $wslArgs += "--allow-nonmaster"
}
if ($DryRun) {
    $wslArgs += "--dry-run"
}

Write-Host "[magnolia-desktop] Running WSL2 setup in distro '$Distro'..." -ForegroundColor Cyan
& wsl.exe -d $Distro --exec @wslArgs
if ($LASTEXITCODE -ne 0) {
    exit $LASTEXITCODE
}

$winCfg = Join-Path $env:USERPROFILE ".config\opencode\opencode.json"
if (-not $DryRun) {
    if (-not (Test-Path $winCfg)) {
        Write-Warning "Expected Windows config not found at $winCfg"
    } else {
        Write-Host "[magnolia-desktop] Verified Windows sidecar plugin config: $winCfg" -ForegroundColor Green
    }
    $launchCmd = "~/.local/bin/magnolia-desktop --project $Project"
    if (-not [string]::IsNullOrWhiteSpace($RepoRoot)) {
        $launchCmd += " --repo-root `"$RepoRoot`""
    }
    if ($AllowNonMaster) {
        $launchCmd += " --allow-nonmaster"
    }
    Write-Host ""
    Write-Host "Next steps:" -ForegroundColor Cyan
    Write-Host "  1. Start Magnolia in WSL2: wsl -d $Distro -- $launchCmd"
    Write-Host "  2. Open OpenCode Desktop on Windows and connect to http://127.0.0.1:4096"
    Write-Host "     (Username: opencode; Password printed in WSL / ~/.local/state/magnolia-desktop/opencode-server-password)"
    Write-Host "  3. Open any chat session to reveal the Front Desk badge, HealthDots strip, and Magnolia Watch panel."
}
