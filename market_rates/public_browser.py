"""Browser recovery for public bank pages with observed access errors."""
from playwright.sync_api import Error as BrowserError

from .background_chromium import launch_background_chromium
from .browser_wait import PAGE_LOAD_TIMEOUT_MS
from .link_registry import official_url

ACCESS_STATUS = {'HLB': 567, 'SCB': 403, 'DBS': 403, 'POSB': 403, 'CIMB': 403}
DESKTOP_BROWSERS = (
    ('后台 Chromium', dict(headless=False, args=['--start-minimized'])),
    ('后台本机 Chrome', dict(channel='chrome', headless=False, args=['--start-minimized'])),
)


def access_restricted(bank, status):
    return bank in ACCESS_STATUS and status == ACCESS_STATUS[bank]


class PublicPageUnavailable(ValueError):
    def __init__(self, url, statuses, reasons):
        self.url = url
        self.restricted_status = statuses[0] if all(code == statuses[0] for code in statuses) else None
        super().__init__(f'Official page unavailable: {url} ({", ".join(reasons)})')


class PublicPageRecovery:
    """Keep the caller's Chromium page unless an eligible request was refused."""

    def __init__(self, playwright):
        self.playwright = playwright
        self.browsers = {}

    def __enter__(self):
        return self

    def __exit__(self, *_):
        for browser in self.browsers.values():
            browser.close()

    def browser(self, label, launch):
        if label not in self.browsers:
            self.browsers[label] = launch_background_chromium(self.playwright.chromium, launch)
        return self.browsers[label]

    def recover(self, page, response, bank, url, context_options, *, wait_until='domcontentloaded'):
        if response is None or not access_restricted(bank, response.status):
            return page, response

        official_url(url, bank)
        statuses = [response.status]
        reasons = [f'HTTP {response.status}']
        for label, launch in DESKTOP_BROWSERS:
            candidate = loaded = None
            print(f'{bank} 官方网页访问受限，尝试{label}：{url}', flush=True)
            try:
                candidate = self.browser(label, launch).new_page(**context_options)
                def guard(route):
                    if route.request.is_navigation_request():
                        try:
                            official_url(route.request.url, bank)
                        except ValueError:
                            route.abort()
                            return
                    route.continue_()
                candidate.route('**/*', guard)
                loaded = candidate.goto(url, wait_until=wait_until, timeout=PAGE_LOAD_TIMEOUT_MS)
                status = loaded.status if loaded is not None else None
                if status is not None:
                    statuses.append(status)
                if status == 200:
                    official_url(candidate.url, bank)
                    page.close()
                    return candidate, loaded
                reasons.append(f'{label} HTTP {status}')
            except (BrowserError, OSError, ValueError) as exc:
                reasons.append(f'{label} {str(exc).splitlines()[0]}')
            if candidate is not None:
                candidate.close()
            if loaded is not None and not access_restricted(bank, loaded.status):
                break
        raise PublicPageUnavailable(url, statuses, reasons)
