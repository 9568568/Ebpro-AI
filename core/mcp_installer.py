"""Merge one service entry into supported local client settings."""
from __future__ import annotations

import json
import os
from pathlib import Path
import stat
from uuid import uuid4

from .runtime_paths import app_dir, is_frozen

SERVICE = 'maii-studio'
LEGACY_SERVICE = 'weintek-ai-studio'


def write_portable_configs(package: Path) -> Path:
    """Refresh this portable folder's client examples without editing client profiles."""
    package = package.resolve()
    command = package / 'App' / 'MaiiStudioMCP.exe'
    if not command.is_file():
        raise FileNotFoundError('找不到 App\\MaiiStudioMCP.exe，请完整解压便携包。')
    workspace = package / 'Workspace'
    env = {'MAII_PACKAGE_ROOT': str(package), 'MAII_WORKSPACE_DIR': str(workspace),
           'MAII_RUNTIME_DIR': str(workspace / '.maii-runtime')}
    entry = {'command': str(command), 'args': ['--stdio-bridge'], 'env': env}
    harness = {'serverName': SERVICE, 'transport': 'stdio', **entry, 'cwd': str(command.parent),
               'toolCallTimeoutMs': 300000, 'failOnStartupError': True}

    def as_json(value):
        return json.dumps(value, ensure_ascii=False, indent=2)

    def ps_literal(value):
        return "'" + value.replace("'", "''") + "'"

    toml = [f'[mcp_servers.{SERVICE}]', 'command = ' + as_json(str(command)), 'args = ["--stdio-bridge"]',
            'tool_timeout_sec = 300',
            '', f'[mcp_servers.{SERVICE}.env]', *(f'{key} = {as_json(val)}' for key, val in env.items())]
    flags = ' '.join('--env ' + ps_literal(k + '=' + v) for k, v in env.items())
    guide = ['以下命令供已安装 Codex CLI 的用户在 PowerShell 中执行。', '',
             f'codex mcp add {SERVICE} {flags} -- {ps_literal(str(command))} --stdio-bridge',
             f'codex mcp get {SERVICE}', '', '移动目录后，请启动 Maii 并使用新生成的配置更新已注册的客户端。']
    files = {
        'mcp-servers.json': as_json({'mcpServers': {SERVICE: entry}}),
        'deepseek-harness.json': as_json(harness),
        'deepseek-harness.patch.json': as_json({'insert': [{'id': SERVICE, 'name': '@deepseek-ai/dsh-mcp-client',
                                                            'config': harness}]}),
        'codex-config.toml': '\n'.join(toml),
        'Codex注册命令.txt': '\ufeff' + '\n'.join(guide),
    }
    directory = package / 'MCP' / '本机配置'
    if not directory.resolve().is_relative_to(package):
        raise OSError('本机配置目录须位于便携包内。')
    directory.mkdir(parents=True, exist_ok=True)
    for name, content in files.items():
        path = directory / name
        data = (content + '\n').encode('utf-8')
        try:
            if path.read_bytes() == data:
                continue
        except FileNotFoundError:
            pass
        draft = path.with_name(f'.{name}.{uuid4().hex}.tmp')
        try:
            draft.write_bytes(data)
            draft.replace(path)
        finally:
            draft.unlink(missing_ok=True)
    return directory


def refresh_portable_configs() -> str | None:
    if is_frozen():
        try:
            write_portable_configs(app_dir().parent)
        except OSError:
            return '本机 MCP 配置未刷新。请检查便携包及其目录写入权限，再运行「02-生成MCP配置.cmd」。'
    return None


def _safe(path, root):
    path, root = Path(path).absolute(), Path(root).absolute()
    if '..' in path.parts or '..' in root.parts or not path.is_relative_to(root):
        raise ValueError('配置路径须位于当前用户目录内。')
    for part in (root, *reversed(path.parents), path):
        if part.exists() or part.is_symlink():
            attrs = part.lstat()
            if stat.S_ISLNK(attrs.st_mode) or getattr(attrs,'st_file_attributes',0) & 0x400:
                raise ValueError('配置路径不能使用文件夹链接。')
    return path


def _entry(config):
    try:
        servers = config['mcpServers']
        entry = servers[SERVICE] if SERVICE in servers else servers[LEGACY_SERVICE]
        if not isinstance(entry,dict) or not isinstance(entry.get('command'),str) or not entry['command']:
            raise ValueError
        return json.loads(json.dumps(entry,ensure_ascii=False,allow_nan=False))
    except (ValueError,TypeError,KeyError):
        raise ValueError('MCP 配置不完整，请重新生成配置。') from None


def _merge(path, entry, root):
    path = _safe(path,root)
    old = path.read_bytes() if path.exists() else b''
    try:
        def reject_constant(value): raise ValueError('invalid number')
        data = json.loads(old.decode('utf-8-sig'),parse_constant=reject_constant) if old.strip() else {}
        if not isinstance(data,dict) or not isinstance(data.get('mcpServers',{}),dict):
            raise ValueError
    except (ValueError,UnicodeError):
        raise ValueError('原配置格式损坏，已跳过，请先修复后重试。') from None
    servers = data.setdefault('mcpServers', {})
    if servers.get(SERVICE) == entry and LEGACY_SERVICE not in servers:
        return False
    servers.pop(LEGACY_SERVICE, None)
    servers[SERVICE] = entry
    payload = json.dumps(data,ensure_ascii=False,indent=2,allow_nan=False).encode('utf-8')
    path.parent.mkdir(parents=True,exist_ok=True)
    draft = _safe(path.with_name('.'+path.name+'-'+uuid4().hex+'.tmp'),root)
    backup = _safe(path.with_name(path.name+'.bak'),root)
    try:
        draft.write_bytes(payload)
        # Do not replace a configuration changed by another application meanwhile.
        if (path.read_bytes() if path.exists() else b'') != old:
            raise ValueError('配置已被其他程序修改，请稍后重试。')
        if old.strip():
            backup.write_bytes(old)
        _safe(path,root)
        draft.replace(path)
    finally:
        draft.unlink(missing_ok=True)
    return True


def install_mcp_to_detected_clients(config_dict, *, user_home=None, appdata=None):
    home = Path(user_home or Path.home()).absolute()
    roaming = Path(appdata or os.environ.get('APPDATA',home/'AppData/Roaming')).absolute()
    entries = (
        ('Cursor',home/'.cursor',home/'.cursor/mcp.json'),
        ('Claude Desktop',roaming/'Claude',roaming/'Claude/claude_desktop_config.json'),
        ('Windsurf',home/'.codeium/windsurf',home/'.codeium/windsurf/mcp_config.json'),
        ('Cline',roaming/'Code/User/globalStorage/saoudrizwan.claude-dev',
         roaming/'Code/User/globalStorage/saoudrizwan.claude-dev/settings/cline_mcp_settings.json'),
    )
    entry = _entry(config_dict)
    installed, warnings, detected = [], [], []
    for name, directory, path in entries:
        try:
            _safe(path,home)
            if not directory.is_dir():
                continue
            detected.append(name)
            _merge(path,entry,home)
            installed.append(name)
        except ValueError as exc:
            warnings.append(f'{name}：{exc}')
        except OSError:
            warnings.append(f'{name}：配置未写入，请检查访问权限。')
    return {'installed':installed,'detected':detected,'warnings':warnings}


def export_mcp_config_file(path, config_dict):
    path = Path(path).absolute()
    # Export is a caller-selected destination; reject linked ancestors as well.
    _merge(path,_entry(config_dict),path.parent)
    return {'ok':True,'path':str(path)}
