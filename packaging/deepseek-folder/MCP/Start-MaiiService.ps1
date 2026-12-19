param(
    [switch]$KeepSessionOpen,
    [int]$TimeoutSeconds = 25
)

$ErrorActionPreference = 'Stop'
if ([Console]::IsOutputRedirected) { [Console]::OutputEncoding = [Text.UTF8Encoding]::new($false) }

function Stop-MaiiStartup([string]$Message) {
    $receipt = @{ok=$false; error=$Message} | ConvertTo-Json -Compress
    [Console]::Error.WriteLine($receipt)
    Write-Output $receipt
    exit 1
}

$packageRoot = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..')).Path
$mcpExe = Join-Path $packageRoot 'App\MaiiStudioMCP.exe'
$workspaceDir = Join-Path $packageRoot 'Workspace'
$runtimeDir = Join-Path $workspaceDir '.maii-runtime'

if (-not (Test-Path -LiteralPath $mcpExe -PathType Leaf)) {
    Stop-MaiiStartup '找不到 MaiiStudioMCP.exe，请完整解压便携包。'
}
try {
    [IO.Directory]::CreateDirectory($runtimeDir) | Out-Null
} catch {
    Stop-MaiiStartup '无法创建 Maii 工作目录，请检查目录写入权限。'
}

$env:MAII_PACKAGE_ROOT = $packageRoot
$env:MAII_WORKSPACE_DIR = $workspaceDir
$env:MAII_RUNTIME_DIR = $runtimeDir

# The CLI owns the startup mutex and emits a receipt on both streams on failure.
# Propagate the receipt and exit code without wrapping the native stderr as a PowerShell error.
$PSNativeCommandUseErrorActionPreference = $false
try {
    & $mcpExe --ensure-running --timeout $TimeoutSeconds
    $code = $LASTEXITCODE
} catch {
    Stop-MaiiStartup '无法启动 MaiiStudioMCP.exe，请检查便携包和程序运行权限。'
}
if ($code -ne 0) { exit $code }

if ($KeepSessionOpen) {
    while ($true) {
        Start-Sleep -Seconds 5
    }
}
exit 0
