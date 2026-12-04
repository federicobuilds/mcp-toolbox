import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


SCRIPT = Path(__file__).with_name('source-sync.py')


class SourceSyncTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        (self.root / 'scripts').mkdir()
        shutil.copyfile(SCRIPT, self.root / 'scripts/source-sync.py')
        self.source = self.root / 'local'
        self.source.mkdir()
        (self.source / 'code.py').write_text('reviewed source')
        self.target = self.root / 'servers/code.py'
        self.target.parent.mkdir()
        self.target.write_text('reviewed source')
        self.entry = dict(target='servers/code.py', source='code.py', mode='mirror',
                          source_sha256=self.hash('reviewed source'), target_sha256=self.hash('reviewed source'))

    @staticmethod
    def hash(value):
        return hashlib.sha256(value.encode()).hexdigest()

    def run_sync(self, *args):
        (self.root / 'source-sync.json').write_text(json.dumps({'files': [self.entry]}))
        return subprocess.run([sys.executable, str(self.root / 'scripts/source-sync.py'),
                               '--source-root', str(self.source), *args], capture_output=True, text=True)

    def test_check_and_restore_missing_approved_file(self):
        self.assertEqual(self.run_sync('--check').returncode, 0)
        self.target.unlink()
        self.assertNotEqual(self.run_sync('--check').returncode, 0)
        self.assertEqual(self.run_sync('--write').returncode, 0)
        self.assertEqual(self.target.read_text(), 'reviewed source')

    def test_unknown_source_and_repository_changes_are_not_copied(self):
        self.target.write_text('repository edit')
        self.assertNotEqual(self.run_sync('--write').returncode, 0)
        self.assertEqual(self.target.read_text(), 'repository edit')
        self.target.unlink()
        (self.source / 'code.py').write_text('unreviewed source')
        self.assertNotEqual(self.run_sync('--write').returncode, 0)
        self.assertFalse(self.target.exists())

    def test_reviewed_variant_is_never_overwritten(self):
        self.target.write_text('portable variant')
        self.entry.update(mode='reviewed-variant', target_sha256=self.hash('portable variant'))
        self.assertEqual(self.run_sync('--write').returncode, 0)
        self.assertEqual(self.target.read_text(), 'portable variant')
        self.target.unlink()
        self.assertNotEqual(self.run_sync('--write').returncode, 0)

    def test_reviewed_update_requires_matching_previous_hash(self):
        (self.source / 'code.py').write_text('new reviewed source')
        self.entry.update(source_sha256=self.hash('new reviewed source'), target_sha256=self.hash('new reviewed source'),
                          previous_target_sha256=self.hash('reviewed source'))
        self.assertEqual(self.run_sync('--write').returncode, 0)
        self.assertEqual(self.target.read_text(), 'new reviewed source')

    def test_symlink_and_traversal_are_rejected(self):
        self.target.unlink()
        self.target.symlink_to(self.source / 'code.py')
        self.assertNotEqual(self.run_sync('--write').returncode, 0)
        self.entry['source'] = '../outside.py'
        self.assertNotEqual(self.run_sync('--write').returncode, 0)


if __name__ == '__main__':
    unittest.main()
