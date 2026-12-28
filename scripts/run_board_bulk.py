"""Collect all implemented board adapters locally, then publish only after QA."""
import argparse,sys,os
from scripts.platform_runtime import prepare_environment,start_local_model,available_output
from pathlib import Path
from datetime import datetime
from market_rates.common import load,save
from market_rates.failure_summary import StepFailure, record_failure, run_step
from market_rates.board_batch import merge
from market_rates.board_wave import combine,replace_verified_sections
from scripts.merge_board_waves import ensure_merged
from market_rates.board_freshness import reconcile_run_dates
from scripts.qualify_board_wave import qualify
ROOT=Path(__file__).resolve().parents[1]

def archive_interrupted_capture(path, workflow, stage):
    """Preserve the failed attempt; the capture writer requires a fresh directory."""
    folder=Path(path)
    expected=Path(workflow).resolve()/stage
    if folder.absolute()!=expected or folder.is_symlink():
        raise ValueError('Capture evidence path is outside the expected workflow location')
    if not folder.exists():
        return
    if not folder.is_dir():
        raise ValueError('Capture evidence path is not a directory: '+str(folder))
    archive=folder.with_name(folder.name+'-failed-'+datetime.now().strftime('%Y%m%d-%H%M%S-%f'))
    folder.rename(archive)
    print('已保留上一轮挂牌采集证据：'+str(archive),flush=True)
    return archive

def archive_interrupted_icbc_hlf(path, workflow):
    return archive_interrupted_capture(path,workflow,'icbc-hlf')


def main():
    a=argparse.ArgumentParser();a.add_argument('--resume');a.add_argument('--no-open',action='store_true');a.add_argument('--base-output');a.add_argument('--work-dir');args=a.parse_args();os.chdir(ROOT)
    folder=Path(args.resume).resolve() if args.resume else Path(args.work_dir).resolve() if args.work_dir else ROOT/'runs'/('board-bulk-'+datetime.now().strftime('%Y%m%d-%H%M%S'))
    manifest=folder/'workflow.json'
    if args.resume:state=load(manifest)
    else:
        folder.mkdir(parents=True)
        pointer=ROOT/'outputs/latest-board-pilot.json'
        previous=available_output(load(pointer).get('output'),root=ROOT) if pointer.exists() else None
        previous=str(previous) if previous else args.base_output
        if not previous:raise ValueError('请先生成SGD输出，或通过--base-output指定两份完整底稿计划')
        state=dict(status='running',completed=[],base_output=previous,paths={k:str(folder/k) for k in ['discovery','pilot','expansion','legacy','wave','extra','wave-qualified','extra-qualified','repairs','repairs-qualified','ocbc','ocbc-qualified','icbc-hlf','icbc-hlf-qualified','remaining','remaining-verified','combined-initial','combined']});save(manifest,state)
    paths=state['paths']
    state['status']='running';state.pop('error',None);save(manifest,state)
    if args.base_output and not args.resume:
        state['previous_board_output']=state['base_output'];state['base_output']=str(Path(args.base_output).resolve());save(manifest,state)
    def step(name,module,*argv,allow_failure=False):
        if name in state['completed']:return
        state['stage']=name;save(manifest,state)
        command=[sys.executable,'-X','utf8','-m',module,*argv]
        bank='OCBC' if module=='scripts.capture_ocbc_board' or name=='ocbc核验' else None
        operation='采集' if module.startswith('scripts.capture_') else '核验' if '核验' in name else None
        run_step(command,cwd=ROOT,env=os.environ,name=name,bank=bank,step=operation,
                 allowed=None if allow_failure else (0,))
        state['completed'].append(name);save(manifest,state)
    try:
        step('来源清单','scripts.probe_board_all','--out',paths['discovery'])
        if 'HLB/SBI采集' not in state['completed']:
            archive_interrupted_capture(paths['pilot'],folder,'pilot')
        step('HLB/SBI采集','scripts.capture_board_pilot','--out',paths['pilot'])
        step('HLB/SBI核验','scripts.extract_board_pilot','--run',paths['pilot'])
        if 'BOC/HLB采集' not in state['completed']:
            archive_interrupted_capture(paths['expansion'],folder,'expansion')
        step('BOC/HLB采集','scripts.capture_board_batch','--out',paths['expansion'])
        step('BOC/HLB核验','scripts.extract_board_batch','--run',paths['expansion'])
        if '基础合并' not in state['completed']:merge(paths['pilot'],paths['expansion'],paths['legacy']);state['completed'].append('基础合并');save(manifest,state)
        modern='repairs' in paths # Resuming an older manifest keeps its original stages.
        flags=['--modern-sources'] if modern else []
        if args.resume and '新增银行采集' not in state['completed']:
            step('恢复受限来源清单','scripts.probe_board_all','--out',paths['discovery'],'--retry-restricted')
        step('新增银行采集','scripts.capture_board_wave','--discovery',paths['discovery'],'--out',paths['wave'],*flags,*(['--ocbc-modern'] if 'ocbc' in paths else []),*(['--icbc-hlf-modern'] if 'icbc-hlf' in paths else []))
        step('附件弹窗采集','scripts.capture_board_additions','--discovery',paths['discovery'],'--out',paths['extra'],*flags,*(['--icbc-hlf-modern'] if 'icbc-hlf' in paths else []))
        if modern:
            name='动态页面和定存附件'
            if name not in state['completed']:
                archive_interrupted_capture(paths['repairs'],folder,'repairs')
            step(name,'scripts.capture_board_repairs','--discovery',paths['discovery'],'--out',paths['repairs'])
        if 'ocbc' in paths:
            name='OCBC全币种挂牌'
            if name not in state['completed']:
                archive_interrupted_capture(paths['ocbc'],folder,'ocbc')
            step(name,'scripts.capture_ocbc_board','--out',paths['ocbc'])
        if 'icbc-hlf' in paths:
            name='工行三币种及HLF挂牌'
            if name not in state['completed']:
                archive_interrupted_icbc_hlf(paths['icbc-hlf'],folder)
            step(name,'scripts.capture_icbc_hlf_board','--out',paths['icbc-hlf'])
        keys=['wave','extra']+(['repairs'] if modern else [])+(['ocbc'] if 'ocbc' in paths else [])+(['icbc-hlf'] if 'icbc-hlf' in paths else [])
        start_local_model(ROOT/'data/local-model/bulk-start.log')
        for key in keys:
            name=key+'核验'
            if name not in state['completed']:
                chrome_recovery = key == 'ocbc' and any(
                    page.get('capture_origin') == 'chrome_extension'
                    for page in load(Path(paths[key])/'run.json')['pages']
                )
                step(name,'scripts.verify_with_repair','--run',paths[key],allow_failure=not chrome_recovery)
            # Partial output was explicitly approved by the user. Every enrolled
            # section still requires complete text-to-source checks.
            if key+'已核实范围' not in state['completed']:
                state['stage']=key+'已核实范围';save(manifest,state)
                qualify(paths[key],paths[key+'-qualified']);state['completed'].append(key+'已核实范围');save(manifest,state)
        if 'remaining' in paths:
            step('剩余六家挂牌采集','scripts.capture_remaining_board','--out',paths['remaining'])
            step('剩余六家本地核验','scripts.verify_remaining_board','--run',paths['remaining'])
        if '全批合并' not in state['completed']:
            state['stage']='全批合并';save(manifest,state)
            initial=paths.get('combined-initial',paths['combined'])
            if not (Path(initial)/'run.json').exists():combine(paths['legacy'],[paths[k+'-qualified'] for k in keys],initial)
            if 'remaining' in paths:
                results=load(Path(paths['remaining'])/'verification-summary.json')
                if len(results)!=6 or not all(r['passed'] for r in results):raise ValueError('六家本地核验未全部完成')
                ensure_merged([r['path'] for r in results],paths['remaining-verified'],folder)
                if not (Path(paths['combined'])/'run.json').exists():replace_verified_sections(initial,paths['remaining-verified'],paths['combined'])
            state['completed'].append('全批合并');save(manifest,state)
        if 'remaining' in paths and '与上次银行日期比较' not in state['completed']:
            state['stage']='与上次银行日期比较';save(manifest,state)
            previous=load(Path(state.get('previous_board_output',state['base_output']))/'table-validation-plan.json')
            prior=previous.get('source_run') if previous.get('kind') in ('board-wide','board-batch','board-pilot') else None
            if prior:reconcile_run_dates(prior,paths['combined'])
            state['completed'].append('与上次银行日期比较');save(manifest,state)
        build_args=['--run',paths['combined'],'--base-output',state['base_output']]
        error=ROOT/'data/board-wide-last-error.json'
        if error.exists():
            failed=load(error);attempt=Path(failed['output'])/'table-validation-plan.json'
            if attempt.exists():
                previous=load(attempt)
                if Path(failed['source_run']).resolve()==Path(paths['combined']).resolve() and Path(previous.get('base_output','')).resolve()==Path(state['base_output']).resolve():
                    build_args=['--resume',failed['output']]
        step('生成并验证','scripts.run_board_wide',*build_args,*(['--no-open'] if args.no_open else []))
        state.update(status='complete',output=load(ROOT/'outputs/latest-board-pilot.json')['output'],source_run=paths['combined']);save(manifest,state);print('批处理完成：'+str(manifest))
    except Exception as exc:
        if not isinstance(exc,StepFailure):
            record_failure(str(exc) or type(exc).__name__,substep=state.get('stage'))
        state.update(status='failed',error=str(exc));save(manifest,state);raise

if __name__=='__main__':main()
