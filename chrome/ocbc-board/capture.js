const host = 'com.llm_auto.ocbc_board';
const token = location.hash.slice(1);
const paths = {
    product: '/personal-banking/deposits/fixed-deposit-account',
    terms: '/personal-banking/terms-and-conditions/terms-and-conditions-governing-deposit-accounts',
    sgd: '/personal-banking/deposits/fixed-deposit-sgd-interest-rates',
    fx: '/personal-banking/deposits/interest-rates',
};

async function send(action, payload = {}) {
    const response = await chrome.runtime.sendNativeMessage(host, {action, token, ...payload});
    if (response.error) throw new Error(response.error);
    return response;
}

function readPage(name, path, reveal) {
    const url = new URL(location.href);
    const actualPath = name === 'sgd' ? url.pathname.replace(/\.page$/, '') : url.pathname;
    if (url.origin !== 'https://www.ocbc.com' || actualPath !== path || url.search) return null;
    const visible = (element) => element?.getClientRects().length > 0;
    let ready;
    if (name === 'product') {
        const panel = document.querySelector('#document-apply-online .item-list');
        ready = visible(panel) && panel.innerText.includes('Minimum placement:');
        if (!ready && reveal) document.querySelector('a[href="#document-apply-online"]')?.click();
    } else if (name === 'terms') {
        ready = [...document.querySelectorAll('#interest p')].some(
            (p) => visible(p) && p.innerText.startsWith('5.1 Where applicable')
        );
        if (!ready && reveal) document.querySelector('#interest > .accordion__item__title')?.click();
    } else if (name === 'sgd') {
        ready = [...document.querySelectorAll('table')].some(
            (t) => visible(t) && t.innerText.includes('S$5,000') && t.innerText.includes('0.')
        );
    } else {
        const widget = document.querySelector('#foreign-listing');
        const tables = [...(widget?.querySelectorAll('.foreign-currency table') ?? [])];
        ready = tables.length >= 8 && tables.every((t) => visible(t) && t.rows.length >= 6)
            && widget.innerText.includes('Daily prices as at');
        if (!ready && widget?.innerText.includes("We can't seem to load the rates")) {
            return {error: 'OCBC 官网报价组件显示暂时无法加载利率'};
        }
    }
    if (!ready) return null;
    return {
        url: location.href,
        captured_at: new Date().toISOString(),
        html: document.documentElement.outerHTML,
        text: document.body.innerText,
    };
}

async function capture() {
    if (!/^[a-f0-9]{32}$/.test(token)) return;
    const ownTab = await chrome.tabs.getCurrent();
    let source;
    let started = false;
    try {
        const {name, url} = await send('get');
        started = true;
        if (!Object.hasOwn(paths, name) || ![
            `https://www.ocbc.com${paths[name]}`,
            ...(name === 'sgd' ? [`https://www.ocbc.com${paths[name]}.page`] : []),
        ].includes(url)) throw new Error('OCBC 官网地址不符');
        source = await chrome.tabs.create({windowId: ownTab.windowId, active: false});
        await chrome.tabs.update(source.id, {url});
        const deadline = Date.now() + 45_000;
        let revealAt = 0;
        let refreshed = false;
        while (Date.now() < deadline) {
            const tab = await chrome.tabs.get(source.id);
            if (tab.status === 'complete') {
                const reveal = Date.now() >= revealAt;
                const [{result}] = await chrome.scripting.executeScript({
                    target: {tabId: source.id}, func: readPage, args: [name, paths[name], reveal],
                });
                if (result?.error) {
                    if (refreshed) throw new Error(result.error);
                    refreshed = true;
                    await chrome.tabs.reload(source.id);
                } else if (result) {
                    await send('complete', result);
                    return;
                }
                if (reveal) revealAt = Date.now() + 3000;
            }
            await new Promise((resolve) => setTimeout(resolve, 300));
        }
        throw new Error('OCBC 页面未显示完整报价或所需条款');
    } catch (error) {
        if (started) await send('complete', {error: error.message}).catch(() => {});
        console.error(error);
    } finally {
        if (source) await chrome.tabs.remove(source.id).catch(() => {});
        if (ownTab) await chrome.tabs.remove(ownTab.id).catch(() => {});
    }
}

capture();
