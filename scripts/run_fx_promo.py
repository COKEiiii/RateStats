"""Regenerate this captured FX batch locally, including persistent user corrections."""
import argparse
import os
from datetime import datetime
from pathlib import Path

from market_rates.board_wave import validate_wave
from market_rates.common import load, offline_replay, save
from market_rates.failure_summary import run_step
from market_rates.fx_promo_plan import plan, research_quote_issues
from market_rates.pipeline import check_evidence
from market_rates.table_validation import sha
from scripts.platform_runtime import available_output, excel_command, open_path, prepare_environment, retry_excel_write
from scripts.run_board_workflow import ROOT, runtimes


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--run')
    parser.add_argument('--base-output')
    parser.add_argument('--work-dir')
    parser.add_argument('--receipt')
    parser.add_argument('--no-open', action='store_true')
    args = parser.parse_args()
    os.chdir(ROOT)
    pointer = ROOT/'outputs/latest-fx-promo.json'
    latest = load(pointer) if pointer.exists() else {}
    source = Path(args.run or latest['source_run']).resolve()
    base_plan = Path(args.base_output)/'table-validation-plan.json' if args.base_output else Path(
        load(Path(latest['output'])/'table-validation-plan.json')['base_plan']
    )
    base_plan = base_plan.resolve()
    run = load(source/'run.json')
    base = load(base_plan)
    if base.get('kind') != 'board-wide':
        raise ValueError('使用包含本期挂牌和SGD促销的底稿')
    out = Path(args.work_dir).resolve() if args.work_dir else ROOT/'outputs'/('fx-promo-'+datetime.now().strftime('%Y%m%d-%H%M%S-%f'))
    state_path = out/'workflow.json'
    plan_path = out/'table-validation-plan.json'
    inputs = {'source_run': str(source), 'source_sha256': sha(source/'run.json'), 'base_plan': str(base_plan)}
    state = load(state_path) if state_path.exists() else None
    p = load(plan_path) if state is not None or plan_path.exists() else None
    if state is not None:
        if any(state.get(key) != value for key, value in inputs.items()):
            raise ValueError('外币促销续跑输入已改变，需要重新生成计划')
    if p is not None:
        if p['source_run'] != str(source) or Path(p['base_plan']).resolve() != base_plan:
            raise ValueError('现有外币促销计划与本次输入不一致')
        for kind in ('report', 'rainbow'):
            if sha(p[kind+'_template']) != p[kind+'_sha256']:
                raise ValueError('外币促销续跑底稿已改变')
    stale = p is not None and 'product_merges' in p and any(research_quote_issues(p).values())
    if state is None or stale:
        check_evidence(run, source/'evidence')
        for wave in run['fx_sources']:
            validate_wave(wave)
        predecessor = available_output(base.get('unified_predecessor') or latest.get('output'), root=ROOT)
        if predecessor:
            from market_rates.history_dates import check_dates
            previous = load(predecessor/'table-validation-plan.json')
            check_dates(previous['report_output'], base['report_output'])
        if stale:
            if (p.get('kind') != 'fx-promo' or Path(p.get('output','')).resolve() != out
                    or (state is not None and '保存回读' in state['completed'])):
                raise ValueError('外币促销计划有缺失或重复报价，无法安全归档：'+str(out))
            archive = out.with_name(out.name+'-invalid-fx-plan-'+datetime.now().strftime('%Y%m%d-%H%M%S-%f'))
            out.rename(archive)
            print('已归档有重复或缺失报价的外币插表副本，使用原采集数据重建：'+str(archive),flush=True)
            p = None
        if p is None:
            p = plan(source, out, base)
        state = {**inputs, 'output': str(out), 'completed': []}
    rt = runtimes()
    env = prepare_environment()
    state['status'] = 'running'
    state.pop('error', None)
    save(state_path, state)
    for label, command in (
        ('报价输入',[rt['validation_python'],'-X','utf8','-m','scripts.build_fx_inputs',str(out)]),
        ('Excel插表',excel_command('fx','-PlanPath',plan_path,'-Retry')),
        ('保存回读',[rt['validation_python'],'-X','utf8','-m','scripts.check_fx_promo','--out',str(out)]),
    ):
        if label in state['completed']:
            continue
        state['stage'] = label
        save(state_path, state)
        def step(allowed=(0,)):
            return run_step(command,cwd=ROOT,env=env,name=label,step=label,allowed=allowed)
        try:
            if label == 'Excel插表':
                retry_excel_write(step, retries=2, delay_seconds=15)
            else:
                step()
        except Exception as exc:
            state.update(status='failed', error=str(exc))
            save(state_path, state)
            raise
        state['completed'].append(label)
        save(state_path, state)
    state['status'] = 'complete'
    save(state_path,state)
    receipt = {'output': str(out), 'source_run': str(source), 'human_reviewed': False}
    if not offline_replay(run):
        save(pointer, receipt)
    if args.receipt:
        save(args.receipt, receipt)
    if not args.no_open:
        open_path(p['report_output'])
    print('外币促销已重新生成；使用本批保存证据，不调用模型API。'+str(out))


if __name__ == '__main__':
    main()
