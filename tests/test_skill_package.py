from pathlib import Path
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SKILL = ROOT / 'skills' / 'borrower-scoring'


class InstalledSkillTests(unittest.TestCase):
    def test_copied_skill_runs_without_sibling_checkout(self):
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            target = base / 'installed with spaces' / 'borrower-scoring'
            shutil.copytree(SKILL, target, ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))
            env = {**os.environ, 'BORROWER_SCORING_PYTHON': sys.executable,
                   'PYTHONPYCACHEPREFIX': str(base / 'pycache'), 'PYTHONPATH': ''}
            result = subprocess.run(['bash', str(target/'scripts/borrower-scoring'), 'capabilities'],
                                    cwd=base, env=env, text=True, capture_output=True)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            data = json.loads(result.stdout)
            self.assertEqual(data['operation'], 'capabilities')
            self.assertTrue(any(c['key'] == 'egrul' for c in data['capabilities']))

    def test_copied_skill_can_confirm_plan_and_export_offline(self):
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            target = base/'installed skill'/'borrower-scoring'
            shutil.copytree(SKILL, target, ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))
            deal = base/'deal'
            deal.mkdir()
            run = deal/'03 Проверка'/'test-run'
            plan = {'schema_version':1, 'deal_id':'package-test', 'project_dir':str(deal),
                    'participants':[{'id':'synthetic','kind':'person','name':'Искусственный Участник',
                                     'roles':['поручитель']}],
                    'limits':{'timeout_seconds':1,'max_pages':1},'template':None}
            input_file=base/'plan.json'
            input_file.write_text(json.dumps(plan,ensure_ascii=False))
            env={**os.environ,'BORROWER_SCORING_PYTHON':sys.executable,'PYTHONPATH':'',
                 'PYTHONPYCACHEPREFIX':str(base/'pycache')}
            command=['bash',str(target/'scripts/borrower-scoring'),'--run-dir',str(run)]
            def call(*args):
                result=subprocess.run(command+list(args),cwd=base,env=env,text=True,capture_output=True)
                self.assertEqual(result.returncode,0,result.stdout+result.stderr)
                return json.loads(result.stdout)
            draft=call('plan','--input',str(input_file))
            self.assertFalse(draft['confirmed'])
            self.assertTrue(call('confirm','--hash',draft['plan_hash'])['confirmed'])
            report=call('export')
            self.assertIsNone(report['workbook'])
            self.assertTrue(Path(report['collection_export']).is_file())
            self.assertFalse(list(deal.rglob('*.xlsx')))
            self.assertFalse(report['ready'])
            self.assertEqual(sum(report['counts'].values()),14)

    def test_public_snapshot_excludes_source_documents_and_previews(self):
        manifest = json.loads((SKILL / 'MANIFEST.json').read_text())
        excluded = {'.pdf', '.png', '.xlsx', '.docx'}
        self.assertFalse([name for name in manifest['files'] if Path(name).suffix.lower() in excluded])

    def test_package_check_detects_runtime_drift_without_rewriting(self):
        with tempfile.TemporaryDirectory() as folder:
            target=Path(folder)/'borrower-scoring'
            shutil.copytree(SKILL,target,ignore=shutil.ignore_patterns('__pycache__','*.pyc'))
            command=[sys.executable,str(ROOT/'scripts/build_skill.py'),'--output',str(target),'--check']
            self.assertEqual(subprocess.run(command,capture_output=True).returncode,0)
            modified=target/'runtime/src/borrower_scoring/catalog.py'
            modified.write_text(modified.read_text()+'\n# unexpected local change\n')
            before=modified.read_bytes()
            result=subprocess.run(command,text=True,capture_output=True)
            self.assertEqual(result.returncode,1,result.stdout+result.stderr)
            self.assertIn('runtime/src/borrower_scoring/catalog.py',json.loads(result.stdout)['changed'])
            self.assertEqual(modified.read_bytes(),before)

    def test_all_local_instruction_links_stay_inside_copied_skill_and_exist(self):
        with tempfile.TemporaryDirectory() as folder:
            target=Path(folder)/'borrower-scoring'
            shutil.copytree(SKILL,target,ignore=shutil.ignore_patterns('__pycache__','*.pyc'))
            for document in target.rglob('*.md'):
                for link in re.findall(r'\]\(([^)]+)\)',document.read_text()):
                    if '://' in link or link.startswith('#'):
                        continue
                    linked=(document.parent/link.split('#',1)[0]).resolve()
                    self.assertTrue(linked.is_relative_to(target.resolve()),str(document)+': '+link)
                    self.assertTrue(linked.exists(),str(document)+': '+link)


if __name__ == '__main__':
    unittest.main()
