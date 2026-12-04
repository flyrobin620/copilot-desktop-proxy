"""Credential helper cold/warm startup and owned local configuration migration."""
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import claude_desktop as desktop
import test_claude_desktop as fixtures

from tests import ROOT
from paths import proxy_port, proxy_url
from diagnostics import load_options
from configure_claude import configure, GatewayConflict
from supervisor import scheduled_run


class HelperConfigurationTests(unittest.TestCase):
    def test_migration_of_sealed_placeholder_remains_checkable_and_restorable(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            state = root / 'state.json'
            registry = fixtures.MemoryRegistry()
            registry.writable = False
            desktop.configure_desktop('enable', registry, state, root)
            entry = root / 'Claude-3p' / 'configLibrary' / (desktop.LOCAL_ENTRY_ID + '.json')
            values = json.loads(entry.read_text())
            values['inferenceGatewayApiKey'] = 'synthetic-sealed-placeholder'
            entry.write_text(json.dumps(values))
            desktop.configure_desktop('enable-helper', registry, state, root, dry_run=True)
            self.assertEqual(json.loads(entry.read_text()), values)
            desktop.configure_desktop('enable-helper', registry, state, root)
            self.assertEqual(json.loads(entry.read_text()), desktop.HELPER_VALUES)
            self.assertTrue(desktop.configure_desktop('status', registry, state, root)['configured'])
            desktop.configure_desktop('enable', registry, state, root)
            self.assertEqual(json.loads(entry.read_text()), desktop.HELPER_VALUES)
            desktop.configure_desktop('restore', registry, state, root)
            self.assertFalse(entry.exists())

    def test_migration_preserves_unrelated_user_changes(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            state = root / 'state.json'
            registry = fixtures.MemoryRegistry()
            registry.writable = False
            desktop.configure_desktop('enable', registry, state, root)
            entry = root / 'Claude-3p' / 'configLibrary' / (desktop.LOCAL_ENTRY_ID + '.json')
            values = {**desktop.LOCAL_VALUES, 'coworkTabEnabled': False}
            entry.write_text(json.dumps(values))
            with self.assertRaises(desktop.ConfigurationError):
                desktop.configure_desktop('enable-helper', registry, state, root)
            self.assertEqual(json.loads(entry.read_text()), values)


class EndpointConfigurationTests(unittest.TestCase):
    def test_port_configuration_is_validated(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            self.assertEqual(proxy_port(root), 8787)
            path = root / 'proxy-options.json'
            path.write_text('{"port":18787}', encoding='utf-8-sig')
            self.assertEqual(proxy_url(root), 'http://127.0.0.1:18787')
            self.assertEqual(load_options(root)['port'], 18787)
            for value in (0, -1, 65536, True, '18787', 18787.0, None):
                path.write_text(json.dumps({'port': value}))
                with self.subTest(value=value), self.assertRaises(ValueError):
                    proxy_port(root)
                with self.subTest(value=value), self.assertRaises(ValueError):
                    load_options(root)

    def test_scheduled_recovery_uses_current_port_and_honors_stop(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            (root / '.run').mkdir()
            (root / 'proxy-options.json').write_text('{"port":18787}')
            (root / '.run/recovery-options.json').write_text('{"port":8787,"effort":"high"}')
            with patch('supervisor.Supervisor') as supervisor:
                scheduled_run(root)
                supervisor.assert_called_once_with(root, 18787, 'high')
                supervisor.return_value.run.assert_called_once()
                supervisor.reset_mock()
                (root / '.run/stop').touch()
                scheduled_run(root)
                supervisor.assert_not_called()

    def test_cli_port_migration_requires_owned_hook(self):
        with TemporaryDirectory() as temp:
            settings = Path(temp) / 'settings.json'
            configure(settings, quiet=True)
            data = json.loads(settings.read_text())
            data['env'].update(ANTHROPIC_BASE_URL='http://127.0.0.1:19876', UNRELATED='keep')
            settings.write_text(json.dumps(data))
            with patch('configure_claude.PROXY_URL', 'http://127.0.0.1:18787'):
                configure(settings, quiet=True, preserve_existing_gateway=True)
                migrated = json.loads(settings.read_text())
                self.assertEqual(migrated['env']['ANTHROPIC_BASE_URL'], 'http://127.0.0.1:18787')
                self.assertEqual(migrated['env']['UNRELATED'], 'keep')
                data.pop('hooks')
                settings.write_text(json.dumps(data))
                before = settings.read_bytes()
                with self.assertRaises(GatewayConflict):
                    configure(settings, quiet=True, preserve_existing_gateway=True)
                self.assertEqual(settings.read_bytes(), before)

    def test_desktop_port_migration_is_owned_idempotent_and_recoverable(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            state_path = root / 'state.json'
            registry = fixtures.MemoryRegistry()
            registry.writable = False
            desktop.configure_desktop('install', registry, state_path, root)
            entry = root / 'Claude-3p/configLibrary' / (desktop.LOCAL_ENTRY_ID + '.json')
            state = json.loads(state_path.read_text())
            state['values']['inferenceGatewayBaseUrl'] = 'http://127.0.0.1:19876/desktop'
            state_path.write_text(json.dumps(state))
            entry.write_text(json.dumps(state['values']))
            before = entry.read_bytes()
            desktop.configure_desktop('install', registry, state_path, root, dry_run=True)
            self.assertEqual(entry.read_bytes(), before)
            # Simulate interruption between updating the entry and its manifest.
            with patch('claude_desktop.save_state', side_effect=OSError('synthetic interruption')):
                with self.assertRaises(OSError):
                    desktop.configure_desktop('install', registry, state_path, root)
            result = desktop.configure_desktop('install', registry, state_path, root)
            self.assertTrue(result['restart_required'])
            self.assertEqual(json.loads(entry.read_text()), desktop.HELPER_VALUES)
            again = desktop.configure_desktop('install', registry, state_path, root)
            self.assertFalse(again['restart_required'])
            desktop.configure_desktop('restore', registry, state_path, root)
            self.assertFalse(entry.exists())

    def test_restore_after_port_change_removes_owned_route_only(self):
        from restore_claude import restore_settings
        with TemporaryDirectory() as temp:
            settings = Path(temp) / 'settings.json'
            configure(settings, quiet=True)
            data = json.loads(settings.read_text())
        for proxy_url_value in ('http://127.0.0.1:18787', None):
            with self.subTest(proxy_url=proxy_url_value), \
                    patch('restore_claude.PROXY_URL', proxy_url_value):
                old = {**data, 'env': {**data['env'], 'ANTHROPIC_BASE_URL': 'http://127.0.0.1:8787'}}
                restored, counts = restore_settings(old)
                self.assertNotIn('ANTHROPIC_BASE_URL', restored.get('env', {}))
                self.assertEqual(counts['session_hooks_removed'], 1)
                # Without our hook a loopback route on another port belongs to someone else.
                foreign = {'env': {'ANTHROPIC_BASE_URL': 'http://127.0.0.1:9999', 'ANTHROPIC_MODEL': 'x'}}
                self.assertEqual(restore_settings(foreign)[0], foreign)

    def test_damaged_listener_setting_allows_only_status_and_restore(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            state_path = root / 'state.json'
            registry = fixtures.MemoryRegistry()
            registry.writable = False
            desktop.configure_desktop('install', registry, state_path, root)
            entry = root / 'Claude-3p/configLibrary' / (desktop.LOCAL_ENTRY_ID + '.json')
            with patch('configure_claude.PROXY_URL', None), self.assertRaises(ValueError):
                configure(root / 'settings.json', quiet=True)
            with patch('claude_desktop.BASE_URL', None):
                for mode in ('install', 'enable', 'enable-helper', 'migrate'):
                    with self.subTest(mode=mode), self.assertRaises(desktop.ConfigurationError) as caught:
                        desktop.configure_desktop(mode, registry, state_path, root)
                    self.assertEqual(str(caught.exception), 'invalid_proxy_options')
                self.assertTrue(entry.exists())
                self.assertFalse(desktop.configure_desktop('status', registry, state_path, root)['configured'])
                desktop.configure_desktop('restore', registry, state_path, root)
            self.assertFalse(entry.exists())
            self.assertFalse(state_path.exists())

    def test_desktop_port_migration_preserves_changed_configuration(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            state_path = root / 'state.json'
            registry = fixtures.MemoryRegistry()
            registry.writable = False
            desktop.configure_desktop('install', registry, state_path, root)
            entry = root / 'Claude-3p/configLibrary' / (desktop.LOCAL_ENTRY_ID + '.json')
            state = json.loads(state_path.read_text())
            state['values']['inferenceGatewayBaseUrl'] = 'http://127.0.0.1:19876/desktop'
            state_path.write_text(json.dumps(state))
            entry.write_text(json.dumps({**state['values'], 'coworkTabEnabled': False}))
            before = entry.read_bytes()
            with self.assertRaises(desktop.ConfigurationError):
                desktop.configure_desktop('install', registry, state_path, root)
            self.assertEqual(entry.read_bytes(), before)


@unittest.skipUnless(os.name == 'nt' and shutil.which('powershell.exe'), 'Windows helper')
class HelperProcessTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory(prefix="proxy helper ' ")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        shutil.copyfile(ROOT / 'scripts' / 'claude-gateway-auth.ps1', self.root / 'claude-gateway-auth.ps1')
        (self.root / 'launcher-common.ps1').write_text('''
function Get-ProxyHealth {
    param([string]$Path)
    if (Test-Path -LiteralPath (Join-Path $PSScriptRoot 'alive')) {
        return @{service='copilot-desktop-proxy'}
    }
    return $null
}
''')
        (self.root / 'start.ps1').write_text('''
Write-Output 'startup output must not become a credential'
New-Item -ItemType File -Path (Join-Path $PSScriptRoot 'alive') -Force | Out-Null
Add-Content -LiteralPath (Join-Path $PSScriptRoot 'launches') -Value 'started'
exit 0
''')

    def invoke(self):
        return subprocess.run(['powershell.exe', '-NoProfile', '-NonInteractive', '-ExecutionPolicy',
            'Bypass', '-File', str(self.root / 'claude-gateway-auth.ps1')], capture_output=True,
            text=True, encoding='utf-8', errors='replace', timeout=15)

    def test_cold_start_then_warm_start_print_only_placeholder(self):
        for _ in range(2):
            result = self.invoke()
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout.strip(), 'local-copilot-placeholder')
        self.assertEqual((self.root / 'launches').read_text().strip(), 'started')

    def test_start_failure_does_not_emit_a_credential(self):
        (self.root / 'start.ps1').write_text('exit 1')
        result = self.invoke()
        self.assertEqual(result.returncode, 1)
        self.assertNotIn('local-copilot-placeholder', result.stdout)

    def test_port_error_reports_only_fixed_fields(self):
        (self.root / 'start.ps1').write_text("Write-Output 'PRIVATE_OUTPUT COPILOT_PROXY_PORT_UNAVAILABLE:8787:10013'; exit 1")
        result = self.invoke()
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stdout, '')
        self.assertIn('port 8787 is unavailable (Windows socket error 10013)', result.stderr)
        self.assertNotIn('PRIVATE_OUTPUT', result.stderr)


@unittest.skipUnless(os.name == 'nt' and shutil.which('powershell.exe'), 'Windows startup recovery')
class StalePidStartupTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory(prefix="proxy reboot ' ")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        for folder in ('scripts', 'src', '.run'):
            (self.root / folder).mkdir()
        for name in ('launcher-common.ps1', 'start.ps1', 'claude-gateway-auth.ps1'):
            shutil.copyfile(ROOT / 'scripts' / name, self.root / 'scripts' / name)
        # Exercise the real bind check on an ephemeral port, independent of the
        # machine's production port and Windows reserved-port ranges.
        with socket.socket() as listener:
            listener.bind(('127.0.0.1', 0))
            port = listener.getsockname()[1]
        (self.root / 'proxy-options.json').write_text(json.dumps({'port': port}))
        # Real launcher/ownership logic; substitute only health, Python resolution,
        # and external side effects. Never register tasks or stop real processes.
        common = self.root / 'scripts/launcher-common.ps1'
        with common.open('a', encoding='utf-8') as stream:
            stream.write("\nfunction Resolve-ProxyPython { return '" + sys.executable.replace("'", "''") + "' }\n")
            stream.write('''
function Get-ProxyHealth {
    param([int]$Port, [string]$Path)
    if (Test-Path -LiteralPath (Join-Path $ProxyRoot 'alive')) {
        return @{service='copilot-desktop-proxy';status='ready'}
    }
}
''')
        (self.root / 'scripts/recovery-task.ps1').write_text('exit 1')
        (self.root / 'scripts/stop.ps1').write_text("throw 'Unexpected attempt to stop a process'")
        (self.root / 'src/refresh_models.py').write_text('pass')
        (self.root / '.run/supervisor.json').write_text(json.dumps({
            'phase': 'running', 'supervisor_pid': os.getpid(), 'worker_pid': os.getpid()}))
        (self.root / 'src/supervisor.py').write_text('''import json, sys
from pathlib import Path
root = Path(__file__).resolve().parent.parent
mode = sys.argv[1]
with (root / 'calls').open('a') as stream:
    stream.write(mode + '\\n')
if mode == 'start':
    (root / 'alive').touch()
    (root / 'server.pid').write_text('123')
print(json.dumps({'running': (root / 'alive').exists(), 'supervisor_pid': 123}))
''')

    def invoke(self, script='claude-gateway-auth.ps1'):
        return subprocess.run(['powershell.exe', '-NoProfile', '-NonInteractive', '-ExecutionPolicy',
            'Bypass', '-File', str(self.root / 'scripts' / script)], capture_output=True,
            text=True, encoding='utf-8', errors='replace', timeout=30)

    def test_cold_start_recovers_stale_pid_then_warm_start_does_not_restart(self):
        # The test runner's live PID represents the unrelated process assigned the
        # old worker's PID after reboot. Also cover interrupted PID writes.
        for record in (str(os.getpid()), '', 'truncated', '0', '-1', '999999999999999'):
            with self.subTest(record=record):
                for name in ('alive', 'calls'):
                    (self.root / name).unlink(missing_ok=True)
                (self.root / 'server.pid').write_text(record)
                for _ in range(2):
                    result = self.invoke()
                    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                    self.assertEqual(result.stdout.strip(), 'local-copilot-placeholder')
                calls = (self.root / 'calls').read_text().splitlines()
                self.assertEqual(calls.count('start'), 1)
                self.assertEqual((self.root / 'server.pid').read_text(), '123')

    def test_stop_lookup_still_rejects_unrelated_process(self):
        (self.root / 'server.pid').write_text(str(os.getpid()))
        (self.root / 'scripts/probe.ps1').write_text('''
. (Join-Path $PSScriptRoot 'launcher-common.ps1')
Get-OwnedProxyProcess
''')
        result = self.invoke('probe.ps1')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('PID belongs to another process', result.stderr)
        self.assertEqual((self.root / 'server.pid').read_text(), str(os.getpid()))

    def test_stop_discards_stale_pid_without_failing_or_killing(self):
        shutil.copyfile(ROOT / 'scripts' / 'stop.ps1', self.root / 'scripts' / 'stop.ps1')
        for record in (str(os.getpid()), 'truncated', '0'):
            with self.subTest(record=record):
                (self.root / 'server.pid').write_text(record)
                result = self.invoke('stop.ps1')
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertIn('stopped', result.stdout)
                self.assertFalse((self.root / 'server.pid').exists())

    def test_occupied_port_fails_before_arming_watchdog(self):
        with socket.socket() as listener:
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            listener.bind(('127.0.0.1', 0))
            listener.listen()
            port = listener.getsockname()[1]
            (self.root / 'proxy-options.json').write_text(json.dumps({'port': port}))
            (self.root / 'server.pid').write_text(str(os.getpid()))
            result = self.invoke()
            self.assertEqual(result.returncode, 1)
            self.assertEqual(result.stdout, '')
            self.assertIn(f'port {port} is unavailable', result.stderr)
            self.assertEqual((self.root / 'calls').read_text().splitlines(), ['status'])
            self.assertFalse((self.root / 'alive').exists())

    def test_owned_worker_remains_identifiable_in_both_modes(self):
        (self.root / 'server.pid').write_text('123')
        (self.root / 'scripts/probe.ps1').write_text('''
. (Join-Path $PSScriptRoot 'launcher-common.ps1')
function Get-CimInstance {
    return [pscustomobject]@{ProcessId=123; CommandLine=('python.exe -B "' + $script:workerPath + '" --port 8787')}
}
foreach ($relative in @('src\\server.py', 'server.py')) {
    $script:workerPath = Join-Path $ProxyRoot $relative
    if ((Get-OwnedProxyProcess).ProcessId -ne 123) { throw 'Owned worker lost' }
    if ((Get-OwnedProxyProcess -IgnoreStalePid).ProcessId -ne 123) { throw 'Owned worker ignored' }
}
''')
        result = self.invoke('probe.ps1')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


if __name__ == '__main__':
    unittest.main()
