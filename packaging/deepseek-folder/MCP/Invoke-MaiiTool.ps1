param(
    [string]$Tool,
    [string]$ArgsFile = '',
    [string]$ArgsJson = '',
    [string]$OutFile = '',
    [int]$TimeoutSeconds = 180,
    [string]$EditorHwnd,
    [string]$EditorTarget
)

if ([Console]::IsOutputRedirected) { [Console]::OutputEncoding = [Text.UTF8Encoding]::new($false) }
$ErrorActionPreference = 'Stop'
function Stop-MaiiTool([string]$Message, [string]$NextAction = '') {
    if ($key) {
        $encodedKey = ConvertTo-Json -InputObject $key -Compress
        $Message = $Message.Replace($key, '[redacted]').Replace($encodedKey.Substring(1, $encodedKey.Length - 2), '[redacted]')
        $NextAction = $NextAction.Replace($key, '[redacted]')
    }
    $result = @{ok=$false; error=$Message}
    if ($NextAction) { $result.next_action = $NextAction }
    $receipt = $result | ConvertTo-Json -Compress
    [Console]::Error.WriteLine($receipt)
    Write-Output $receipt
    exit 1
}
if (-not $Tool) { Stop-MaiiTool '请通过 -Tool 指定工具名称。' }
if ($PSBoundParameters.ContainsKey('EditorHwnd')) {
    if ($PSBoundParameters.ContainsKey('EditorTarget')) {
        Stop-MaiiTool '-EditorHwnd 和 -EditorTarget 不能同时使用。'
    }
    [uint64]$handle = 0
    if (-not [uint64]::TryParse($EditorHwnd, [ref]$handle) -or $handle -eq 0) {
        Stop-MaiiTool '-EditorHwnd 必须是正整数。'
    }
    $EditorHwnd = [string]$handle
} elseif ($PSBoundParameters.ContainsKey('EditorTarget') -and $EditorTarget -notmatch '\A[!-~]{1,4096}\z') {
    Stop-MaiiTool '-EditorTarget 须为 select_ebpro_instance 返回的有效标识。'
}
if ($Tool -eq 'capture_simulation_preview' -and -not $PSBoundParameters.ContainsKey('TimeoutSeconds')) {
    $TimeoutSeconds = 300
}
$packageRoot = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..')).Path
$mcpExe = Join-Path $packageRoot 'App\MaiiStudioMCP.exe'
$workspaceDir = Join-Path $packageRoot 'Workspace'
$runtimeDir = Join-Path $workspaceDir '.maii-runtime'
$runsDir = Join-Path $workspaceDir 'runs'

if (-not (Test-Path -LiteralPath $runsDir -PathType Container)) {
    [IO.Directory]::CreateDirectory($runsDir) | Out-Null
}

$env:MAII_PACKAGE_ROOT = $packageRoot
$env:MAII_WORKSPACE_DIR = $workspaceDir
$env:MAII_RUNTIME_DIR = $runtimeDir

# Do not cache live editor targets or one-use confirmation IDs in the shared runs folder.
$privateReceipt = $Tool -in @('select_ebpro_instance', 'clear_active_canvas', 'generate_project_from_tags')
if (-not $OutFile -and -not $privateReceipt) {
    $stamp = Get-Date -Format 'yyyyMMdd_HHmmss_fff'
    $OutFile = Join-Path $runsDir ("${stamp}_${Tool}.json")
}

$utf8 = [Text.UTF8Encoding]::new($false)
$raw = $ArgsJson
if ($ArgsFile) {
    try {
        $raw = [IO.File]::ReadAllText((Resolve-Path -LiteralPath $ArgsFile).Path, $utf8)
    } catch {
        Stop-MaiiTool '无法读取参数文件，请核对 -ArgsFile 的路径与读取权限。'
    }
} elseif (-not $PSBoundParameters.ContainsKey('ArgsJson')) {
    if ($MyInvocation.ExpectingInput) {
        $raw = $input | Out-String
    } elseif ([Console]::IsInputRedirected) {
        [Console]::InputEncoding = $utf8
        $raw = [Console]::In.ReadToEnd()
    }
}
$hasArgs = -not [string]::IsNullOrWhiteSpace($raw)
if (-not $hasArgs) { $raw = '{}' }
try {
    $params = ConvertFrom-Json -InputObject $raw
} catch {
    $msg = 'JSON 解析失败（嵌套执行 powershell.exe -File 会丢失参数双引号）：请在同一会话直接 & .\MCP\Invoke-MaiiTool.ps1 调用，或将 UTF-8 JSON 写入文件后通过 -ArgsFile 传入。'
    Stop-MaiiTool $msg
}
if ($raw.TrimStart()[0] -ne '{') {
    Stop-MaiiTool '工具参数必须是 JSON 对象。'
}
$routes = Get-Content -Raw -Encoding UTF8 -LiteralPath (Join-Path $PSScriptRoot 'tool-routes.json') | ConvertFrom-Json
$route = $routes.PSObject.Properties[$Tool]
$keyPath = Join-Path $runtimeDir 'api_key.txt'
$key = $env:MAII_API_KEY
if (-not $key) { $key = $env:WEINTEK_API_KEY }
if (-not $key -and [IO.File]::Exists($keyPath)) { $key = [IO.File]::ReadAllText($keyPath).Trim() }
$port = if ($env:MAII_PORT) { [int]$env:MAII_PORT } else { 18888 }
$endpoint = if ($env:MAII_MCP_URL) { $env:MAII_MCP_URL } else { $env:WEINTEK_MCP_URL }
$direct = -not $endpoint
if ($endpoint) {
    $localUri = $null
    $direct = [uri]::TryCreate($endpoint, [UriKind]::Absolute, [ref]$localUri) -and
        $localUri.Scheme -eq 'http' -and $localUri.Host -in @('127.0.0.1','localhost') -and -not $localUri.UserInfo
    if ($direct) { $port = $localUri.Port }
}
if ($route -and $key -and $direct) {
    try {
        $stage = $Tool -in @('split_reference_image', 'detect_reference_elements') -and $params.source_image -and
            ([IO.Path]::IsPathRooted($params.source_image) -or -not [IO.File]::Exists((Join-Path $workspaceDir $params.source_image)))
        if (-not $stage) {
            $method, $path, $query = $route.Value
            $url = "http://127.0.0.1:$port$path"
            if ($query) {
                $parts = @()
                foreach ($prop in $params.PSObject.Properties) {
                    if ($null -eq $prop.Value) { continue }
                    $k = $prop.Name
                    if ($Tool -eq 'search_ebpro_docs' -and $k -eq 'query') {
                        if ($params.PSObject.Properties['q']) { continue }
                        $k = 'q'
                    }
                    $values = @($prop.Value)
                    if ($Tool -eq 'get_ebpro_environment' -and $k -eq 'types' -and $values.Count -eq 0) {
                        $values = @('')
                    }
                    foreach ($v in $values) {
                        $parts += [uri]::EscapeDataString($k) + '=' + [uri]::EscapeDataString([string]$v)
                    }
                }
                if ($Tool -eq 'get_ebpro_environment' -and $null -eq $params.include_capabilities) { $parts += 'include_capabilities=false' }
                if ($parts.Count) { $url += '?' + ($parts -join '&') }
            }
            Add-Type -AssemblyName System.Net.Http
            $handler = [Net.Http.HttpClientHandler]::new()
            $handler.UseProxy = $false
            $handler.AllowAutoRedirect = $false
            $client = [Net.Http.HttpClient]::new($handler)
            $request = [Net.Http.HttpRequestMessage]::new([Net.Http.HttpMethod]::new($method), $url)
            $response = $null
            try {
                $client.Timeout = [TimeSpan]::FromSeconds($TimeoutSeconds)
                $request.Headers.Add('X-API-Key', $key)
                if ($EditorHwnd) { $request.Headers.Add('X-Maii-Editor-Hwnd', $EditorHwnd) }
                if ($EditorTarget) { $request.Headers.Add('X-Maii-Editor-Target', $EditorTarget) }
                if ($method -ne 'GET') { $request.Content = [Net.Http.StringContent]::new($raw, $utf8, 'application/json') }
                $response = $client.SendAsync($request).GetAwaiter().GetResult()
                $json = $response.Content.ReadAsStringAsync().GetAwaiter().GetResult()
                if (-not $response.IsSuccessStatusCode) {
                    try { $action = (ConvertFrom-Json -InputObject $json).next_action } catch { $action = '' }
                    Stop-MaiiTool ("HTTP {0} {1}: {2}" -f [int]$response.StatusCode, $path, $json) $action
                }
                if ($OutFile) {
                    $dest = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($OutFile)
                    [IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($dest)) | Out-Null
                    [IO.File]::WriteAllText($dest, $json + [Environment]::NewLine, $utf8)
                }
                Write-Output $json
                exit 0
            } finally {
                if ($response) { $response.Dispose() }
                $request.Dispose()
                $client.Dispose()
            }
        }
    } catch {
        $cause = $_.Exception.GetBaseException()
        if (-not ($cause -is [Net.Sockets.SocketException] -and $cause.SocketErrorCode -eq 'ConnectionRefused')) {
            $msg = if ($_.Exception.Message -like 'HTTP *') { $_.Exception.Message } else { '调用未完成，请核对参数、服务状态及输出位置。' }
            Stop-MaiiTool $msg
        }
    }
}
$cliArgs = @('--call', $Tool, '--timeout', [string]$TimeoutSeconds)
if ($EditorHwnd) { $cliArgs += @('--editor-hwnd', $EditorHwnd) }
if ($EditorTarget) { $cliArgs += "--editor-target=$EditorTarget" }
$tempArgsFile = $null
if ($ArgsFile) {
    $cliArgs += @('--args-file', $ArgsFile)
} elseif ($hasArgs) {
    $stampReq = Get-Date -Format 'yyyyMMdd_HHmmss_fff'
    $tempArgsFile = Join-Path $runsDir ("${stampReq}_${Tool}_req.json")
    [IO.File]::WriteAllText($tempArgsFile, $raw, $utf8)
    $cliArgs += @('--args-file', $tempArgsFile)
}
if ($OutFile) { $cliArgs += @('--out', $OutFile) }

$PSNativeCommandUseErrorActionPreference = $false
try {
    & $mcpExe @cliArgs
    $code = $LASTEXITCODE
} catch {
    Stop-MaiiTool '无法启动 MaiiStudioMCP.exe，请检查便携包和程序运行权限。'
} finally {
    if ($tempArgsFile -and (Test-Path -LiteralPath $tempArgsFile)) {
        Remove-Item -LiteralPath $tempArgsFile -Force -ErrorAction SilentlyContinue
    }
}
exit $code
