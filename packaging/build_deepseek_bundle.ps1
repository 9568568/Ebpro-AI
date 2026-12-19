param(
    [string]$OutputName = 'Maii-HMI-Studio',
    [string]$Python,
    [switch]$SkipZip
)

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
if ($OutputName -notmatch '^[A-Za-z0-9_-]+$') {
    throw '输出名称只能包含字母、数字、下划线或短横线。'
}
$repoRoot = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..')).Path
$python = if ($Python) { (Resolve-Path -LiteralPath $Python).Path }
          else { Join-Path $repoRoot '.venv\Scripts\python.exe' }
$spec = Join-Path $PSScriptRoot 'MaiiStudio.spec'
$templateDir = Join-Path $PSScriptRoot 'deepseek-folder'
$distRoot = Join-Path $repoRoot 'dist'
$workDir = Join-Path $repoRoot 'build\pyinstaller'
$stageDist = Join-Path $repoRoot ('build\publish-' + [Guid]::NewGuid().ToString('N'))
$bundleDir = Join-Path $distRoot $OutputName
$zipPath = Join-Path $distRoot ($OutputName + '.zip')
$packageStage = Join-Path $stageDist 'package'
$release = Join-Path $packageStage $OutputName

if (-not (Test-Path -LiteralPath $python -PathType Leaf)) {
    throw "找不到虚拟环境 Python：$python"
}
$nativeDir = Join-Path $repoRoot 'native'
$bridge = Test-Path -LiteralPath (Join-Path $nativeDir 'ebpro_bridge_v3.dll') -PathType Leaf
$helper = Test-Path -LiteralPath (Join-Path $nativeDir 'ebpro_attach.exe') -PathType Leaf
if ($bridge -ne $helper) {
    throw '可选的编辑器组件必须成对构建。'
}
if ($bridge) {
    & $python -B (Join-Path $PSScriptRoot 'check_ebpro_components.py') $nativeDir
    if ($LASTEXITCODE -ne 0) { throw '编辑器支持组件未通过发行检查。' }
}

function Assert-ProjectPath([string]$target) {
    $current = [IO.Path]::GetFullPath($target)
    $prefix = $repoRoot.TrimEnd('\') + '\'
    if (-not $current.StartsWith($prefix, [StringComparison]::OrdinalIgnoreCase)) {
        throw '构建输出路径必须位于项目目录内。'
    }
    while ($current.StartsWith($prefix, [StringComparison]::OrdinalIgnoreCase)) {
        $item = Get-Item -LiteralPath $current -Force -ErrorAction SilentlyContinue
        if ($null -ne $item -and ($item.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
            throw '构建输出路径不能经过文件夹链接。'
        }
        $current = Split-Path -Parent $current
    }
}
foreach ($target in @($workDir, $stageDist, $bundleDir, $zipPath, (Join-Path $bundleDir 'App'))) {
    Assert-ProjectPath $target
}
Push-Location -LiteralPath $repoRoot
try {
    & $python -B -c "import json,sys; from core.tool_catalog import TOOL_ROUTES; sys.exit(json.load(open(sys.argv[1])) != {k:list(v) for k,v in TOOL_ROUTES.items()})" (Join-Path $templateDir 'MCP/tool-routes.json')
    if ($LASTEXITCODE -ne 0) { throw '工具目录与服务路由不一致。' }
} finally {
    Pop-Location
}

Write-Host "[1/4] 使用 PyInstaller 构建 MaiiStudioUI.exe + MaiiStudioMCP.exe ..."
Push-Location -LiteralPath $repoRoot
try {
    & $python -B -m core.template_vault 'templates' 'build\templates.vault'
    if ($LASTEXITCODE -ne 0) { throw '模板资源打包失败。' }
} finally {
    Pop-Location
}
[IO.Directory]::CreateDirectory($distRoot) | Out-Null

$previousErrorPreference = $ErrorActionPreference
try {
    $ErrorActionPreference = 'Continue'
    & $python -m PyInstaller --noconfirm --clean --log-level ERROR --workpath $workDir --distpath $stageDist $spec 2>&1 | Out-Null
    $buildExitCode = $LASTEXITCODE
}
finally {
    $ErrorActionPreference = $previousErrorPreference
}
if ($buildExitCode -ne 0) {
    throw "PyInstaller 构建失败（状态码 $buildExitCode）。"
}

Write-Host "[2/4] 组装 Maii Studio 便携包 ..."
[IO.Directory]::CreateDirectory($packageStage) | Out-Null
Copy-Item -LiteralPath $templateDir -Destination $release -Recurse
foreach ($notice in @('LICENSE', 'THIRD_PARTY_NOTICES.md')) {
    Copy-Item -LiteralPath (Join-Path $repoRoot $notice) -Destination $release
}
Move-Item -LiteralPath (Join-Path $stageDist 'App') -Destination (Join-Path $release 'App')
if (-not (Test-Path -LiteralPath (Join-Path $release 'App\_internal\templates.vault') -PathType Leaf) -or
    (Test-Path -LiteralPath (Join-Path $release 'App\_internal\templates'))) {
    throw '控件资源打包检查失败。'
}

$previousErrorPreference = $ErrorActionPreference
try {
    $ErrorActionPreference = 'Continue'
    $toolList = & (Join-Path $release 'App\MaiiStudioMCP.exe') --list-tools 2>&1
    $toolExitCode = $LASTEXITCODE
}
finally {
    $ErrorActionPreference = $previousErrorPreference
}
if ($toolExitCode -ne 0 -or ($toolList -join "`n") -notmatch '"generate_hmi_layout"') {
    throw '便携工具未通过启动检查。'
}

$ui = Join-Path $release 'App\MaiiStudioUI.exe'
& $python -B (Join-Path $PSScriptRoot 'check_frozen_ui.py') $ui
if ($LASTEXITCODE -ne 0) { throw '便携程序内嵌模块检查失败。' }
$selfCheck = Start-Process -FilePath $ui `
    -ArgumentList '--verify-editor-transport' -WindowStyle Hidden -PassThru
try {
    if (-not $selfCheck.WaitForExit(25000)) {
        $selfCheck.Kill()
        throw '便携程序进程识别与编辑器通信自检超时。'
    }
    if ($selfCheck.ExitCode -ne 0) {
        throw "便携程序进程识别与编辑器通信未通过自检（状态码 $($selfCheck.ExitCode)）。"
    }
} finally {
    $selfCheck.Dispose()
}

# Ensure Workspace subdirectories exist
foreach ($sub in @('Workspace\inputs', 'Workspace\assets', 'Workspace\runs', 'Workspace\.maii-runtime')) {
    $full = Join-Path $release $sub
    if (-not (Test-Path -LiteralPath $full)) {
        [IO.Directory]::CreateDirectory($full) | Out-Null
    }
}

Write-Host "[3/4] 检查便携包配置 ..."
if (Test-Path -LiteralPath (Join-Path $release 'MCP\本机配置')) {
    throw '发行模板含有本机配置，请检查便携包模板。'
}

if (-not $SkipZip) {
    Write-Host "[4/4] 打包便携 ZIP：$zipPath ..."
    & $python -B (Join-Path $PSScriptRoot 'build_release_archives.py') $release $stageDist
    if ($LASTEXITCODE -ne 0) {
        throw "生成发行文件失败。"
    }
}

# Preserve the existing workspace when replacing a portable build.
if (-not (Test-Path -LiteralPath $bundleDir)) {
    Move-Item -LiteralPath $release -Destination $bundleDir
} else {
    $oldApp = Join-Path $bundleDir 'App'
    $backupApp = Join-Path $stageDist 'previous-app'
    foreach ($file in (Get-ChildItem -LiteralPath $release -File -Recurse)) {
        $rel = $file.FullName.Substring($release.Length + 1)
        if ($rel.StartsWith('App\') -or $rel.StartsWith('Workspace\')) { continue }
        $dest = Join-Path $bundleDir $rel
        Assert-ProjectPath $dest
        [IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($dest)) | Out-Null
        Copy-Item -LiteralPath $file.FullName -Destination $dest -Force
    }
    if (-not (Test-Path -LiteralPath (Join-Path $bundleDir 'Workspace'))) {
        Move-Item -LiteralPath (Join-Path $release 'Workspace') -Destination (Join-Path $bundleDir 'Workspace')
    }
    if (Test-Path -LiteralPath $oldApp) {
        Move-Item -LiteralPath $oldApp -Destination $backupApp
    }
    try {
        Move-Item -LiteralPath (Join-Path $release 'App') -Destination $oldApp
    } catch {
        if (Test-Path -LiteralPath $backupApp) { Move-Item -LiteralPath $backupApp -Destination $oldApp }
        throw
    }
}
if (-not $SkipZip) {
    $archive = Join-Path $stageDist ($OutputName + '.zip')
    if (Test-Path -LiteralPath $zipPath) { [IO.File]::Replace($archive, $zipPath, [NullString]::Value) }
    else { [IO.File]::Move($archive, $zipPath) }
}
Assert-ProjectPath $stageDist
if (Get-ChildItem -LiteralPath $stageDist -Force -Recurse -Attributes ReparsePoint) {
    throw '构建暂存目录含有链接，请人工检查。'
}
Remove-Item -LiteralPath $stageDist -Recurse -Force

Write-Host ''
Write-Host '=== 构建完成 ==='
Write-Host "便携文件夹：$bundleDir"
if (-not $SkipZip) {
    $zipSizeMb = [Math]::Round((Get-Item -LiteralPath $zipPath).Length / 1MB, 1)
    Write-Host "便携压缩包：$zipPath ($zipSizeMb MB)"
}
