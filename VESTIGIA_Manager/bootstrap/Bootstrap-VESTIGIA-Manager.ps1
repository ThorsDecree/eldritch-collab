[CmdletBinding()]
param(
    [string]$InstallRoot,
    [string]$StateRoot,
    [switch]$SkipLaunch
)

$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"
$script:FailureMessage = $null
$script:Receipt = [ordered]@{
    schema_version = "vestigia.manager-bootstrap-receipt.v0.1"
    bootstrap_version = "0.1.0"
    status = "running"
    phase = "starting"
    artifact = [ordered]@{
        package_name = $null
        package_version = $null
        source_commit = $null
        wheel_filename = $null
        wheel_sha256 = $null
    }
    prerequisites = [ordered]@{
        python_executable = $null
        python_version = $null
        git_executable = $null
        git_version = $null
    }
    install_root = $null
    completed_stages = @()
    failure_detail = $null
    next_step = "Review this receipt if the bootstrap stops."
    updated_at = $null
}

if (!$InstallRoot) {
    $InstallRoot = Join-Path $env:LOCALAPPDATA "VESTIGIA\Manager"
}
if (!$StateRoot) {
    $StateRoot = Join-Path $env:LOCALAPPDATA "VESTIGIA\ManagerBootstrap"
}
$InstallRoot = [IO.Path]::GetFullPath($InstallRoot)
$StateRoot = [IO.Path]::GetFullPath($StateRoot)
$script:ReceiptPath = Join-Path $StateRoot "bootstrap-receipt.json"
$script:Receipt.install_root = $InstallRoot

function Save-BootstrapReceipt {
    $script:Receipt.updated_at = [DateTime]::UtcNow.ToString("o")
    [IO.Directory]::CreateDirectory($StateRoot) | Out-Null
    $temporary = $script:ReceiptPath + "." + $PID + ".tmp"
    $json = $script:Receipt | ConvertTo-Json -Depth 8
    $encoding = [System.Text.UTF8Encoding]::new($false)
    [IO.File]::WriteAllText($temporary, $json + [Environment]::NewLine, $encoding)
    Move-Item -LiteralPath $temporary -Destination $script:ReceiptPath -Force
}

function Get-Sha256Lower {
    param([Parameter(Mandatory = $true)][string]$Path)

    $algorithm = [System.Security.Cryptography.SHA256]::Create()
    $stream = [IO.File]::OpenRead($Path)
    try {
        $digest = $algorithm.ComputeHash($stream)
        return [BitConverter]::ToString($digest).Replace("-", "").ToLowerInvariant()
    } finally {
        $stream.Dispose()
        $algorithm.Dispose()
    }
}

function Stop-Bootstrap {
    param(
        [Parameter(Mandatory = $true)][string]$Message,
        [Parameter(Mandatory = $true)][string]$NextStep
    )
    $script:FailureMessage = $Message
    $script:Receipt.status = "failed"
    $script:Receipt.phase = "stopped_safely"
    $script:Receipt.next_step = $NextStep
    Save-BootstrapReceipt
    throw [InvalidOperationException]::new($Message)
}

function Get-VerifiedPython {
    param([string[]]$TestedVersions)

    $probe = 'import sys,venv,ensurepip; print(sys.executable); print(sys.version_info.major,sys.version_info.minor,sep=chr(46))'
    $launcher = Get-Command -Name "py.exe" -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($launcher) {
        foreach ($version in $TestedVersions) {
            $output = & $launcher.Source "-$version" "-c" $probe 2>&1
            $exitCode = $LASTEXITCODE
            $probeLines = @($output | ForEach-Object { "$($_)".Trim() } | Where-Object { $_ })
            if ($exitCode -eq 0 -and $probeLines.Count -ge 2) {
                $executable = $probeLines[0]
                $detectedVersion = $probeLines[$probeLines.Count - 1]
                if ($detectedVersion -eq $version -and (Test-Path -LiteralPath $executable -PathType Leaf)) {
                    return [pscustomobject]@{
                        Command = $launcher.Source
                        PrefixArgs = @("-$version")
                        Executable = $executable
                        Version = $detectedVersion
                    }
                }
            }
        }
    }

    $candidates = @(Get-Command -Name "python.exe" -All -ErrorAction SilentlyContinue)
    foreach ($candidate in $candidates) {
        $output = & $candidate.Source "-c" $probe 2>&1
        $exitCode = $LASTEXITCODE
        $probeLines = @($output | ForEach-Object { "$($_)".Trim() } | Where-Object { $_ })
        if ($exitCode -ne 0 -or $probeLines.Count -lt 2) { continue }
        $executable = $probeLines[0]
        $detectedVersion = $probeLines[$probeLines.Count - 1]
        if ($detectedVersion -in $TestedVersions -and (Test-Path -LiteralPath $executable -PathType Leaf)) {
            return [pscustomobject]@{
                Command = $candidate.Source
                PrefixArgs = @()
                Executable = $executable
                Version = $detectedVersion
            }
        }
    }
    return $null
}

function Invoke-Python {
    param(
        [Parameter(Mandatory = $true)]$Python,
        [Parameter(Mandatory = $true)][string[]]$Arguments
    )
    $combined = @($Python.PrefixArgs) + @($Arguments)
    & $Python.Command @combined
    return $LASTEXITCODE
}

function Write-AtomicJson {
    param(
        [Parameter(Mandatory = $true)][string]$Path,
        [Parameter(Mandatory = $true)]$Value
    )
    $temporary = $Path + "." + $PID + ".tmp"
    $json = $Value | ConvertTo-Json -Depth 8
    $encoding = [System.Text.UTF8Encoding]::new($false)
    [IO.File]::WriteAllText($temporary, $json + [Environment]::NewLine, $encoding)
    Move-Item -LiteralPath $temporary -Destination $Path -Force
}

function Start-ManagerUi {
    param([Parameter(Mandatory = $true)][string]$PythonPath)
    if ($SkipLaunch) {
        Write-Host "The isolated Manager is verified. The browser handoff was skipped for acceptance testing."
        return 0
    }
    Write-Host "Opening the guided installer on this computer. Leave this window open while it runs."
    & $PythonPath -m vestigia_manager ui
    return $LASTEXITCODE
}

try {
    Save-BootstrapReceipt

    $manifestPath = Join-Path $PSScriptRoot "manager-bootstrap.json"
    if (!(Test-Path -LiteralPath $manifestPath -PathType Leaf)) {
        Stop-Bootstrap "The Manager bootstrap manifest is missing from this bundle." "Download or restore the complete bootstrap bundle, then run Start-VESTIGIA-Manager.cmd again."
    }
    try {
        $manifest = Get-Content -LiteralPath $manifestPath -Raw -Encoding UTF8 | ConvertFrom-Json
    } catch {
        Stop-Bootstrap "The Manager bootstrap manifest could not be read." "Preserve this bundle and download a complete bootstrap bundle again."
    }
    $testedVersions = @($manifest.tested_python_versions)
    if ($manifest.schema_version -ne "vestigia.manager-bootstrap-bundle.v0.1" -or
        $manifest.package_name -ne "vestigia-manager" -or
        $manifest.source_commit -notmatch "^[0-9a-f]{40}$" -or
        $manifest.package_version -notmatch "^[0-9A-Za-z.+!-]+$" -or
        $manifest.wheel_filename -notmatch "^vestigia_manager-[0-9A-Za-z.+!-]+-py3-none-any\.whl$" -or
        $manifest.wheel_sha256 -notmatch "^[0-9a-f]{64}$" -or
        ($testedVersions -join ",") -cne "3.11,3.14") {
        Stop-Bootstrap "The Manager bootstrap manifest is incomplete or unsupported." "Preserve this bundle and obtain a reviewed bootstrap artifact."
    }
    $wheelPath = Join-Path $PSScriptRoot $manifest.wheel_filename
    if (!(Test-Path -LiteralPath $wheelPath -PathType Leaf)) {
        Stop-Bootstrap "The Manager package wheel is missing from this bootstrap bundle." "Restore the complete bundle. The bootstrap did not install or replace the Manager."
    }
    $wheelHash = Get-Sha256Lower -Path $wheelPath
    if ($wheelHash -ne $manifest.wheel_sha256) {
        Stop-Bootstrap "The Manager package checksum does not match the bundle manifest." "Do not use this bundle. Download the complete CI bootstrap artifact again."
    }
    $script:Receipt.artifact.package_name = $manifest.package_name
    $script:Receipt.artifact.package_version = $manifest.package_version
    $script:Receipt.artifact.source_commit = $manifest.source_commit
    $script:Receipt.artifact.wheel_filename = $manifest.wheel_filename
    $script:Receipt.artifact.wheel_sha256 = $wheelHash
    $script:Receipt.completed_stages += "wheel-checksum-verified"
    $script:Receipt.phase = "discovering-prerequisites"
    Save-BootstrapReceipt

    $python = Get-VerifiedPython -TestedVersions $testedVersions
    if (!$python) {
        Stop-Bootstrap "No supported Python interpreter with venv and ensurepip was found. This Manager bundle is tested with Python $($testedVersions -join ' and ')." "Run Prepare-VESTIGIA.cmd from this folder. It can install the Python Install Manager and missing tested versions after you confirm."
    }
    $gitCommand = Get-Command -Name "git.exe" -ErrorAction SilentlyContinue | Select-Object -First 1
    if (!$gitCommand) {
        Stop-Bootstrap "Git for Windows was not found." "Run Prepare-VESTIGIA.cmd from this folder. It can install Git with WinGet after you confirm, or open Git's official download page when WinGet is unavailable."
    }
    $gitVersionOutput = & $gitCommand.Source --version 2>$null
    if ($LASTEXITCODE -ne 0 -or "$gitVersionOutput" -notmatch "^git version [0-9]+\.[0-9]+") {
        Stop-Bootstrap "Git was found but its version check did not succeed." "Repair Git for Windows, then run the bootstrap again."
    }
    $script:Receipt.prerequisites.python_executable = $python.Executable
    $script:Receipt.prerequisites.python_version = $python.Version
    $script:Receipt.prerequisites.git_executable = $gitCommand.Source
    $script:Receipt.prerequisites.git_version = "$gitVersionOutput".Trim()
    $script:Receipt.completed_stages += "python-and-git-verified"
    $script:Receipt.phase = "manager-installation-review"
    Save-BootstrapReceipt

    Write-Host ""
    Write-Host "VESTIGIA Manager bootstrap"
    Write-Host "Manager package: $($manifest.package_name) $($manifest.package_version)"
    Write-Host "Source commit:   $($manifest.source_commit)"
    Write-Host "Wheel SHA-256:   $wheelHash"
    Write-Host "Python:          $($python.Version) ($($python.Executable))"
    Write-Host "Git:             $($gitVersionOutput.Trim())"
    Write-Host "Manager folder:  $InstallRoot"
    Write-Host "Writes: a dedicated Manager virtual environment and one bootstrap ownership receipt."
    Write-Host "Does not change system Python, Runtime environments, Homes, credentials, or services."

    if (Test-Path -LiteralPath $InstallRoot) {
        if (!(Test-Path -LiteralPath $InstallRoot -PathType Container)) {
            Stop-Bootstrap "The Manager destination exists and is not a folder." "Preserve that path and choose a different Manager destination after reviewing it."
        }
        $installReceiptPath = Join-Path $InstallRoot "bootstrap-installation.json"
        if (!(Test-Path -LiteralPath $installReceiptPath -PathType Leaf)) {
            Stop-Bootstrap "The Manager destination already contains files without a matching bootstrap receipt." "Preserve the files for manual review. The bootstrap did not replace or remove them."
        }
        try {
            $installed = Get-Content -LiteralPath $installReceiptPath -Raw -Encoding UTF8 | ConvertFrom-Json
        } catch {
            Stop-Bootstrap "The existing Manager bootstrap receipt could not be read." "Preserve the installation for manual review."
        }
        $allowedNames = @(".venv", "bootstrap-installation.json")
        $unexpected = @(Get-ChildItem -LiteralPath $InstallRoot -Force | Where-Object { $_.Name -notin $allowedNames })
        $venvItem = Get-Item -LiteralPath (Join-Path $InstallRoot ".venv") -ErrorAction SilentlyContinue
        if ($unexpected.Count -gt 0 -or
            !$venvItem -or !$venvItem.PSIsContainer -or
            ($venvItem.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0 -or
            $installed.schema_version -ne "vestigia.manager-bootstrap-installation.v0.1" -or
            $installed.wheel_sha256 -ne $wheelHash -or
            $installed.package_version -ne $manifest.package_version -or
            $installed.source_commit -ne $manifest.source_commit) {
            Stop-Bootstrap "An existing Manager installation does not match this verified bundle or contains unreviewed files." "Preserve the installation and its receipt for manual review. No files were replaced."
        }
        $managerPython = Join-Path $InstallRoot ".venv\Scripts\python.exe"
        if (!(Test-Path -LiteralPath $managerPython -PathType Leaf)) {
            Stop-Bootstrap "The existing Manager environment is incomplete." "Preserve it and review its bootstrap receipt before taking another action."
        }
        $versionOutput = & $managerPython -m vestigia_manager --version 2>$null
        if ($LASTEXITCODE -ne 0 -or "$versionOutput" -notmatch [regex]::Escape("vestigia-manager $($manifest.package_version)")) {
            Stop-Bootstrap "The existing Manager did not pass its version check." "Preserve it for manual review. The bootstrap did not replace it."
        }
        $script:Receipt.status = "reused"
        $script:Receipt.phase = "manager-reused"
        $script:Receipt.completed_stages += "compatible-manager-reused"
        $script:Receipt.next_step = "The verified Manager is ready."
        Save-BootstrapReceipt
        Write-Host "A matching Manager was verified and will be reused."
        $uiCode = Start-ManagerUi -PythonPath $managerPython
        exit $uiCode
    }

    Write-Host ""
    Write-Host "Type SET UP MANAGER to continue:"
    $confirmation = [Console]::ReadLine()
    if ($confirmation -cne "SET UP MANAGER") {
        $script:Receipt.status = "cancelled"
        $script:Receipt.phase = "cancelled-before-writes"
        $script:Receipt.next_step = "No Manager installation was started. Run the bootstrap again when you are ready."
        Save-BootstrapReceipt
        Write-Host "Cancelled. No Manager installation files were created."
        exit 1
    }

    $parentRoot = Split-Path -Parent $InstallRoot
    if (!(Test-Path -LiteralPath $parentRoot -PathType Container)) {
        [IO.Directory]::CreateDirectory($parentRoot) | Out-Null
    }
    [IO.Directory]::CreateDirectory($InstallRoot) | Out-Null
    $script:Receipt.phase = "creating-manager-environment"
    $script:Receipt.next_step = "If interrupted, preserve this folder and receipt for review. The bootstrap will not clean or resume it automatically."
    Save-BootstrapReceipt

    $venvPath = Join-Path $InstallRoot ".venv"
    $exitCode = Invoke-Python -Python $python -Arguments @("-m", "venv", $venvPath)
    if ($exitCode -ne 0) {
        Stop-Bootstrap "The isolated Manager environment could not be created." "Preserve the Manager folder and bootstrap receipt for safe recovery review."
    }
    $script:Receipt.completed_stages += "isolated-manager-environment-created"
    $script:Receipt.phase = "installing-verified-wheel"
    Save-BootstrapReceipt

    $managerPython = Join-Path $venvPath "Scripts\python.exe"
    if (!(Test-Path -LiteralPath $managerPython -PathType Leaf)) {
        Stop-Bootstrap "Python created an environment without the expected Windows interpreter." "Preserve the Manager folder and bootstrap receipt for safe recovery review."
    }
    & $managerPython -m pip install --disable-pip-version-check --no-index --no-deps $wheelPath
    if ($LASTEXITCODE -ne 0) {
        Stop-Bootstrap "The verified Manager wheel could not be installed into its isolated environment." "Preserve the Manager folder and bootstrap receipt for safe recovery review."
    }
    $versionOutput = & $managerPython -m vestigia_manager --version 2>$null
    if ($LASTEXITCODE -ne 0 -or "$versionOutput" -notmatch [regex]::Escape("vestigia-manager $($manifest.package_version)")) {
        Stop-Bootstrap "The isolated Manager did not pass its package version check." "Preserve the Manager folder and bootstrap receipt for safe recovery review."
    }
    $script:Receipt.completed_stages += "manager-wheel-installed-and-verified"

    $installationReceipt = [ordered]@{
        schema_version = "vestigia.manager-bootstrap-installation.v0.1"
        status = "complete"
        package_name = $manifest.package_name
        package_version = $manifest.package_version
        source_commit = $manifest.source_commit
        wheel_filename = $manifest.wheel_filename
        wheel_sha256 = $wheelHash
        python_executable = $python.Executable
        python_version = $python.Version
        installed_at = [DateTime]::UtcNow.ToString("o")
    }
    Write-AtomicJson -Path (Join-Path $InstallRoot "bootstrap-installation.json") -Value $installationReceipt
    $script:Receipt.status = "complete"
    $script:Receipt.phase = "manager-ready"
    $script:Receipt.next_step = "The verified Manager will open the guided installer in your browser."
    Save-BootstrapReceipt
    Write-Host "The isolated Manager passed its version check."
    $uiCode = Start-ManagerUi -PythonPath $managerPython
    exit $uiCode
} catch {
    $caughtMessage = $_.Exception.Message
    if ($script:Receipt.status -eq "running") {
        $script:Receipt.status = "failed"
        $script:Receipt.phase = "stopped_safely"
        $script:Receipt.next_step = "Preserve any files already created and review the bootstrap receipt before taking another action."
    }
    $script:Receipt.failure_detail = if ($script:FailureMessage) { $script:FailureMessage } else { $caughtMessage }
    try { Save-BootstrapReceipt } catch { }
    if ($script:FailureMessage) {
        Write-Host $script:FailureMessage -ForegroundColor Yellow
    } else {
        Write-Host "The bootstrap stopped safely: $caughtMessage" -ForegroundColor Yellow
        Write-Host "Preserve its files and review the saved receipt before taking another action." -ForegroundColor Yellow
    }
    Write-Host "Bootstrap receipt: $script:ReceiptPath"
    exit 1
}
