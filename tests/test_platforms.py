"""macOS / Windows branches, checked on any system (the real ones run in GitHub Actions)."""
import json
import os
from pathlib import Path
import plistlib
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from app import clipboard, desktop, memory, network, paths, sources
from app.downloads.files import sanitize_filename

ROOT = Path(__file__).resolve().parent.parent
SCUTIL = """<dictionary> {
  ExceptionsList : <array> {
    0 : *.local
    1 : 169.254/16
  }
  HTTPEnable : 1
  HTTPPort : 7890
  HTTPProxy : 127.0.0.1
  HTTPSEnable : 0
  HTTPSProxy : eski.example
  HTTPSPort : 1
  SOCKSEnable : 1
  SOCKSPort : 7891
  SOCKSProxy : 127.0.0.1
}
"""
VM_STAT = """Mach Virtual Memory Statistics: (page size of 16384 bytes)
Pages free:                               10000.
Pages active:                            300000.
Pages inactive:                           20000.
Pages speculative:                         1000.
Pages throttled:                              0.
Pages purgeable:                           2000.
"""


class MacTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name)
        for patcher in (patch.object(sys, 'platform', 'darwin'), patch.object(Path, 'home', return_value=self.home)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_folders(self):
        with patch.dict(os.environ):
            for name in ('MULTITOOL_DATA_DIR', 'TRANSKRIPT_DATA_DIR', 'MULTITOOL_DOWNLOAD_DIR'):
                os.environ.pop(name, None)
            if os.name != 'nt':
                self.assertEqual(paths.data_directory(), self.home / 'Library/Application Support/MultiTool')
                self.assertEqual(paths.model_directory(), self.home / 'Library/Caches/MultiTool/models')
                self.assertEqual(paths.downloads_directory(), self.home / 'Downloads')

    def test_browser_profiles(self):
        folder = self.home / 'Library/Application Support/Google/Chrome'
        folder.mkdir(parents=True)
        self.assertEqual(sources.browser_profile_roots()['chrome'], [str(folder)])

    def test_system_proxy(self):
        found = network.mac_candidates(network.mac_values(SCUTIL))
        self.assertEqual([c.proxy for c in found], ['http://127.0.0.1:7890', 'socks5h://127.0.0.1:7891'])
        self.assertIn('*.local', found[0].bypass)
        self.assertEqual(network.mac_candidates({}), [])

    def test_free_memory(self):
        self.assertEqual(memory.mac_available(VM_STAT), 33000 * 16384)
        self.assertIsNone(memory.mac_available('boş'))

    @unittest.skipIf(os.name == 'nt', 'os.name decides first')
    def test_clipboard_notification_and_power(self):
        self.assertIsNotNone(clipboard.system_reader())
        command = desktop.notification_command('Bitti "x"', 'a\\" & do shell script "id"')
        self.assertEqual(command[-2:], ['Bitti "x"', 'a\\" & do shell script "id"'])
        self.assertNotIn('do shell', ' '.join(command[:-2]))
        self.assertIn('shut down', desktop.power_command('shutdown')[-1])

    @unittest.skipIf(os.name == 'nt', 'os.name decides first')
    def test_native_bridge(self):
        sys.path.insert(0, str(ROOT / 'tools'))
        self.addCleanup(sys.path.remove, str(ROOT / 'tools'))
        import install_native_host
        with patch.object(install_native_host, 'data_directory', return_value=self.home / 'veri'), patch('builtins.print'):
            install_native_host.install()
        manifest = json.loads((self.home / 'Library/Application Support/Google/Chrome/NativeMessagingHosts'
                               / (install_native_host.HOST_NAME + '.json')).read_text())
        self.assertTrue(os.access(manifest['path'], os.X_OK))


class InstallerFileTests(unittest.TestCase):
    @unittest.skipIf(os.name == 'nt', 'needs bash')
    def test_mac_application_bundle(self):
        with tempfile.TemporaryDirectory() as folder:
            subprocess.run(['bash', str(ROOT / 'install-macos.sh')], check=True, capture_output=True,
                           env={**os.environ, 'MULTITOOL_APP_DIR': folder})
            app = Path(folder) / 'MultiTool.app/Contents'
            info = plistlib.loads((app / 'Info.plist').read_bytes())
            program = app / 'MacOS' / info['CFBundleExecutable']
            self.assertTrue(os.access(program, os.X_OK))
            self.assertIn('start.sh', program.read_text())

    def test_windows_scripts_stay_ascii(self):
        for name in ('setup.ps1', 'setup.cmd', 'start.cmd'):
            (ROOT / name).read_bytes().decode('ascii')

    def test_no_empty_array_expansion_for_the_old_bash_of_macos(self):
        for name in ('setup.sh', 'start.sh'):
            text = (ROOT / name).read_text(encoding='utf-8')
            for array in ('SYNC_EXTRA', 'SETUP_ARGS'):
                self.assertNotIn(f' "${{{array}[@]}}"', text)

    def test_names_windows_refuses(self):
        for name in ('con.txt', 'a:b?.mp4', 'son. '):
            clean = sanitize_filename(name)
            self.assertFalse(set(clean) & set('<>:"/\\|?*'))
            self.assertNotEqual(clean.split('.')[0].lower(), 'con')
            self.assertEqual(clean, clean.rstrip('. '))


if __name__ == '__main__':
    unittest.main()
