"""A failed FX writer resumes with the frozen plan and existing quote inputs."""
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from market_rates.common import load, save
from market_rates.table_validation import sha
from scripts import run_fx_promo


class FxResumeTests(unittest.TestCase):
    def test_invalid_quote_plan_archives_saved_files_and_rebuilds_from_frozen_inputs(self):
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            source, base, out = (root/name for name in ('source', 'base', 'draft'))
            save(source/'run.json', {'fx_sources': []})
            base_plan = base/'table-validation-plan.json'
            save(base_plan, {'kind': 'board-wide'})
            template = root/'template.xlsx'
            template.write_bytes(b'frozen workbook')
            report = out/'report.xlsx'
            inputs = {'base_plan': str(base_plan), 'source_run': str(source),
                      'source_sha256': sha(source/'run.json')}
            frozen = {**inputs, 'kind': 'fx-promo', 'output': str(out), 'report_output': str(report),
                      'product_merges': [], 'details': [{'input_row': 4, 'insertable': True}]}
            for kind in ('report', 'rainbow'):
                frozen[kind+'_template'] = str(template)
                frozen[kind+'_sha256'] = sha(template)
            plan_path = out/'table-validation-plan.json'
            save(plan_path, {**frozen, 'histories': [{'existing': [{'input_rows': [4, 4]}], 'inserts': []}]})
            save(out/'workflow.json', {**inputs, 'status': 'failed', 'completed': ['报价输入', 'Excel插表']})
            report.write_bytes(b'invalid draft for audit')

            def build(*_):
                self.assertFalse(out.exists())
                updated = {**frozen, 'histories': [{'existing': [{'input_rows': [4]}], 'inserts': []}]}
                save(plan_path, updated)
                return updated

            args = ['fx', '--run', str(source), '--base-output', str(base), '--work-dir', str(out), '--no-open']
            with (patch.object(run_fx_promo,'ROOT',root), patch.object(run_fx_promo.os,'chdir'),
                  patch.object(run_fx_promo,'check_evidence'), patch.object(run_fx_promo,'offline_replay',return_value=True),
                  patch.object(run_fx_promo,'plan',side_effect=build),
                  patch.object(sys,'argv',args), patch.object(run_fx_promo,'run_step',return_value=0) as run):
                run_fx_promo.main()

            archive, = root.glob('draft-invalid-fx-plan-*')
            self.assertEqual((archive/'report.xlsx').read_bytes(), b'invalid draft for audit')
            self.assertEqual([call.kwargs['name'] for call in run.call_args_list], ['报价输入', 'Excel插表', '保存回读'])
            self.assertEqual(load(out/'workflow.json')['status'], 'complete')

    def test_resume_skips_finished_input_step_and_writes_batch_receipt(self):
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            source, base, out = (root/name for name in ('source', 'base', 'draft'))
            save(source/'run.json', {'fx_sources': []})
            save(base/'table-validation-plan.json', {'kind': 'board-wide'})
            template = root/'template.xlsx'
            template.write_bytes(b'frozen workbook')
            plan = {'base_plan': str(base/'table-validation-plan.json'), 'source_run': str(source),
                    'report_output': str(out/'report.xlsx')}
            for kind in ('report', 'rainbow'):
                plan[kind+'_template'] = str(template)
                plan[kind+'_sha256'] = sha(template)
            receipt = root/'fx-result.json'

            def create_plan(*_):
                save(out/'table-validation-plan.json', plan)
                return plan

            args = ['fx', '--run', str(source), '--base-output', str(base), '--work-dir', str(out),
                    '--receipt', str(receipt), '--no-open']
            with (patch.object(run_fx_promo,'ROOT',root), patch.object(run_fx_promo.os,'chdir'),
                  patch.object(run_fx_promo,'check_evidence'), patch.object(run_fx_promo,'offline_replay',return_value=True),
                  patch.object(run_fx_promo,'plan',side_effect=create_plan) as build_plan,
                  patch.object(sys,'argv',args),
                  patch.object(run_fx_promo,'run_step',side_effect=[0, RuntimeError('write interrupted')]) as run):
                with self.assertRaisesRegex(RuntimeError,'write interrupted'):
                    run_fx_promo.main()
                self.assertEqual(load(out/'workflow.json')['completed'], ['报价输入'])
                run.reset_mock(side_effect=True)
                run.side_effect = [0, 0]
                run_fx_promo.main()
            self.assertEqual([call.kwargs['name'] for call in run.call_args_list], ['Excel插表', '保存回读'])
            self.assertEqual(load(receipt)['output'], str(out))
            build_plan.assert_called_once()
