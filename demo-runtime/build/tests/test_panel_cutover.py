from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from deploy import install_commands
from switch_install import DATA, switch


class CutoverTests(unittest.TestCase):
    def test_select_repeat_restore_preserves_data_and_selectors(self):
        with tempfile.TemporaryDirectory() as directory, patch('switch_install.stopped'):
            root = Path(directory)
            old, new, commands = root/'old', root/'new', root/'bin'
            for path in (old, new):
                for name in DATA:
                    (path/name).mkdir(parents=True)
            (new/'install-provenance.json').write_text('{}')
            (old/'state/history').write_text('user data')
            install_commands(old, commands)
            prior = (commands/'hermes-box-voice').read_bytes()
            for _ in range(2):
                switch(old, new, False, commands)
                self.assertEqual((new/'state/history').read_text(), 'user data')
                self.assertIn(str(new), (commands/'hermes-box-voice').read_text())
            for _ in range(2):
                switch(old, new, True, commands)
                self.assertEqual((commands/'hermes-box-voice').read_bytes(), prior)
                self.assertFalse((new/'state').is_symlink())
            self.assertEqual((old/'state/history').read_text(), 'user data')
