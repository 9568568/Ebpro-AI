from contextlib import redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from core.mcp_installer import (install_mcp_to_detected_clients, export_mcp_config_file,
                                refresh_portable_configs, write_portable_configs)


class MCPInstallerTests(unittest.TestCase):
    def test_move_refreshes_all_five_configs_from_actual_executable(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            old = root / '旧位置'
            current = root / "新位置 Mary’s O'Brien 便携包"
            (old / 'App').mkdir(parents=True)
            (old / 'App/MaiiStudioMCP.exe').touch()
            directory = write_portable_configs(old)
            external_profile = root / "client.json"
            external_profile.write_bytes(b'{"mcpServers":{"keep":{}}}')
            self.assertEqual(len(list(directory.iterdir())), 5)
            old.rename(current)
            current = current.resolve()
            with patch('core.mcp_installer.is_frozen', return_value=True), \
                    patch('core.mcp_installer.app_dir', return_value=current/'App'), \
                    patch.dict(os.environ, {'MAII_PACKAGE_ROOT': str(old)}):
                self.assertIsNone(refresh_portable_configs())
            directory = current / 'MCP/本机配置'
            command = str(current / 'App/MaiiStudioMCP.exe')
            entry = json.loads((directory/'mcp-servers.json').read_bytes())['mcpServers']['maii-studio']
            self.assertEqual(entry['command'], command)
            self.assertEqual(entry['env']['MAII_PACKAGE_ROOT'], str(current))
            self.assertEqual(entry['env']['MAII_WORKSPACE_DIR'], str(current/'Workspace'))
            self.assertEqual(entry['env']['MAII_RUNTIME_DIR'], str(current/'Workspace/.maii-runtime'))
            harness = json.loads((directory/'deepseek-harness.json').read_bytes())
            self.assertEqual(harness['command'], command)
            self.assertGreaterEqual(harness['toolCallTimeoutMs'], 300000)
            self.assertEqual(harness['cwd'], str(current/'App'))
            harness_patch = json.loads((directory/'deepseek-harness.patch.json').read_bytes())
            self.assertEqual(harness_patch['insert'][0]['config'], harness)
            toml = (directory/'codex-config.toml').read_text('utf-8').splitlines()
            self.assertIn('command = ' + json.dumps(command, ensure_ascii=False), toml)
            guide = (directory/'Codex注册命令.txt').read_text('utf-8-sig')
            self.assertIn(command.replace("'", "''"), guide)
            for path in directory.iterdir():
                self.assertNotIn('旧位置', path.read_text('utf-8-sig'))
            stamp = {p.name:p.stat().st_mtime_ns for p in directory.iterdir()}
            write_portable_configs(current)
            self.assertEqual({p.name:p.stat().st_mtime_ns for p in directory.iterdir()}, stamp)
            self.assertEqual(external_profile.read_bytes(), b'{"mcpServers":{"keep":{}}}')

    def test_service_still_starts_if_optional_config_is_read_only(self):
        import mcp_cli
        output = StringIO()
        with patch('core.mcp_installer.is_frozen', return_value=True), \
                patch('core.mcp_installer.write_portable_configs', side_effect=PermissionError), \
                patch.object(mcp_cli, 'ensure_service_running', return_value={'ok': True}) as start, \
                redirect_stdout(output):
            self.assertEqual(mcp_cli.main(['--ensure-running']), 0)
        start.assert_called_once()
        status = json.loads(output.getvalue())
        self.assertTrue(status['ok'])
        self.assertIn('本机 MCP 配置未刷新', status['config_warning'])

    def test_merge_backup_empty_corrupt_and_absent_clients(self):
        config={'mcpServers':{'maii-studio':{'command':'MaiiStudioMCP.exe','args':['--stdio-bridge']}}}
        with TemporaryDirectory() as tmp:
            root=Path(tmp)
            kwargs=dict(user_home=root,appdata=root/'AppData/Roaming')
            self.assertEqual(install_mcp_to_detected_clients(config,**kwargs)['installed'],[])
            cursor=root/'.cursor/mcp.json'
            cursor.parent.mkdir()
            original={'mcpServers':{'existing':{'command':'keep'}, 'weintek-ai-studio':{'command':'old'},
                                    **config['mcpServers']},'theme':'dark'}
            cursor.write_text(json.dumps(original),encoding='utf-8')
            claude=root/'AppData/Roaming/Claude/claude_desktop_config.json'
            claude.parent.mkdir(parents=True)
            claude.write_bytes(b'')
            windsurf=root/'.codeium/windsurf/mcp_config.json'
            windsurf.parent.mkdir(parents=True)
            windsurf.write_bytes(b'{broken')
            result=install_mcp_to_detected_clients(config,**kwargs)
            self.assertEqual(result['installed'],['Cursor','Claude Desktop'])
            self.assertIn('损坏',result['warnings'][0])
            merged=json.loads(cursor.read_text(encoding='utf-8'))
            self.assertEqual(merged['theme'],'dark')
            self.assertEqual(merged['mcpServers']['existing'],{'command':'keep'})
            self.assertEqual(set(merged['mcpServers']), {'existing', 'maii-studio'})
            backup=cursor.with_name(cursor.name+'.bak')
            self.assertEqual(json.loads(backup.read_bytes()),original)
            self.assertEqual(json.loads(claude.read_bytes()),config)
            self.assertEqual(windsurf.read_bytes(),b'{broken')
            self.assertFalse(windsurf.with_name(windsurf.name+'.bak').exists())
            stamp=cursor.stat().st_mtime_ns
            install_mcp_to_detected_clients(config,**kwargs)
            self.assertEqual(cursor.stat().st_mtime_ns,stamp)
            exported=root/'export/config.json'
            export_mcp_config_file(exported,config)
            self.assertEqual(json.loads(exported.read_bytes()),config)

    def test_invalid_configs_and_linked_paths_are_rejected(self):
        with TemporaryDirectory() as tmp:
            root=Path(tmp)
            for config in ({},{'mcpServers':[]},{'mcpServers':{'weintek-ai-studio':{}}}):
                with self.assertRaises(ValueError): export_mcp_config_file(root/'out.json',config)
            from core.mcp_installer import _safe
            with self.assertRaises(ValueError): _safe(root.parent/'escape.json',root)
            from unittest.mock import patch
            fake=type('Attrs',(),{'st_mode':0,'st_file_attributes':0x400})()
            (root/'linked').mkdir()
            original=Path.lstat
            def metadata(path,*a,**kw):
                return fake if path.name=='linked' else original(path,*a,**kw)
            with patch.object(Path,'lstat',metadata),self.assertRaises(ValueError):
                _safe(root/'linked/mcp.json',root)
