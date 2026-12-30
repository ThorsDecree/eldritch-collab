[CmdletBinding()]
param(
    [switch]$PlanOnly,
    [ValidateRange(0, 65535)]
    [int]$WindowsBuildOverride = 0
)

$ErrorActionPreference = "Stop"
$TestedPythonVersions = @("3.11", "3.14")
$PythonManagerAppInstaller = "https://www.python.org/ftp/python/pymanager/pymanager.appinstaller"
$PythonManagerWingetId = "9NQ7512CXL7T"
$PythonManagerMinimumBuild = 19044
$GitForWindowsUrl = "https://git-scm.com/download/win"

function Get-WindowsBuild {
    param([int]$Override = 0)

    if ($Override -gt 0) { return $Override }
    try {
        $currentVersion = Get-ItemProperty -LiteralPath "HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion" -ErrorAction Stop
        foreach ($name in @("CurrentBuildNumber", "CurrentBuild")) {
            $value = $currentVersion.$name
            if ("$value" -match "^\d+$") { return [int]$value }
        }
    } catch { }
    try { return [Environment]::OSVersion.Version.Build } catch { return 0 }
}

function Test-SupportedPython {
    param([Parameter(Mandatory = $true)][string]$Version)

    $manager = Get-Command -Name "pymanager.exe" -ErrorAction SilentlyContinue | Select-Object -First 1
    $launchers = @(Get-Command -Name "py.exe" -All -ErrorAction SilentlyContinue)
    if ($manager) {
        # Listing is local-only unless --online is supplied. Never probe an absent
        # version by launching it: a clean Python Manager may install on demand.
        $listing = & $manager.Source "list" "--format=json" 2>&1
        $listingExitCode = $LASTEXITCODE
    } elseif ($launchers.Count -gt 0) {
        # The legacy launcher's installed-runtime listing does not download runtimes.
        $listing = & $launchers[0].Source "-0p" 2>&1
        $listingExitCode = $LASTEXITCODE
    } else {
        return $false
    }
    $versionPattern = "(?<!\d)$([regex]::Escape($Version))(?:\.\d+)?"
    if ($listingExitCode -ne 0 -or ($listing -join "`n") -notmatch $versionPattern) {
        return $false
    }

    $probe = 'import sys,venv,ensurepip; print(sys.version_info.major,sys.version_info.minor,sep=chr(46))'
    foreach ($launcher in $launchers) {
        $output = & $launcher.Source "-$Version" "-c" $probe 2>&1
        $exitCode = $LASTEXITCODE
        $lines = @($output | ForEach-Object { "$($_)".Trim() } | Where-Object { $_ })
        if ($exitCode -eq 0 -and $lines.Count -gt 0 -and $lines[$lines.Count - 1] -ceq $Version) {
            return $true
        }
    }
    if ($launchers.Count -eq 0 -and $manager) {
        $output = & $manager.Source "exec" "-$Version" "-c" $probe 2>&1
        $exitCode = $LASTEXITCODE
        $lines = @($output | ForEach-Object { "$($_)".Trim() } | Where-Object { $_ })
        if ($exitCode -eq 0 -and $lines.Count -gt 0 -and $lines[$lines.Count - 1] -ceq $Version) {
            return $true
        }
    }
    return $false
}

function Get-GitStatus {
    $git = Get-Command -Name "git.exe" -ErrorAction SilentlyContinue | Select-Object -First 1
    if (!$git) { return [pscustomobject]@{ Available = $false; Version = $null } }
    $output = & $git.Source "--version" 2>&1
    if ($LASTEXITCODE -ne 0 -or "$output" -notmatch "^git version [0-9]+\.[0-9]+") {
        return [pscustomobject]@{ Available = $false; Version = $null }
    }
    return [pscustomobject]@{ Available = $true; Version = "$output".Trim() }
}

function Get-PreparationPlan {
    param([Parameter(Mandatory = $true)][int]$WindowsBuild)

    $installedVersions = @()
    $missingVersions = @()
    foreach ($version in $TestedPythonVersions) {
        if (Test-SupportedPython -Version $version) { $installedVersions += $version }
        else { $missingVersions += $version }
    }
    $pythonManager = Get-Command -Name "pymanager.exe" -ErrorAction SilentlyContinue | Select-Object -First 1
    $winget = Get-Command -Name "winget.exe" -ErrorAction SilentlyContinue | Select-Object -First 1
    $git = Get-GitStatus
    $actions = @()
    $pythonRouteBlocked = $missingVersions.Count -gt 0 -and $WindowsBuild -lt $PythonManagerMinimumBuild
    if ($pythonRouteBlocked) {
        $actions += [ordered]@{
            id = "python-windows-build"
            automatic = $false
            route = "windows-update"
            observed_build = $WindowsBuild
            minimum_build = $PythonManagerMinimumBuild
        }
    } else {
        if ($missingVersions.Count -gt 0 -and !$pythonManager) {
            $managerRoute = if ($winget) { "winget" } else { "python_org_appinstaller" }
            $actions += [ordered]@{ id = "python-install-manager"; automatic = $true; route = $managerRoute }
        }
        foreach ($version in $missingVersions) {
            $actions += [ordered]@{ id = "python-$version"; automatic = $true; route = "python-install-manager" }
        }
    }
    if (!$git.Available) {
        $actions += [ordered]@{
            id = "git-for-windows"
            automatic = [bool]$winget
            route = if ($winget) { "winget-user-scope" } else { "official-manual-handoff" }
        }
    }
    $status = if ($actions.Count -eq 0) { "ready" }
        elseif (@($actions | Where-Object { !$_.automatic }).Count -gt 0) { "needs_manual_step" }
        else { "needs_preparation" }
    return [ordered]@{
        schema_version = "vestigia.manager.prerequisite-plan.v0.1"
        status = $status
        windows_build = $WindowsBuild
        python_install_manager_minimum_build = $PythonManagerMinimumBuild
        target_python_versions = $TestedPythonVersions
        available_python_versions = $installedVersions
        missing_python_versions = $missingVersions
        python_install_manager_available = [bool]$pythonManager
        git_available = [bool]$git.Available
        git_version = $git.Version
        winget_available = [bool]$winget
        requires_user_consent_before_install = $true
        actions = $actions
    }
}

function Add-CurrentUserAndMachinePath {
    $pathEntries = @($env:Path -split ";")
    foreach ($scope in @("User", "Machine")) {
        $configuredPath = [Environment]::GetEnvironmentVariable("Path", $scope)
        foreach ($entry in @("$configuredPath" -split ";")) {
            if ($entry -and $pathEntries -notcontains $entry) { $pathEntries += $entry }
        }
    }
    $env:Path = $pathEntries -join ";"
}

function Invoke-WinGetInstall {
    param(
        [Parameter(Mandatory = $true)][string]$PackageId,
        [switch]$UserScope
    )
    $winget = Get-Command -Name "winget.exe" -ErrorAction SilentlyContinue | Select-Object -First 1
    if (!$winget) { throw "WinGet is no longer available. Reopen Prepare-VESTIGIA.cmd and review the manual next step." }
    $arguments = @("install", "--id", $PackageId, "--exact", "--accept-package-agreements", "--accept-source-agreements", "--disable-interactivity")
    if ($UserScope) { $arguments += @("--scope", "user") }
    & $winget.Source @arguments | Out-Host
    $exitCode = $LASTEXITCODE
    if ($exitCode -ne 0) { throw "WinGet could not install package $PackageId (exit code $exitCode)." }
}

function Install-PythonManager {
    $winget = Get-Command -Name "winget.exe" -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($winget) {
        Write-Host "Installing the Python Install Manager with WinGet..."
        Invoke-WinGetInstall -PackageId $PythonManagerWingetId
    } else {
        Write-Host "Installing the Python Install Manager from python.org..."
        Add-AppxPackage -AppInstallerFile $PythonManagerAppInstaller | Out-Null
    }
    Add-CurrentUserAndMachinePath
    $manager = Get-Command -Name "pymanager.exe" -ErrorAction SilentlyContinue | Select-Object -First 1
    if (!$manager) {
        throw "The Python Install Manager finished installing but pymanager.exe is not available in this session. Close and reopen Prepare-VESTIGIA.cmd, then retry."
    }
    return $manager
}

function Invoke-PrerequisitePreparation {
    param([Parameter(Mandatory = $true)]$Plan)
    $pythonBuildAction = @($Plan.actions | Where-Object { $_.id -eq "python-windows-build" })
    $pythonRouteBlocked = $pythonBuildAction.Count -gt 0
    $manager = Get-Command -Name "pymanager.exe" -ErrorAction SilentlyContinue | Select-Object -First 1
    if (!$pythonRouteBlocked -and $Plan.missing_python_versions.Count -gt 0 -and !$manager) { $manager = Install-PythonManager }
    if (!$pythonRouteBlocked) {
        foreach ($version in $Plan.missing_python_versions) {
            if (Test-SupportedPython -Version $version) {
                continue
            }
            Write-Host "Installing Python $version for this Windows user..."
            & $manager.Source "install" $version | Out-Host
            $exitCode = $LASTEXITCODE
            if ($exitCode -ne 0) {
                throw "The Python Install Manager could not install Python $version (exit code $exitCode)."
            }
        }
    } else {
        Write-Host "Skipping Python installation because this Windows build is below the Python Install Manager minimum."
    }
    if (!$Plan.git_available -and $Plan.winget_available) {
        Write-Host "Installing Git for Windows for this user with WinGet..."
        Invoke-WinGetInstall -PackageId "Git.Git" -UserScope
    } elseif (!$Plan.git_available) {
        Write-Host "WinGet is not available, so Git cannot be installed automatically here."
        Write-Host "Opening the official Git for Windows download page: $GitForWindowsUrl"
        try { Start-Process -FilePath $GitForWindowsUrl | Out-Null }
        catch { Write-Host "Open this page in a browser to install Git for Windows: $GitForWindowsUrl" }
    }
    Add-CurrentUserAndMachinePath
    $remainingPython = @($TestedPythonVersions | Where-Object { !(Test-SupportedPython -Version $_) })
    $gitAfter = Get-GitStatus
    if ($remainingPython.Count -gt 0) {
        if ($pythonRouteBlocked) {
            $buildDescription = if ($Plan.windows_build -gt 0) { "build $($Plan.windows_build)" } else { "an unknown Windows build" }
            Write-Host "Python $($remainingPython -join ' and ') still needs installation, but $buildDescription is below the Python Install Manager minimum build $($Plan.python_install_manager_minimum_build)."
            Write-Host "Update to a currently supported Windows release and rerun Prepare-VESTIGIA.cmd. This helper will not install an outdated standalone Python 3.11 build."
        } else {
            Write-Host "Python $($remainingPython -join ' and ') still needs attention. Check the Python Install Manager output, then rerun Prepare-VESTIGIA.cmd."
        }
    }
    if (!$gitAfter.Available) {
        if (!$Plan.winget_available) {
            Write-Host "Finish the Git for Windows installer, then rerun Prepare-VESTIGIA.cmd to verify it."
        } else {
            Write-Host "Git for Windows is still unavailable after WinGet finished. Reopen a terminal and rerun Prepare-VESTIGIA.cmd."
        }
    }
    if ($remainingPython.Count -gt 0 -or !$gitAfter.Available) { return $false }
    return $true
}

try {
    if ($WindowsBuildOverride -gt 0 -and !$PlanOnly) {
        throw "WindowsBuildOverride is available only with PlanOnly."
    }
    $windowsBuild = Get-WindowsBuild -Override $WindowsBuildOverride
    $plan = Get-PreparationPlan -WindowsBuild $windowsBuild
    if ($PlanOnly) {
        $plan | ConvertTo-Json -Depth 6 -Compress
        exit 0
    }
    Write-Host ""
    Write-Host "VESTIGIA prerequisite preparation"
    Write-Host "Windows build: $($plan.windows_build)"
    Write-Host "Python 3.11: $(if ($plan.available_python_versions -contains '3.11') { 'ready' } else { 'needs installation' })"
    Write-Host "Python 3.14: $(if ($plan.available_python_versions -contains '3.14') { 'ready' } else { 'needs installation' })"
    Write-Host "Git:         $(if ($plan.git_available) { $plan.git_version } else { 'not found' })"
    if ($plan.status -eq "ready") {
        Write-Host "All Manager prerequisites are ready. Next, run Start-VESTIGIA-Manager.cmd."
        exit 0
    }
    Write-Host ""
    Write-Host "Planned changes:"
    foreach ($action in $plan.actions) {
        switch ($action.id) {
            "python-install-manager" {
                if ($action.route -eq "winget") { Write-Host "  - Install the Python Install Manager with WinGet." }
                else { Write-Host "  - Install the Python Install Manager from the official python.org AppInstaller." }
            }
            "python-3.11" { Write-Host "  - Install Python 3.11 for this Windows user." }
            "python-3.14" { Write-Host "  - Install Python 3.14 for this Windows user." }
            "python-windows-build" {
                if ($action.observed_build -gt 0) {
                    Write-Host "  - Python installation is blocked: this computer reports Windows build $($action.observed_build), but the Python Install Manager needs build $($action.minimum_build) or later."
                } else {
                    Write-Host "  - Python installation is blocked: the Windows build could not be detected, so the Python Manager route cannot be verified."
                }
                Write-Host "  - Update to a currently supported Windows release, then rerun. No Python installer will be attempted."
            }
            "git-for-windows" {
                if ($action.automatic) { Write-Host "  - Install Git for Windows for this user with WinGet." }
                else { Write-Host "  - Open Git's official download page for a manual install; no installer will be run automatically." }
            }
        }
    }
    Write-Host ""
    Write-Host "This does not replace system Python or modify Runtime environments, Homes, credentials, or services."
    $confirmation = Read-Host "Install the listed prerequisites now? [y/N]"
    if ($confirmation -notmatch "^(?i:y|yes)$") {
        Write-Host "Cancelled. No prerequisite installation was started."
        exit 0
    }
    $ready = Invoke-PrerequisitePreparation -Plan $plan
    if (!$ready) { exit 2 }
    Write-Host ""
    Write-Host "Python 3.11, Python 3.14, and Git are ready."
    Write-Host "Next, run Start-VESTIGIA-Manager.cmd from this folder."
    exit 0
} catch {
    [Console]::Error.WriteLine("Preparation stopped: $($_.Exception.Message)")
    [Console]::Error.WriteLine("No existing Runtime/MCP environment, Home, credential, or service was removed or replaced.")
    exit 1
}
