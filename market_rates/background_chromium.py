"""Keep temporary macOS Chromium sessions in the background."""
import asyncio
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic, sleep

from playwright.sync_api import Error as BrowserError

from .browser_wait import CONTENT_TIMEOUT_MS

STARTUP_SECONDS = 15


class MacChromiumProcess:
    def __init__(self, bundled_executable, channel):
        if channel == 'chrome':
            locations = (Path('/Applications/Google Chrome.app'), Path.home() / 'Applications/Google Chrome.app')
            app = next((path for path in locations if path.is_dir()), None)
            if app is None:
                raise ValueError('找不到本机 Google Chrome')
        else:
            app = Path(bundled_executable).parents[2]
        self.app = app
        self.profile = TemporaryDirectory(prefix='llm-rates-browser-', ignore_cleanup_errors=True)
        self.profile_arg = f'--user-data-dir={self.profile.name}'

    def start(self):
        # Hiding or minimizing the application stops the compositor from taking
        # evidence screenshots. Suppress activation and create background tabs.
        try:
            subprocess.run([
                '/usr/bin/open', '-g', '-n', '-a', str(self.app), '--args',
                self.profile_arg, '--remote-debugging-port=0', '--remote-debugging-address=127.0.0.1',
                '--no-first-run', '--no-default-browser-check', '--no-startup-window',
                '--use-mock-keychain', '--disable-search-engine-choice-screen',
                '--disable-background-timer-throttling', '--disable-backgrounding-occluded-windows',
                '--disable-renderer-backgrounding',
            ], check=True, timeout=STARTUP_SECONDS)
        except subprocess.SubprocessError as exc:
            raise ValueError('无法启动 macOS 后台浏览器') from exc
        endpoint = Path(self.profile.name) / 'DevToolsActivePort'
        deadline = monotonic() + STARTUP_SECONDS
        while monotonic() < deadline:
            try:
                port = endpoint.read_text(encoding='utf8').splitlines()[0]
                return f'http://127.0.0.1:{int(port)}'
            except (FileNotFoundError, IndexError, ValueError):
                sleep(0.1)
        raise ValueError('后台浏览器启动超时')

    def close(self):
        import psutil

        # Find only the instance launched with this private profile.
        for process in psutil.process_iter(['cmdline']):
            args = process.info['cmdline'] or []
            if self.profile_arg not in args or any(arg.startswith('--type=') for arg in args):
                continue
            try:
                process.terminate()
                process.wait(5)
            except psutil.TimeoutExpired:
                process.kill()
                process.wait(5)
            except psutil.NoSuchProcess:
                pass
        self.profile.cleanup()


class MacBackgroundBrowser:
    def __init__(self, browser, process):
        self.browser = browser
        self.process = process
        self.cdp = browser.new_browser_cdp_session()
        self.context_ids = {}

    def new_context(self, **options):
        before = set(self.cdp.send('Target.getBrowserContexts')['browserContextIds'])
        context = self.browser.new_context(**options)
        try:
            self.context_ids[context], = set(self.cdp.send('Target.getBrowserContexts')['browserContextIds']) - before
        except BaseException:
            context.close()
            raise
        return context

    def new_page_in_context(self, context):
        # Playwright's ordinary new_page activates the new tab on macOS.
        with context.expect_page(timeout=CONTENT_TIMEOUT_MS) as event:
            self.cdp.send('Target.createTarget', {
                'url': 'about:blank', 'browserContextId': self.context_ids[context], 'background': True,
            })
        return event.value

    def new_page(self, **options):
        context = self.new_context(**options)
        try:
            return self.new_page_in_context(context)
        except BaseException:
            context.close()
            raise

    def close(self):
        try:
            self.cdp.send('Browser.close')
        except BrowserError:
            pass
        finally:
            self.process.close()


class AsyncMacBackgroundBrowser:
    def __init__(self, browser, process, cdp):
        self.browser = browser
        self.process = process
        self.cdp = cdp
        self.page_lock = asyncio.Lock()

    async def new_page(self, **options):
        async with self.page_lock:
            before = set((await self.cdp.send('Target.getBrowserContexts'))['browserContextIds'])
            context = await self.browser.new_context(**options)
            try:
                context_id, = set((await self.cdp.send('Target.getBrowserContexts'))['browserContextIds']) - before
                async with context.expect_page(timeout=CONTENT_TIMEOUT_MS) as event:
                    await self.cdp.send('Target.createTarget', {
                        'url': 'about:blank', 'browserContextId': context_id, 'background': True,
                    })
                return await event.value
            except BaseException:
                await context.close()
                raise

    async def close(self):
        try:
            await self.cdp.send('Browser.close')
        except BrowserError:
            pass
        finally:
            await asyncio.to_thread(self.process.close)


def launch_background_chromium(browser_type, options):
    if sys.platform != 'darwin':
        return browser_type.launch(**options)
    process = MacChromiumProcess(browser_type.executable_path, options.get('channel'))
    try:
        browser = browser_type.connect_over_cdp(process.start(), timeout=STARTUP_SECONDS * 1000)
        return MacBackgroundBrowser(browser, process)
    except BaseException:
        process.close()
        raise


async def launch_background_chromium_async(browser_type, options):
    if sys.platform != 'darwin':
        return await browser_type.launch(**options)
    process = MacChromiumProcess(browser_type.executable_path, options.get('channel'))
    try:
        endpoint = await asyncio.to_thread(process.start)
        browser = await browser_type.connect_over_cdp(endpoint, timeout=STARTUP_SECONDS * 1000)
        return AsyncMacBackgroundBrowser(browser, process, await browser.new_browser_cdp_session())
    except BaseException:
        await asyncio.to_thread(process.close)
        raise
