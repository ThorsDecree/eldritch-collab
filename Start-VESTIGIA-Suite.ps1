[CmdletBinding()]
param(
    [string]$Profile,
    [Alias("Home")]
    [string]$RuntimeHome,
    [string]$RuntimeEnvFile,
    [ValidateSet("Web", "Discord")]
    [string]$Mode = "Web",
    [ValidateRange(1, 65535)]
    [int]$WebPort = 8767,
    [string]$McpLauncher,
    [switch]$PrepareOnly
)

$ErrorActionPreference = "Stop"
$runtimeRoot = Join-Path $PSScriptRoot "VESTIGIA_Runtime"
$mcpRoot = Join-Path $PSScriptRoot "VESTIGIA_MCP_Server"
$runtimeLauncher = Join-Path $runtimeRoot "Start VESTIGIA.cmd"

if (!$PrepareOnly) {
    if ($Profile -notmatch '^[A-Za-z0-9][A-Za-z0-9._-]*$') {
        throw "Supply an existing tunnel profile with -Profile."
    }
    if (!$RuntimeHome -or !$RuntimeEnvFile) {
        throw "Supply the pilot home and environment file with -RuntimeHome and -RuntimeEnvFile."
    }
    $selectedHome = (Resolve-Path -LiteralPath $RuntimeHome).ProviderPath
    if (!(Test-Path -LiteralPath (Join-Path $selectedHome "home.yaml") -PathType Leaf)) {
        throw "The selected Runtime home is missing home.yaml."
    }
    $selectedEnv = (Resolve-Path -LiteralPath $RuntimeEnvFile).ProviderPath
    if (!(Test-Path -LiteralPath $selectedEnv -PathType Leaf)) {
        throw "The Runtime environment must be a file."
    }
    $builtInLauncher = !$McpLauncher
    if ($builtInLauncher) {
        $McpLauncher = Join-Path $mcpRoot "Start VESTIGIA MCP Tunnel.bat"
    }
    $McpLauncher = (Resolve-Path -LiteralPath $McpLauncher).ProviderPath
    if (!(Test-Path -LiteralPath $McpLauncher -PathType Leaf) -or
        [IO.Path]::GetExtension($McpLauncher) -notin @(".bat", ".cmd")) {
        throw "The MCP launcher must be a Windows batch or command file."
    }
}

$prepareScript = Join-Path $runtimeRoot "tools\prepare_environment.py"
if (!(Test-Path -LiteralPath $prepareScript -PathType Leaf)) {
    throw "Shared environment preparation script was not found: $prepareScript"
}
$prepareArgs = @(
    $prepareScript,
    "--runtime-root", $runtimeRoot,
    "--mcp-root", $mcpRoot,
    "--standalone-mcp"
)
if ($Mode -eq "Discord") {
    $prepareArgs += "--discord"
}
& py -3 @prepareArgs
if ($LASTEXITCODE -ne 0) {
    throw "VESTIGIA environment preparation failed."
}
if ($PrepareOnly) {
    Write-Host "[VESTIGIA] Runtime and standalone MCP environments are ready."
    return
}

# Apply launch variables only when starting the tunnel. Its local sidecar is loaded
# in that child process, so its control-plane key is never copied into this session.
$tunnelEnvironment = @{
    VESTIGIA_SUITE_RUNTIME_HOME = $selectedHome
    VESTIGIA_SUITE_RUNTIME_ENV_FILE = $selectedEnv
    VESTIGIA_MCP_RUNTIME_HOME = $selectedHome
    VESTIGIA_MCP_RUNTIME_ENV_FILE = $selectedEnv
    VESTIGIA_SUITE_MCP_LAUNCHER = $McpLauncher
    VESTIGIA_SUITE_TUNNEL_PROFILE = $Profile
}
$previous = @{}
foreach ($name in $tunnelEnvironment.Keys) {
    $previous[$name] = [Environment]::GetEnvironmentVariable($name, "Process")
}
try {
    foreach ($name in $tunnelEnvironment.Keys) {
        [Environment]::SetEnvironmentVariable($name, $tunnelEnvironment[$name], "Process")
    }
    if ($builtInLauncher) {
        Push-Location (Split-Path -Parent $McpLauncher)
        try {
            & $McpLauncher $Profile --check-config
            if ($LASTEXITCODE -ne 0) {
                throw "MCP tunnel configuration check failed."
            }
        } finally {
            Pop-Location
        }
    }
    Start-Process -FilePath $env:ComSpec -WorkingDirectory (Split-Path -Parent $McpLauncher) `
        -ArgumentList '/d /v:off /s /k ""%VESTIGIA_SUITE_MCP_LAUNCHER%" "%VESTIGIA_SUITE_TUNNEL_PROFILE%""'
} finally {
    foreach ($name in $previous.Keys) {
        [Environment]::SetEnvironmentVariable($name, $previous[$name], "Process")
    }
}

if ($Mode -eq "Discord") {
    & $runtimeLauncher discord $selectedHome --env-file $selectedEnv
} else {
    & $runtimeLauncher web --home $selectedHome --env-file $selectedEnv --port $WebPort
}
exit $LASTEXITCODE
