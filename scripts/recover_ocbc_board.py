"""Import saved Chrome pages for an interrupted, same-day OCBC board capture."""

import argparse
from datetime import datetime, timezone
from email import policy
from email.parser import BytesParser
from email.utils import parsedate_to_datetime
from hashlib import sha256
from pathlib import Path
import re
import shlex
import sys
from tempfile import mkdtemp
from urllib.parse import urldefrag

from lxml import html
from lxml.etree import ParserError

from market_rates.board_wave import normalize_section, validate_wave
from market_rates.common import load, save
from market_rates.link_registry import bank_link, named_url
from market_rates.llm_validation import require_complete_sources
from market_rates.pipeline import check_evidence
from market_rates.runtime import bank_links
from scripts.capture_ocbc_board import SGT, SavedPage, capture
from scripts.platform_runtime import start_local_model
from scripts.run_all import ROOT, project_lock, resume_strategy
from scripts.run_board_bulk import archive_interrupted_capture
from scripts.verify_with_repair import check

CAPTURE_STEP = 'OCBC全币种挂牌'
VERIFY_STEP = 'ocbc核验'
BASE_PAGES = {
    'product': ('起存金额', 'ocbc-product-overview.png'),
    'terms': ('存款条款', 'ocbc-terms-overview.png'),
    'sgd': ('新元挂牌', 'ocbc-sgd-table-table.png'),
}


def read_chrome_page(path, expected_url, today):
    """Read Chrome's serialized DOM together with its saved-from URL."""
    path = Path(path)
    data = path.read_bytes()
    extension = path.suffix.lower()
    if extension in {'.mhtml', '.mht'}:
        message = BytesParser(policy=policy.default).parsebytes(data)
        urls = message.get_all('Snapshot-Content-Location', [])
        if len(urls) != 1 or urldefrag(urls[0].strip())[0] != expected_url:
            raise ValueError(f'{path.name} 的保存来源与登记的 OCBC 页面不符')
        roots = [part for part in message.walk() if part.get_content_type() == 'text/html'
                 and urldefrag(part.get('Content-Location', '').strip())[0] == expected_url]
        if len(roots) != 1 or not message.get('Date'):
            raise ValueError(f'{path.name} 缺少唯一的官网正文或浏览器保存时间')
        stamp = parsedate_to_datetime(message['Date'])
        markup = roots[0].get_content()
    elif extension in {'.html', '.htm'}:
        # Chrome's complete-page serializer includes a saved-from marker before the root element.
        markers = re.findall(rb'<!--\s*saved from url=\((\d+)\)([^<>\r\n]+?)\s*-->', data[:8192], re.I)
        if len(markers) != 1:
            raise ValueError(f'{path.name} 缺少 Chrome 保存来源。请选择「网页，全部」重新保存。')
        length, url = markers[0]
        if len(url) != int(length) or urldefrag(url.decode('ascii'))[0] != expected_url:
            raise ValueError(f'{path.name} 的保存来源与登记的 OCBC 页面不符')
        stamp = datetime.fromtimestamp(path.stat().st_mtime, timezone.utc)
        markup = data.decode('utf-8-sig')
    else:
        raise ValueError('请选择 Chrome 保存的 .html、.htm 或 .mhtml 文件')
    if stamp.tzinfo is None or stamp.astimezone(SGT).date() != today:
        raise ValueError(f'{path.name} 不是当天保存的 OCBC 页面')
    return SavedPage(expected_url, stamp, markup, archive=(path, sha256(data).hexdigest()))


def pending_batch(path=None):
    if path is None:
        path = load(ROOT/'outputs/latest-all-run.json')['workflow']
    work = Path(path).resolve()
    if work.parent != (ROOT/'runs').resolve() or not work.name.startswith('all-'):
        raise ValueError('请选择本项目的全量任务批次')
    top = load(work/'workflow.json')
    if top.get('project') != str(ROOT) or top.get('mode') != 'live' or resume_strategy(top)[0] != 'resume':
        raise ValueError('OCBC 补采仅用于本项目当天的实时批次')
    board = work/'board'
    if board.is_symlink():
        raise ValueError('挂牌目录超出当前批次')
    state = load(board/'workflow.json')
    ocbc = board/'ocbc'
    if Path(state['paths']['ocbc']).resolve() != ocbc or ocbc.is_symlink():
        raise ValueError('OCBC 证据目录超出当前批次')
    if CAPTURE_STEP not in state['completed'] and (
        top.get('status') != 'failed' or top.get('stage') != '全部挂牌'
        or state.get('status') != 'failed' or state.get('stage') != CAPTURE_STEP
    ):
        raise ValueError('该批次当前没有停在 OCBC 挂牌采集步骤')
    today = datetime.now(SGT).date()
    if datetime.fromisoformat(top['started_at']).astimezone(SGT).date() != today:
        raise ValueError('OCBC 补采仅用于本项目当天的实时批次')
    return work, state, today


def source_urls(links):
    return dict(fx=bank_link(links, 'OCBC', 'others', 'board')['url'],
                sgd=bank_link(links, 'OCBC', 'SGD', 'board')['url'],
                product=named_url('OCBC-product', links), terms=named_url('OCBC-terms', links))


def archived_base_pages(board, urls, today):
    """Reuse matching complete source files from this batch's interrupted attempts."""
    found = {}
    attempts = [board/'ocbc', *sorted(board.glob('ocbc-failed-*'), reverse=True)]
    for attempt in attempts:
        evidence = attempt/'evidence'
        if attempt.is_symlink() or evidence.is_symlink() or not evidence.is_dir():
            continue
        for name, (_, png) in BASE_PAGES.items():
            if name in found:
                continue
            raw, text, image = (evidence/f'ocbc-{name}.html', evidence/f'ocbc-{name}.txt', evidence/png)
            files = (raw, text, image)
            if not all(file.is_file() and not file.is_symlink()
                       and datetime.fromtimestamp(file.stat().st_mtime, SGT).date() == today for file in files):
                continue
            markup = raw.read_text(encoding='utf-8')
            try:
                canonical = html.fromstring(markup).xpath('//link[@rel="canonical"]/@href')
            except ParserError:
                continue
            # The current SGD registry URL ends in .page and its canonical tag omits it.
            if len(canonical) != 1 or canonical[0].removesuffix('.page') != urls[name].removesuffix('.page'):
                continue
            found[name] = SavedPage(
                urls[name], datetime.fromtimestamp(raw.stat().st_mtime, timezone.utc),
                markup, text=text.read_text(encoding='utf-8'), image=image,
            )
    return found


def pick_saved_pages(urls, needed):
    from tkinter import filedialog, messagebox
    from scripts.email_settings import tk_root

    window = tk_root()
    try:
        selected = {}
        for name in needed:
            label = '外币挂牌报价' if name == 'fx' else BASE_PAGES[name][0]
            hints = {
                'fx': '等页面显示当天报价日期和币种表。',
                'product': '打开申请步骤中的网上存入说明，显示起存金额。',
                'terms': '展开 Interest 一节。',
                'sgd': '等新元挂牌利率表显示。',
            }
            messagebox.showinfo('OCBC 挂牌补采',
                f'在普通 Chrome 打开 OCBC {label}页面。\n{urls[name]}\n\n'
                f'{hints[name]} 按 ⌘S，格式选「网页，全部」（Webpage, Complete）。'
                '\n保存后在下一步选择 .html 文件。', parent=window)
            path = filedialog.askopenfilename(parent=window, title='选择已保存的 OCBC '+label,
                initialdir=Path.home()/'Downloads',
                filetypes=[('Chrome 保存的网页', ('*.html', '*.htm', '*.mhtml', '*.mht'))])
            if not path:
                return None
            selected[name] = Path(path)
        return selected
    finally:
        window.destroy()


def recover(path, inputs, links):
    with project_lock():
        work, state, today = pending_batch(path)
        if CAPTURE_STEP in state['completed']:
            return work
        board = work/'board'
        urls = source_urls(links)
        pages = archived_base_pages(board, urls, today)
        for name, source in inputs.items():
            pages[name] = read_chrome_page(source, urls[name], today)
        missing = urls.keys() - pages.keys()
        if missing:
            raise ValueError('缺少保存的 OCBC 页面：'+', '.join(urls[name] for name in sorted(missing)))

        staging = Path(mkdtemp(prefix='.ocbc-recovery-', dir=board))
        candidate = staging/'ocbc'
        print('正在读取并核验 OCBC 补采证据：'+str(staging), flush=True)
        capture(candidate, links, saved_pages=pages)
        run = load(candidate/'run.json')
        if any(not normalize_section(section, 'llm') for section in run['sections']):
            raise ValueError('OCBC 有来源表无法生成报价，请检查保存的网页')
        start_local_model(staging/'00模型启动.log')
        check(candidate, load(ROOT/'config/project.local.json'))
        run = validate_wave(candidate)
        check_evidence(run, candidate/'evidence')
        require_complete_sources({'wide_sources': [str(candidate)]})

        target = board/'ocbc'
        archived = archive_interrupted_capture(target, board, 'ocbc')
        try:
            candidate.rename(target)
            state['completed'].extend([CAPTURE_STEP, VERIFY_STEP])
            save(board/'workflow.json', state)
        except BaseException:
            if target.exists():
                target.rename(candidate)
            if archived:
                archived.rename(target)
            raise
        print(f'OCBC 补采通过，{len(run["sections"])} 张报价表，{len(run["tasks"])} 项来源核验。', flush=True)
        return work


def main(argv=None):
    parser = argparse.ArgumentParser(description='导入普通 Chrome 保存的当日 OCBC 挂牌页面')
    parser.add_argument('--batch', help='指定本项目当天的全量批次目录，默认用最近一次')
    for name, label in [('fx', '外币挂牌报价'), *((n, info[0]) for n, info in BASE_PAGES.items())]:
        parser.add_argument('--'+name+'-page', type=Path, help='Chrome 保存的 OCBC '+label+'页面')
    args = parser.parse_args(argv)
    try:
        work, state, today = pending_batch(args.batch)
        if CAPTURE_STEP in state['completed']:
            print('此批次的 OCBC 挂牌采集已有结果。')
        else:
            links = bank_links()
            urls = source_urls(links)
            inputs = {name: path for name in urls if (path := getattr(args, name+'_page'))}
            if not inputs:
                archived = archived_base_pages(work/'board', urls, today)
                inputs = pick_saved_pages(urls, [name for name in urls if name not in archived])
                if inputs is None:
                    return 0
            work = recover(work, inputs, links)
        print('请双击「继续上次全量任务.command」，选择原批次，或执行：')
        print(shlex.join(['.venv/bin/python', '-m', 'scripts.run_all', '--resume', str(work), '--resume-only']))
        return 0
    except (OSError, ValueError, RuntimeError, KeyError) as exc:
        print('OCBC 补采未完成：'+str(exc), file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
