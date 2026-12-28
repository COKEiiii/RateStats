"""Reuse independently verified, same-day SCB USD evidence after a source refusal."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
from shutil import copy2, copytree
from tempfile import TemporaryDirectory

from .board_wave import validate_wave
from .common import load, save
from .fx_promo import normalize_fx
from .link_registry import rate_url
from .pipeline import check_evidence
from .rules import active
from .table_validation import sha

SINGAPORE = timezone(timedelta(hours=8))


def reuse_same_day_scb(project, work, as_of):
    """Return a recovery record only for a verified wave with its original capture date."""
    project, work = Path(project).resolve(), Path(work).resolve()
    target = work/'fx-capture'/'SCB'
    if (work.parent != project/'runs' or target.resolve() != target
            or (target/'run.json').is_file() or not (target/'capture-error.json').is_file()):
        return None
    failure = load(target/'capture-error.json')
    if failure.get('bank') != 'SCB':
        return None
    url = rate_url('SCB', 'others', 'promo')
    legacy_denial = failure.get('error') == f'Source unavailable: {url} (HTTP 403)'
    confirmed_denial = failure.get('http_status') == 403 and failure.get('source_url') == url
    if not (legacy_denial or confirmed_denial):
        return None

    day = as_of.isoformat()
    for manifest in sorted((project/'runs').glob(f'all-{as_of:%Y%m%d}-*/workflow.json'), reverse=True):
        source = manifest.parent/'fx-capture'/'SCB'
        try:
            state = load(manifest)
            if (state['status'] != 'complete' or state['mode'] != 'live'
                    or state['source_dates']['fx'] != day or source.resolve() != source):
                continue
            fx_run = load(Path(state['results']['fx_source'])/'run.json')
            if str(source) not in fx_run['fx_sources']:
                continue
            fingerprint = sha(source/'run.json')
            run = validate_wave(source)
            check_evidence(run, source/'evidence')
            if run['as_of'] != day or run['bank_dates'] != {'SCB': day} or run.get('same_day_reuse'):
                continue
            pages = run['pages']
            times = [datetime.fromisoformat(page['captured_at']).astimezone(SINGAPORE) for page in pages]
            if (not all(t.date() == as_of for t in times)
                    or not any(page['url'] == url for page in pages)
                    or not all(page['bank'] == 'SCB' and page['ok'] and page['complete'] for page in pages)):
                continue
            offers = [quote for section in run['sections'] for quote in normalize_fx(section, [])]
            if not offers or not all(q['bank'] == 'SCB' and q['currency'] == 'USD' and active(q, day) for q in offers):
                continue
        except (OSError, KeyError, TypeError, ValueError):
            continue

        archive = target.with_name('SCB-failed-'+datetime.now().strftime('%Y%m%d-%H%M%S-%f'))
        record = dict(bank='SCB', reason='HTTP 403', source=str(source), source_sha256=fingerprint,
                      captured_at=[t.isoformat() for t in times], archived_error=str(archive/'capture-error.json'))
        with TemporaryDirectory(prefix='.scb-reuse-', dir=target.parent) as temporary:
            staged = Path(temporary)/'SCB'
            copytree(source/'evidence', staged/'evidence')
            copy2(source/'wave-checks.json', staged/'wave-checks.json')
            if sha(source/'run.json') != fingerprint:
                raise ValueError('复用期间渣打原采集记录发生变化')
            save(staged/'run.json', dict(run, same_day_reuse=record))
            check_evidence(validate_wave(staged), staged/'evidence')
            target.rename(archive)
            try:
                staged.rename(target)
            except OSError:
                archive.rename(target)
                raise
        return record
    return None
