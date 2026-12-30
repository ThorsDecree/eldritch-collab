[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [string]$BundlePath,

    [ValidatePattern("^[0-9a-f]{40}$")]
    [string]$ExpectedSourceCommit,

    [Parameter(Mandatory = $true)]
    [string]$ReceiptPath,

    [ValidateSet("windows_sandbox", "disposable_vm", "ci_runner")]
    [string]$EnvironmentKind = "windows_sandbox"
)

$ErrorActionPreference = "Stop"

function Read-ZipEntryText {
    param($Entry)

    $stream = $Entry.Open()
    $reader = [System.IO.StreamReader]::new($stream, [System.Text.Encoding]::UTF8, $true)
    try {
        return $reader.ReadToEnd()
    } finally {
        $reader.Dispose()
    }
}

function Get-Sha256Hex {
    param([Parameter(Mandatory = $true)][byte[]]$Bytes)

    $algorithm = [System.Security.Cryptography.SHA256]::Create()
    try {
        return [BitConverter]::ToString($algorithm.ComputeHash($Bytes)).Replace("-", "").ToLowerInvariant()
    } finally {
        $algorithm.Dispose()
    }
}

function Get-Sha256FileHex {
    param([Parameter(Mandatory = $true)][string]$Path)

    $stream = [System.IO.File]::OpenRead($Path)
    $algorithm = [System.Security.Cryptography.SHA256]::Create()
    try {
        return [BitConverter]::ToString($algorithm.ComputeHash($stream)).Replace("-", "").ToLowerInvariant()
    } finally {
        $stream.Dispose()
        $algorithm.Dispose()
    }
}

function Stop-RehearsalKit {
    param([Parameter(Mandatory = $true)][string]$Message)

    [Console]::Error.WriteLine("Rehearsal preparation stopped: $Message")
    exit 1
}

function Confirm-SuccessfulMainRuntimeRun {
    param(
        [Parameter(Mandatory = $true)]$Provenance
    )

    $runUri = "https://api.github.com/repos/ThorsDecree/eldritch-collab/actions/runs/$($Provenance.workflow_run_id)"
    try {
        $run = Invoke-RestMethod -Method Get -Uri $runUri -Headers @{
            Accept = "application/vnd.github+json"
            "User-Agent" = "VESTIGIA-Manager-Rehearsal/0.1"
        } -TimeoutSec 20
    } catch {
        throw "Could not verify the Runtime CI run with GitHub. Connect to the internet and retry; the artifact was not changed."
    }

    $expectedWorkflowPath = ".github/workflows/ci.yml"
    if ($run.id -ne $Provenance.workflow_run_id -or
        $run.run_number -ne $Provenance.workflow_run_number -or
        $run.path -cne $expectedWorkflowPath -or
        $run.event -cne "push" -or
        $run.head_branch -cne "main" -or
        $run.head_sha -cne $Provenance.source_commit -or
        $run.status -cne "completed" -or
        $run.conclusion -cne "success") {
        throw "The recorded run is not a successful Runtime CI push for this commit on main."
    }
}

try {
    Add-Type -AssemblyName System.IO.Compression.FileSystem

    $bundle = [System.IO.Path]::GetFullPath($BundlePath)
    if (!(Test-Path -LiteralPath $bundle -PathType Leaf)) {
        throw "VESTIGIA-Manager-Bootstrap.zip was not found beside the rehearsal files. A source checkout contains the verifier scripts but not the generated CI artifact. Download the vestigia-manager-bootstrap artifact from a successful Runtime CI push run on main, then extract VESTIGIA-Manager-Bootstrap.zip, its .sha256 sidecar, and windows-rehearsal-provenance.json beside Initialize-VESTIGIA-Rehearsal.cmd and retry. No artifact or evidence files were changed."
    }

    $bundleDirectory = [System.IO.Path]::GetDirectoryName($bundle)
    $sidecar = "$bundle.sha256"
    $provenancePath = Join-Path $bundleDirectory "windows-rehearsal-provenance.json"
    if (!(Test-Path -LiteralPath $sidecar -PathType Leaf)) {
        throw "The bootstrap SHA-256 sidecar is missing."
    }
    if (!(Test-Path -LiteralPath $provenancePath -PathType Leaf)) {
        throw "The same-run rehearsal provenance file is missing."
    }

    $sidecarText = (Get-Content -LiteralPath $sidecar -Raw -Encoding ASCII).Trim()
    $bundleName = [System.IO.Path]::GetFileName($bundle)
    $sidecarPattern = "^(?<digest>[0-9a-f]{64})  $([regex]::Escape($bundleName))$"
    $sidecarMatch = [regex]::Match($sidecarText, $sidecarPattern)
    if (!$sidecarMatch.Success) {
        throw "The checksum sidecar does not identify this bootstrap ZIP."
    }
    $expectedBundleHash = $sidecarMatch.Groups["digest"].Value
    $actualBundleHash = Get-Sha256FileHex -Path $bundle
    if ($actualBundleHash -cne $expectedBundleHash) {
        throw "The bootstrap ZIP does not match its SHA-256 sidecar."
    }

    $provenance = Get-Content -LiteralPath $provenancePath -Raw -Encoding UTF8 | ConvertFrom-Json
    if ($provenance.schema_version -cne "vestigia.manager.bootstrap-artifact-provenance.v0.1" -or
        $provenance.source_commit -notmatch "^[0-9a-f]{40}$" -or
        $provenance.bootstrap_sha256 -cne $actualBundleHash -or
        $provenance.workflow_run_id -le 0 -or
        $provenance.workflow_run_number -le 0) {
        throw "The artifact provenance is incomplete or does not match this bootstrap ZIP."
    }
    if ($ExpectedSourceCommit -and $provenance.source_commit -cne $ExpectedSourceCommit) {
        throw "The artifact provenance does not match the explicitly supplied source commit."
    }
    $verifiedSourceCommit = [string]$provenance.source_commit
    if ($EnvironmentKind -ne "ci_runner") {
        if ($provenance.workflow_event -cne "push" -or $provenance.workflow_ref -cne "refs/heads/main") {
            throw "Field rehearsal requires a successful Runtime CI push artifact from the main branch."
        }
        Confirm-SuccessfulMainRuntimeRun -Provenance $provenance
    }

    $archive = [System.IO.Compression.ZipFile]::OpenRead($bundle)
    try {
        $manifestEntry = $archive.GetEntry("manager-bootstrap.json")
        if (!$manifestEntry) {
            throw "The bootstrap manifest is missing from the ZIP."
        }
        $manifest = Read-ZipEntryText -Entry $manifestEntry | ConvertFrom-Json
        if ($manifest.schema_version -cne "vestigia.manager-bootstrap-bundle.v0.1" -or
            $manifest.package_name -cne "vestigia-manager" -or
            $manifest.source_commit -cne $verifiedSourceCommit -or
            $manifest.package_version -cnotmatch "^[0-9A-Za-z.+!-]+$" -or
            $manifest.wheel_filename -cnotmatch "^vestigia_manager-[0-9A-Za-z.+!-]+-py3-none-any\.whl$" -or
            $manifest.wheel_sha256 -cnotmatch "^[0-9a-f]{64}$" -or
            $provenance.package_version -cne $manifest.package_version -or
            $provenance.wheel_sha256 -cne $manifest.wheel_sha256) {
            throw "The bootstrap manifest and same-run provenance do not agree."
        }

        $wheelEntry = $archive.GetEntry($manifest.wheel_filename)
        if (!$wheelEntry) {
            throw "The wheel named by the bootstrap manifest is missing."
        }
        $wheelStream = $wheelEntry.Open()
        $wheelMemory = [System.IO.MemoryStream]::new()
        try {
            $wheelStream.CopyTo($wheelMemory)
            $wheelBytes = $wheelMemory.ToArray()
        } finally {
            $wheelStream.Dispose()
            $wheelMemory.Dispose()
        }
    } finally {
        $archive.Dispose()
    }

    $actualWheelHash = Get-Sha256Hex -Bytes $wheelBytes
    if ($actualWheelHash -cne $manifest.wheel_sha256) {
        throw "The embedded Manager wheel does not match its manifest SHA-256."
    }

    $wheelMemory = [System.IO.MemoryStream]::new($wheelBytes)
    $wheelArchive = [System.IO.Compression.ZipArchive]::new(
        $wheelMemory,
        [System.IO.Compression.ZipArchiveMode]::Read,
        $true
    )
    try {
        $metadataEntries = @(
            $wheelArchive.Entries |
            Where-Object { $_.FullName -match "\.dist-info/METADATA$" }
        )
        if ($metadataEntries.Count -ne 1) {
            throw "The Manager wheel does not contain exactly one package metadata file."
        }
        $metadataText = Read-ZipEntryText -Entry $metadataEntries[0]
        $metadataLines = [regex]::Split($metadataText, "\r?\n")
        $nameLine = $metadataLines | Where-Object { $_ -match "^Name:\s*" } | Select-Object -First 1
        $versionLine = $metadataLines | Where-Object { $_ -match "^Version:\s*" } | Select-Object -First 1
        $wheelPackageName = if ($nameLine) { ($nameLine -replace "^Name:\s*", "").Trim() } else { "" }
        $wheelPackageVersion = if ($versionLine) { ($versionLine -replace "^Version:\s*", "").Trim() } else { "" }
        if ($wheelPackageName.Replace("_", "-").ToLowerInvariant() -cne "vestigia-manager" -or
            $wheelPackageVersion -cne $manifest.package_version) {
            throw "The embedded Manager wheel metadata does not match the bootstrap manifest."
        }
    } finally {
        $wheelArchive.Dispose()
        $wheelMemory.Dispose()
    }

    $receipt = [ordered]@{
        schema_version = "vestigia.manager.windows-rehearsal-receipt.v0.1"
        status = "pending"
        created_at_utc = [DateTime]::UtcNow.ToString("o")
        completed_at_utc = $null
        elapsed_minutes = $null
        artifact = [ordered]@{
            source_commit = $manifest.source_commit
            package_version = $manifest.package_version
            workflow_run_id = [long]$provenance.workflow_run_id
            workflow_run_number = [int]$provenance.workflow_run_number
            workflow_event = [string]$provenance.workflow_event
            workflow_ref = [string]$provenance.workflow_ref
            bootstrap_sha256 = $actualBundleHash
            wheel_sha256 = $actualWheelHash
            sidecar_verified = $true
        }
        environment = [ordered]@{
            kind = $EnvironmentKind
            windows_version = [Environment]::OSVersion.Version.ToString()
        }
        preflight = [ordered]@{
            python_version = $null
            git_for_windows_version = $null
            source_network = "pending"
        }
        steps = @(
            [ordered]@{ step_id = "bootstrap-entrypoint"; status = "pending" }
            [ordered]@{ step_id = "guided-installer-open"; status = "pending" }
            [ordered]@{ step_id = "destination-and-suite"; status = "pending" }
            [ordered]@{ step_id = "preflight-review"; status = "pending" }
            [ordered]@{ step_id = "pinned-source-acquisition"; status = "pending" }
            [ordered]@{ step_id = "installation-confirmation"; status = "pending" }
            [ordered]@{ step_id = "runtime-and-mcp-environments"; status = "pending" }
            [ordered]@{ step_id = "manager-restart-rediscovery"; status = "pending" }
            [ordered]@{ step_id = "no-resident-data-or-credentials"; status = "pending" }
        )
        friction = [ordered]@{
            manual_interventions = 0
            unexpected_prompts = 0
            unclear_or_misleading_messages = 0
            affected_steps = @()
            tags = @()
        }
        privacy_boundary = [ordered]@{
            resident_home_created = $false
            provider_configured = $false
            credentials_enrolled = $false
            deployment_created = $false
            service_started = $false
        }
        cleanup_status = "pending"
    }

    $receiptFullPath = [System.IO.Path]::GetFullPath($ReceiptPath)
    if ($receiptFullPath.Equals($bundle, [StringComparison]::OrdinalIgnoreCase) -or
        $receiptFullPath.Equals($sidecar, [StringComparison]::OrdinalIgnoreCase) -or
        $receiptFullPath.Equals($provenancePath, [StringComparison]::OrdinalIgnoreCase)) {
        throw "Choose a separate evidence file path; the verified artifact must remain untouched."
    }
    $inputRoot = $bundleDirectory.TrimEnd([System.IO.Path]::DirectorySeparatorChar, [System.IO.Path]::AltDirectorySeparatorChar) +
        [System.IO.Path]::DirectorySeparatorChar
    if ($receiptFullPath.StartsWith($inputRoot, [StringComparison]::OrdinalIgnoreCase)) {
        throw "Save the field receipt outside the read-only artifact input folder."
    }
    if (Test-Path -LiteralPath $receiptFullPath) {
        $receiptDirectoryForSuffix = [System.IO.Path]::GetDirectoryName($receiptFullPath)
        $receiptStem = [System.IO.Path]::GetFileNameWithoutExtension($receiptFullPath)
        $receiptExtension = [System.IO.Path]::GetExtension($receiptFullPath)
        $suffix = 2
        do {
            $candidateName = "$receiptStem-$suffix$receiptExtension"
            $candidatePath = Join-Path $receiptDirectoryForSuffix $candidateName
            $suffix += 1
        } while (Test-Path -LiteralPath $candidatePath)
        $receiptFullPath = $candidatePath
    }

    $receiptDirectory = [System.IO.Path]::GetDirectoryName($receiptFullPath)
    [System.IO.Directory]::CreateDirectory($receiptDirectory) | Out-Null
    $temporaryReceipt = "$receiptFullPath.$PID.tmp"
    $receiptJson = $receipt | ConvertTo-Json -Depth 8
    [System.IO.File]::WriteAllText(
        $temporaryReceipt,
        $receiptJson + [Environment]::NewLine,
        [System.Text.UTF8Encoding]::new($false)
    )
    [System.IO.File]::Move($temporaryReceipt, $receiptFullPath)

    [ordered]@{
        verified = $true
        source_commit = $manifest.source_commit
        package_version = $manifest.package_version
        workflow_run_id = [long]$provenance.workflow_run_id
        bootstrap_sha256 = $actualBundleHash
        wheel_sha256 = $actualWheelHash
        receipt_path = $receiptFullPath
        receipt_schema = "vestigia.manager.windows-rehearsal-receipt.v0.1"
        status = "pending"
    } | ConvertTo-Json -Compress
} catch {
    Stop-RehearsalKit -Message $_.Exception.Message
}
