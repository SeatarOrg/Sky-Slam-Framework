"""Exercise the launcher gates with a stub in place of the Windows UAC prompt."""
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(sys.platform == 'win32', 'Windows launchers')
class LauncherTests(unittest.TestCase):
    def test_gate_and_navigation_alias(self):
        gate = (ROOT / 'start_live.bat').read_text().split('cd /d')[0]
        for path in [*ROOT.glob('start_*.bat'), *ROOT.glob('modules/*/*.bat'), *ROOT.glob('modules/*/*.cmd')]:
            with self.subTest(path=path):
                content = path.read_text(encoding='utf-8')
                if path.name == 'start_navigation.bat':
                    self.assertIn('call "%~dp0start_live.bat" %*', content)
                else:
                    self.assertTrue(content.startswith(gate))
        self.assertIn('-Verb RunAs', gate)
        self.assertIn('IsInRole', gate)

    def test_simulated_admin_cancel_and_command_line(self):
        gate = (ROOT / 'start_live.bat').read_text().split('cd /d')[0]
        check = gate.split('-Command "if (')[1].split(') { exit 42 }')[0]
        with tempfile.TemporaryDirectory(prefix='Sky & Demo ') as directory:
            path = Path(directory) / 'Launch Me.cmd'
            for admin, cancel, args, expected in [
                    (True, False, '', 17), (False, True, '', 1),
                    (False, False, '', 0), (False, True, '--check', 17)]:
                # Remove the real process launch entirely before executing any script.
                body = gate.replace(check, '$true' if admin else '$false')
                start, rest = body.split('Start-Process -FilePath ')
                _, end = rest.split(' -ErrorAction Stop')
                stub = "throw 'cancel'" if cancel else "Write-Output $env:SKY_LAUNCHER"
                body = start + stub + end + 'exit /b 17\n'
                self.assertNotIn('RunAs', body)
                path.write_text(body, encoding='ascii')
                run = subprocess.run(['cmd.exe', '/d', '/c', 'call', path.name, args] if args else
                                     ['cmd.exe', '/d', '/c', 'call', path.name],
                                     cwd=directory, capture_output=True, timeout=10)
                self.assertEqual(run.returncode, expected, (run.stdout, run.stderr))
                if not expected:
                    self.assertIn(b'Launch Me.cmd', run.stdout)
