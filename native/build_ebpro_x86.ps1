param([switch]$StageOnly)
$ErrorActionPreference = 'Stop'
$root = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..')).Path
$vswhere = Join-Path ${env:ProgramFiles(x86)} 'Microsoft Visual Studio\Installer\vswhere.exe'
if (-not (Test-Path -LiteralPath $vswhere -PathType Leaf)) { throw '未找到 Visual Studio 安装程序。' }
$vcvars = & $vswhere -latest -products '*' -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -find 'VC\Auxiliary\Build\vcvars32.bat' | Select-Object -First 1
if (-not $vcvars -or -not (Test-Path -LiteralPath $vcvars -PathType Leaf)) { throw '未找到 Visual Studio 的 x86 C++ 编译工具。' }
$staging = Join-Path $root ('build\editor-x86-' + [Guid]::NewGuid().ToString('N'))
[IO.Directory]::CreateDirectory($staging) | Out-Null
$script = Join-Path $staging 'compile.cmd'
$commands = @"
@echo off
call "$vcvars"
if errorlevel 1 exit /b %errorlevel%
cd /d "$staging"
cl.exe /nologo /TP /utf-8 /O2 /MT /LD "$PSScriptRoot\ebpro_bridge.c" /link /MACHINE:X86 /OUT:ebpro_bridge_v3.dll user32.lib
if errorlevel 1 exit /b %errorlevel%
cl.exe /nologo /std:c11 /utf-8 /O2 /MT "$PSScriptRoot\ebpro_attach.c" /link /MACHINE:X86 /OUT:ebpro_attach.exe
exit /b %errorlevel%
"@
[IO.File]::WriteAllText($script, $commands, [Text.Encoding]::Default)
& cmd.exe /d /c ('"' + $script + '"')
if ($LASTEXITCODE -ne 0) { throw '编辑器支持组件编译失败。' }
& (Join-Path $root '.venv\Scripts\python.exe') -B (Join-Path $root 'packaging\check_ebpro_components.py') $staging
if ($LASTEXITCODE -ne 0) { throw '编辑器支持组件未通过发行检查。' }
if ($StageOnly) { Write-Output $staging; return }
foreach ($name in @('ebpro_bridge_v3.dll', 'ebpro_attach.exe')) {
    Copy-Item -LiteralPath (Join-Path $staging $name) -Destination (Join-Path $PSScriptRoot $name) -Force
}
