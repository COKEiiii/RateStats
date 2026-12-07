"""Request a read-only OCBC page snapshot from the installed Chrome extension."""

import argparse
import base64
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import struct
import subprocess
import sys
from time import monotonic, sleep
from urllib.parse import urldefrag, urlsplit

from market_rates.common import load, save

ROOT = Path(__file__).resolve().parents[1]
EXTENSION = ROOT / 'chrome' / 'ocbc-board'
HOST_NAME = 'com.llm_auto.ocbc_board'
HOST_PATH = (Path.home() / 'Library/Application Support/Google/Chrome'
             / 'NativeMessagingHosts' / (HOST_NAME + '.json'))
SPOOL = ROOT / 'data' / 'ocbc-chrome'
MAX_MESSAGE = 12 * 1024 * 1024
PAGES = {
    'product': '/personal-banking/deposits/fixed-deposit-account',
    'terms': '/personal-banking/terms-and-conditions/terms-and-conditions-governing-deposit-accounts',
    'sgd': '/personal-banking/deposits/fixed-deposit-sgd-interest-rates',
    'fx': '/personal-banking/deposits/interest-rates',
}


def extension_origin():
    public_key = base64.b64decode(load(EXTENSION / 'manifest.json')['key'])
    alphabet = str.maketrans('0123456789abcdef', 'abcdefghijklmnop')
    return 'chrome-extension://' + hashlib.sha256(public_key).hexdigest()[:32].translate(alphabet) + '/'


def check_url(name, url):
    parsed = urlsplit(url)
    path = parsed.path.removesuffix('.page') if name == 'sgd' else parsed.path
    if name not in PAGES or (parsed.scheme, parsed.netloc, path, parsed.query) != (
        'https', 'www.ocbc.com', PAGES[name], ''
    ):
        raise ValueError('Chrome 补采页面与登记的 OCBC 官方地址不符')
    return urldefrag(url)[0]


def request_page(name, url):
    url = check_url(name, url)
    if not HOST_PATH.is_file():
        raise ValueError('未注册 OCBC Chrome 本机接口，请按一键运行说明完成首次安装')
    SPOOL.mkdir(mode=0o700, parents=True, exist_ok=True)
    job = SPOOL / secrets.token_hex(16)
    job.mkdir(mode=0o700)
    try:
        save(job / 'request.json', {'name': name, 'url': url})
        endpoint = extension_origin() + 'capture.html#' + job.name
        try:
            subprocess.run(['/usr/bin/open', '-g', '-a', 'Google Chrome', endpoint],
                           check=True, capture_output=True, timeout=10)
        except (OSError, subprocess.SubprocessError) as exc:
            raise ValueError('无法在普通 Chrome 中打开 OCBC 补采扩展') from exc
        deadline = monotonic() + 15
        while not (job / 'started').exists():
            if monotonic() >= deadline:
                raise ValueError('普通 Chrome 补采扩展未响应，请检查同一 Chrome 个人资料是否已加载并启用扩展')
            sleep(0.25)
        deadline = monotonic() + 65
        result_path = job / 'result.json'
        while not result_path.is_file():
            if monotonic() >= deadline:
                raise ValueError('普通 Chrome 等待 OCBC 页面超时')
            sleep(0.25)
        result = load(result_path)
        if 'error' in result:
            raise ValueError('普通 Chrome 补采失败：' + result['error'])
        observed_url = check_url(name, result['url'])
        stamp = datetime.fromisoformat(result['captured_at'])
        if stamp.tzinfo is None or abs((datetime.now(timezone.utc) - stamp).total_seconds()) > 120:
            raise ValueError('普通 Chrome 补采时间不符')
        return stamp, observed_url, result['html'], result['text']
    finally:
        shutil.rmtree(job)


def handle_message(message):
    token = message.get('token', '')
    if not isinstance(token, str) or not re.fullmatch(r'[a-f0-9]{32}', token):
        raise ValueError('无效的 OCBC 补采请求')
    job = SPOOL / token
    request = load(job / 'request.json')
    action = message.get('action')
    if action == 'get':
        (job / 'started').touch(exist_ok=False)
        return request
    if action != 'complete' or not (job / 'started').is_file():
        raise ValueError('无效的 OCBC 补采响应')
    if 'error' in message:
        result = {'error': str(message['error'])[:400]}
    else:
        result = {key: message[key] for key in ('url', 'captured_at', 'html', 'text')}
        if not all(isinstance(value, str) and value for value in result.values()):
            raise ValueError('Chrome 未返回完整的 OCBC 页面')
        check_url(request['name'], result['url'])
    partial = job / 'result.tmp'
    with partial.open('x', encoding='utf-8') as stream:
        json.dump(result, stream, ensure_ascii=False)
    partial.replace(job / 'result.json')
    return {'ok': True}


def native_host(origin):
    if origin != extension_origin():
        return 1
    try:
        size, = struct.unpack('=I', sys.stdin.buffer.read(4))
        if not 0 < size <= MAX_MESSAGE:
            raise ValueError('Chrome 返回的 OCBC 页面超出大小限制')
        message = json.loads(sys.stdin.buffer.read(size))
        result = handle_message(message)
    except (OSError, ValueError, TypeError, KeyError, AttributeError, struct.error) as exc:
        result = {'error': str(exc)[:400]}
    data = json.dumps(result).encode('utf-8')
    sys.stdout.buffer.write(struct.pack('=I', len(data)) + data)
    sys.stdout.buffer.flush()
    return 0


def install_host():
    wrapper = ROOT / 'scripts' / 'ocbc_chrome_host'
    if not os.access(wrapper, os.X_OK):
        raise ValueError('OCBC Chrome 本机接口启动文件不可执行')
    HOST_PATH.parent.mkdir(parents=True, exist_ok=True)
    manifest = dict(name=HOST_NAME, description='OCBC public board rate capture', path=str(wrapper),
                    type='stdio', allowed_origins=[extension_origin()])
    save(HOST_PATH, manifest)
    print(f'已注册 OCBC Chrome 本机接口。请在 chrome://extensions 中加载：{EXTENSION}')


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument('--install', action='store_true')
    group.add_argument('--native-host')
    args = parser.parse_args()
    if args.install:
        install_host()
    else:
        raise SystemExit(native_host(args.native_host))
