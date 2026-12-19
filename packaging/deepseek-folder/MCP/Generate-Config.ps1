$ErrorActionPreference = 'Stop'
$packageRoot = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..')).Path
$mcpExe = Join-Path $packageRoot 'App\MaiiStudioMCP.exe'
if (-not (Test-Path -LiteralPath $mcpExe -PathType Leaf)) {
    throw '找不到 App\MaiiStudioMCP.exe，请完整解压便携包。'
}
& $mcpExe --refresh-config
exit $LASTEXITCODE
