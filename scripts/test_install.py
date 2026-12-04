"""Exercise the public entry point in an unrelated Git project."""
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

SOURCE = Path(__file__).resolve().parents[1]


class InstallTest(unittest.TestCase):
    def test_preview_upgrade_and_customizations(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp) / 'demo'
            subprocess.run(['git', 'init', '-q', project], check=True)
            package = Path(tmp) / 'package'
            shutil.copytree(SOURCE, package, ignore=shutil.ignore_patterns('.git', '__pycache__'))
            def install(*args):
                return subprocess.check_output([package / 'install.sh', *args, project], text=True)
            install('--preview')
            self.assertEqual([p.name for p in project.iterdir()], ['.git'])
            install()
            original = package / 'skills/mad-resume/SKILL.md'
            original.write_text('new release')
            local = project / '.claude/skills/mad-resume/SKILL.md'
            local.write_text('project-specific')
            other = project / '.agents/skills/mad-resume/SKILL.md'
            preview = install('--preview')
            self.assertIn('UPDATE .agents/skills/mad-resume/SKILL.md', preview)
            self.assertIn('KEEP (local changes or unmanaged) .claude/skills/mad-resume/SKILL.md', preview)
            self.assertNotEqual(other.read_text(), 'new release')
            install('--upgrade')
            self.assertEqual(other.read_text(), 'new release')
            self.assertEqual(local.read_text(), 'project-specific')
            self.assertEqual(install('--upgrade').count('UPDATE '), 0)


if __name__ == '__main__':
    unittest.main()
