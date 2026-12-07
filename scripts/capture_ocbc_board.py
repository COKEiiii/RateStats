"""OCBC live board tables, linked terms and placement minima; original pixels."""
from market_rates.runtime import bank_links
from market_rates.browser_wait import PAGE_LOAD_TIMEOUT_MS, CONTENT_TIMEOUT_MS, SCREENSHOT_TIMEOUT_MS, PAGE_SETTLE_MS, SCROLL_SETTLE_MS
import argparse, hashlib, re
from dataclasses import dataclass
from shutil import copy2
from datetime import datetime, timezone, timedelta
from pathlib import Path
from playwright.sync_api import sync_playwright, TimeoutError as PlaywrightTimeoutError
from market_rates.common import save, digest
from market_rates.link_registry import bank_link,named_url,official_url
from market_rates.pipeline import evidence_index
from scripts.capture_board_wave import PHYSICAL, shot

REQUIRED = {'SGD', 'USD', 'AUD', 'NZD', 'CAD', 'HKD', 'EUR', 'GBP'}
SGT = timezone(timedelta(hours=8))
FX_WIDGET_STATE = """() => {
    const widget = document.querySelector('#foreign-listing');
    if (!widget) return null;
    const tables = [...widget.querySelectorAll('.foreign-currency table')];
    if (tables.length >= 8 && tables.every(t => t.rows.length >= 6)) return 'ready';
    if (widget.innerText.includes("We can't seem to load the rates")) return 'unavailable';
    return null;
}"""
SGD_TABLE_READY = "()=>[...document.querySelectorAll('table')].some(t=>t.innerText.includes('S$5,000')&&t.innerText.includes('0.'))"


@dataclass(frozen=True)
class SavedPage:
    url: str
    captured_at: datetime
    html: str
    archive: tuple[Path, str] | None = None
    text: str | None = None
    image: Path | None = None
    origin: str | None = None
    observed_url: str | None = None


class OcbcWidgetUnavailable(ValueError):
    """The public FX page was loaded but has no usable rate widget."""


def chrome_page(name, url, reason):
    from scripts.ocbc_chrome import request_page

    print(f'{reason}，改用普通 Chrome 补采 OCBC。', flush=True)
    try:
        captured_at, observed_url, markup, text = request_page(name, url)
    except ValueError as exc:
        raise ValueError(f'{reason}。{exc}') from exc
    return SavedPage(url, captured_at, markup, text=text, origin='chrome_extension',
                     observed_url=observed_url)


def reveal_interest_section(page, evidence_dir):
    """Reload a transiently incomplete terms page before reading its current text."""
    title=page.locator('#interest > .accordion__item__title')
    for attempt in range(3):
        try:
            title.wait_for(state='visible',timeout=20000)
            title.click(timeout=20000)
            return
        except PlaywrightTimeoutError:
            if attempt==2:
                (evidence_dir/'ocbc-terms-failed.html').write_text(page.content(),encoding='utf8')
                raise
            response=page.reload(wait_until='domcontentloaded',timeout=PAGE_LOAD_TIMEOUT_MS)
            if not response or response.status!=200:
                raise ValueError('OCBC terms source unavailable after reload')
            page.wait_for_timeout(PAGE_SETTLE_MS)


def wait_for_fx_rates(page, evidence_dir):
    """Retry an incomplete public rate widget and retain the final page on failure."""
    for attempt in range(1, 4):
        official_url(page.url, 'OCBC')
        try:
            state = page.wait_for_function(FX_WIDGET_STATE, timeout=CONTENT_TIMEOUT_MS).json_value()
        except PlaywrightTimeoutError:
            reason = '官网未加载完整的外币利率表'
        else:
            if state == 'ready':
                return
            reason = '官网报价组件显示暂时无法加载利率'
        if attempt == 3:
            break
        print(f'OCBC 外币挂牌：{reason}，重新加载（{attempt + 1}/3）', flush=True)
        try:
            response = page.reload(wait_until='domcontentloaded', timeout=PAGE_LOAD_TIMEOUT_MS)
        except PlaywrightTimeoutError:
            reason = '官网重新加载超时'
            break
        if not response or response.status != 200:
            reason = f'官网重新加载失败（HTTP {response.status if response else "无响应"}）'
            break

    (evidence_dir / 'ocbc-fx-failed.html').write_text(page.content(), encoding='utf8')
    raise OcbcWidgetUnavailable(f'OCBC 外币挂牌：{reason}。未取得可核验的报价')


def capture(out, links, *, saved_pages=None):
    out = Path(out); ev = out/'evidence'; ev.mkdir(parents=True, exist_ok=False)
    stamp = datetime.now(timezone.utc).isoformat()
    today = datetime.now(SGT).date().isoformat()
    source_pages = dict(saved_pages or {})
    prefix = out.name+'-'; pages = []; tasks = []; sections = []; coverage = []
    sgd=bank_link(links,'OCBC','SGD','board');fx=bank_link(links,'OCBC','others','board');registered=[sgd,fx]

    def add_task(page, name, expected, images, kind='grid'):
        t = dict(id=prefix+name, bank='OCBC', kind=kind, expected=expected,
                 images=images, page_id=page['id'], image_hashes={n:hashlib.sha256((ev/n).read_bytes()).hexdigest() for n in images})
        tasks.append(t); page['images'] += images; page['image_hashes'].update(t['image_hashes'])
        return t['id']

    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True, args=['--disable-http2'])
        options = dict(viewport={'width':1800, 'height':1600}, device_scale_factor=2, locale='en-SG')
        ctx = browser.new_context(**options) if saved_pages is None else None
        replay = None

        def open_page(name, url, reason=None):
            nonlocal replay
            record = dict(id=prefix+name, bank='OCBC', currency='multi', rate_type='board',
                          url=url, captured_at=stamp, ok=True, complete=True, images=[], image_hashes={})
            if reason is None and saved_pages is None:
                p = ctx.new_page()
                response = p.goto(url, wait_until='domcontentloaded', timeout=PAGE_LOAD_TIMEOUT_MS)
                if response and response.status == 200:
                    official_url(p.url, 'OCBC')
                    p.wait_for_timeout(PAGE_SETTLE_MS)
                    record['url'] = p.url
                    return p, record
                status = response.status if response else '无响应'
                (ev / (prefix + name + '-failed.html')).write_text(p.content(), encoding='utf8')
                p.close()
                reason = f'OCBC 官方来源不可用（HTTP {status}）：{url}'
                if status != 403:
                    raise ValueError(reason)
            if reason is not None:
                source_pages[name] = chrome_page(name, url, reason)
            saved = source_pages[name]
            if replay is None:
                replay = browser.new_context(**options, java_script_enabled=False)
                replay.route('**/*', lambda route: route.abort())
            p = replay.new_page()
            if saved.url != url or saved.captured_at.astimezone(SGT).date().isoformat() != today:
                raise ValueError('补采页面的来源或保存日期不符：'+url)
            (ev/(record['id']+'.html')).write_text(saved.html, encoding='utf8')
            record.update(captured_at=saved.captured_at.isoformat(),
                          capture_origin=saved.origin or ('chrome_saved_page' if saved.archive else 'same_batch_archive'))
            if saved.observed_url:
                record['observed_url'] = saved.observed_url
            if saved.archive:
                original, expected = saved.archive
                archive = record['id']+'-chrome'+original.suffix.lower()
                copy2(original, ev/archive)
                if hashlib.sha256((ev/archive).read_bytes()).hexdigest() != expected:
                    raise ValueError('Chrome 保存的来源文件在导入期间发生变化')
                record['source_archive'] = archive
            if saved.image:
                copy2(saved.image, ev/saved.image.name)
                record['images'] = [saved.image.name]
                record['image_hashes'][saved.image.name] = hashlib.sha256((ev/saved.image.name).read_bytes()).hexdigest()
            p.set_content(saved.html, wait_until='domcontentloaded')
            return p, record

        def source_page(record):
            return source_pages.get(record['id'][len(prefix):])

        def finish(p, record, overview=None):
            saved = source_page(record)
            record['text'] = p.locator('body').inner_text() if saved is None or saved.text is None else saved.text
            record['sha256'] = hashlib.sha256(record['text'].encode()).hexdigest()
            (ev/(record['id']+'.txt')).write_text(record['text'],encoding='utf8')
            if saved is None:
                (ev/(record['id']+'.html')).write_text(p.content(),encoding='utf8')
            if saved is None and not record['images']:
                fn=record['id']+'-overview.png'
                if overview is not None:shot(p,overview,ev/fn)
                else:p.screenshot(path=str(ev/fn),full_page=True,animations='disabled',timeout=SCREENSHOT_TIMEOUT_MS)
                record['images']=[fn];record['image_hashes'][fn]=hashlib.sha256((ev/fn).read_bytes()).hexdigest()
            record['images']=list(dict.fromkeys(record['images']))
            pages.append(record); p.close()

        def require_saved_text(record, fragments):
            saved = source_page(record)
            if saved is not None and saved.text is not None:
                original = re.sub(r'\s+', '', saved.text)
                if any(re.sub(r'\s+', '', fragment) not in original for fragment in fragments):
                    raise ValueError('本批保存的 HTML 与来源文字不一致：'+record['url'])

        def metadata(record, name, locator):
            locator = locator.filter(visible=True).first
            if source_page(record) is not None and not locator.count():
                raise ValueError('保存的 OCBC 页面缺少 '+name+' 证据：'+record['url'])
            text = locator.inner_text().strip()
            require_saved_text(record, [text])
            return add_task(record,name,text,[],'text'), dict(page_id=record['id'],quote=text,locator=name)

        def table_tasks(p, record, name, table):
            table.wait_for(state='visible',timeout=CONTENT_TIMEOUT_MS)
            rows=table.evaluate(PHYSICAL);ids=[]
            require_saved_text(record, ['\t'.join(row) for row in rows])
            if source_page(record) is not None:
                images = record['images'].copy()
            else:
                fn=prefix+name+'-table.png';shot(p,table,ev/fn)
                images = [fn]
            # Keep literal chunks small, but all chunks share the table overview.
            for i in range(0,len(rows),2):
                ids.append(add_task(record,name+'-'+str(i),rows[i:i+2],images))
            if table.evaluate(PHYSICAL)!=rows:raise ValueError('OCBC table changed during capture')
            return rows,ids
        try:
            p, product = open_page('product',named_url('OCBC-product',links))
            if source_page(product) is None:
                p.locator('a[href="#document-apply-online"]').click(timeout=CONTENT_TIMEOUT_MS)
            minimum_loc=p.locator('#document-apply-online .item-list').filter(has=p.get_by_text('Minimum placement:',exact=True))
            minimum_task, minimum_evidence=metadata(product,'minimum',minimum_loc)
            if '$50,000 in HKD currency' not in minimum_evidence['quote']:raise ValueError('OCBC placement minima changed')
            finish(p,product,minimum_loc)

            p, terms = open_page('terms',named_url('OCBC-terms',links))
            if source_page(terms) is None:
                reveal_interest_section(p,ev)
            basis_task, basis_evidence=metadata(terms,'annual-day-count',p.locator('p').filter(has_text=re.compile(r'^5\.1 Where applicable')))
            if '365-day or a 360-day basis' not in basis_evidence['quote']:raise ValueError('OCBC governing interest basis changed')
            finish(p,terms,p.locator('p').filter(has_text=re.compile(r'^5\.1 Where applicable')))

            p, record=open_page('sgd',sgd['url'])
            if source_page(record) is not None:
                if not p.evaluate(SGD_TABLE_READY):
                    raise ValueError('保存的 OCBC 新元页面未包含挂牌利率表')
            else:
                p.locator('table').first.wait_for(state='visible',timeout=CONTENT_TIMEOUT_MS)
                p.wait_for_function(SGD_TABLE_READY,timeout=CONTENT_TIMEOUT_MS)
            table=p.locator('table').first; rows, ids=table_tasks(p,record,'sgd-table',table)
            foot_task, foot_evidence=metadata(record,'sgd-renewal',p.locator('p').filter(has_text=re.compile(r'^\*Please note that new placements')))
            sections.append(dict(id=prefix+'sgd',bank='OCBC',currency='SGD',product_id='ocbc-sgd-board',layout='ocbc-sgd',rows=rows,
                task_ids=ids+[basis_task,foot_task],page_id=record['id'],rate_basis='annual_nominal',basis_evidence=[basis_evidence,foot_evidence]))
            finish(p,record); print('OCBC SGD captured',flush=True)

            p, record=open_page('fx',fx['url'])
            if source_page(record) is None:
                try:
                    wait_for_fx_rates(p, ev)
                except OcbcWidgetUnavailable as exc:
                    p.close()
                    p, record = open_page('fx', fx['url'], reason=str(exc))
            from_saved_page = source_page(record) is not None
            if from_saved_page:
                if p.evaluate(FX_WIDGET_STATE) != 'ready':
                    message = '保存的 OCBC 外币页面未包含完整的报价表。'
                    if saved_pages is not None:
                        message += '请等报价显示后选择「网页，全部」重新保存。'
                    raise ValueError(message)
            date_task,date_evidence=metadata(record,'fx-as-of',p.get_by_text(re.compile(r'^Daily prices as at')).filter(visible=True))
            m=re.search(r'\d{1,2} [A-Za-z]{3} \d{4}',date_evidence['quote'])
            if not m: raise ValueError('OCBC quote date missing')
            asof=datetime.strptime(m[0],'%d %b %Y').date().isoformat()
            if from_saved_page and asof != today:
                raise ValueError(f'OCBC 报价日期为 {asof}，本批需要 {today} 的报价')
            unit_task,unit_evidence=metadata(record,'fx-annual',p.get_by_text(re.compile(r'^Rates quoted are on per annum basis')))
            channel_task,channel_evidence=metadata(record,'fx-online',p.get_by_text(re.compile(r'^Rates are only available from Mondays to Fridays',re.I)))
            if 'for online placements only' not in channel_evidence['quote']:
                raise ValueError('OCBC 外币挂牌缺少网上存入的渠道证据')
            published = set()
            for container in p.locator('#foreign-listing .foreign-currency').all():
                heading=container.locator('h5').first
                label=heading.inner_text().strip(); cur=label.split(' - ',1)[0]
                if not re.fullmatch(r'[A-Z]{3}', cur) or cur in published:
                    raise ValueError('OCBC 外币挂牌币种标题缺失或重复：'+label)
                published.add(cur)
                if cur not in REQUIRED-{'SGD'}:continue
                head_task,head_evidence=metadata(record,'fx-'+cur+'-currency',heading)
                rows,ids=table_tasks(p,record,'fx-'+cur,container.locator('table'))
                sections.append(dict(id=prefix+cur,bank='OCBC',currency=cur,product_id='ocbc-fx-online-board',layout='ocbc-fx',rows=rows,
                    task_ids=ids+[head_task,date_task,unit_task,channel_task,minimum_task],page_id=record['id'],rate_basis='annual_nominal',
                    valid_from=asof,minimum='50000' if cur=='HKD' else '5000',basis_evidence=[minimum_evidence,head_evidence,date_evidence,unit_evidence,channel_evidence]))
                print('OCBC',cur,'captured',flush=True)
            finish(p,record)
            captured = {s['currency'] for s in sections}
            expected = {'SGD'} | (published & REQUIRED)
            if captured != expected or len(sections) != len(expected):
                raise ValueError('OCBC published currencies incomplete')
            for cur in sorted(REQUIRED - captured):
                coverage.append(dict(bank='OCBC',currency=cur,product_id='ocbc-fx-online-board',
                    reason=f'官网完整页面 {asof} 未列出此币种；本轮未取得报价，未补造数值',
                    numeric_insertion=False,source=record['url'],source_date=asof,
                    published_currencies=sorted(published)))
        finally:browser.close()
    run=dict(id=out.name,as_of=today,bank_dates={'OCBC':today},pages=pages,sections=sections,tasks=tasks,
             errors=[],coverage=coverage,evidence_hash=digest(pages),task_hash=digest(tasks),demo=False,registered_links=registered)
    run['source_file_hashes']={p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in ev.iterdir()
                               if source_pages or p.suffix=='.html'}
    save(out/'run.json',run); evidence_index(pages,ev)
    print('Captured',len(sections),'sections',len(tasks),'local verification tasks',flush=True)

if __name__=='__main__':
    a=argparse.ArgumentParser(); a.add_argument('--out',required=True); a.add_argument('--links',default=str(bank_links())); x=a.parse_args();capture(x.out,x.links)
