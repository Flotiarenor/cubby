// image-viewer「目录索引尚未建立」的界面契约用例。
//
// 背景：目录集合收进壳的 `DirIndex` 之后，真·首次安装的第一次 `list_albums` 返回空集合
// + `warming: true`。前端不能把它渲染成"暂无相册"（会被读成数据丢了），也不能无限停在
// 加载态（没有出口）。这个用例钉住四条：
//
//   1. warming 时渲染 `.loading`（"正在建立相册索引…"），不是 `.empty-state`；
//   2. 非 warming 时 `albumsWarming` 被清掉、重试计数归零、不再有定时器；
//   3. 重试次数用尽后不再显示加载态，落一条可行动文案（点顶栏「刷新」重试）并清掉
//      `albumsWarming`；
//   4. 插件隐藏（`onHide`）与销毁（`onDispose`）时清掉等待索引的定时器 —— 本文件既有
//      原则是"隐藏期间停视觉与轮询类工作"。
//
// 运行：
//     node tests/js/image_viewer_warming.mjs
import path from 'node:path';
import vm from 'node:vm';
import { fileURLToPath } from 'node:url';

import { readDeclaredScripts } from './script_load_contract.mjs';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../..');
const FRONTEND = path.join(ROOT, 'plugins/image-viewer/frontend');

let failures = 0;
function check(name, cond, extra = '') {
    if (cond) {
        console.log(`  PASS  ${name}`);
    } else {
        failures++;
        console.log(`  FAIL  ${name} ${extra}`);
    }
}

function makeElement(tag = '') {
    return {
        tagName: String(tag).toLowerCase(),
        id: '', className: '', textContent: '', innerHTML: '', value: '', checked: false,
        style: { setProperty() { }, removeProperty() { } },
        dataset: {}, children: [], classList: { add() { }, remove() { }, toggle() { } },
        appendChild(child) { this.children.push(child); return child; },
        append(...children) { this.children.push(...children); },
        removeChild() { }, remove() { },
        setAttribute() { }, getAttribute: () => null, removeAttribute() { },
        querySelector: () => null, querySelectorAll: () => [],
        addEventListener() { }, removeEventListener() { },
        getBoundingClientRect: () => ({ top: 0, left: 0, width: 0, height: 0 }),
    };
}

/** 把微任务队列跑空（等待索引的重试是 async 的，定时器回调不能被同步 await 到）。 */
async function settle() {
    for (let i = 0; i < 12; i += 1) await Promise.resolve();
}

/**
 * 装一个可驱动的前端环境。
 *
 * - `bridge.next`：下一次 `list_albums` 的返回值（用例逐场景改它）；
 * - 定时器**可控**：`setTimeout` 只登记，由用例 `flushTimers()` 显式触发 —— 等待索引的
 *   重试是 3 秒一次，用真实时钟会让用例跑上一分钟；
 * - 元素按 id 持久化：`getElementById('iv-albums')` 每次都拿到同一个替身，渲染结果
 *   （innerHTML）在调用返回之后仍然读得到。
 */
function loadImageViewer() {
    const els = new Map();
    const doc = {
        location: {
            href: 'http://127.0.0.1:18080/plugins/image-viewer/frontend/index.html',
            origin: 'http://127.0.0.1:18080',
        },
        body: makeElement('body'),
        documentElement: {
            getAttribute: () => null, setAttribute() { }, style: { setProperty() { } },
        },
        getElementById(id) {
            if (!els.has(id)) els.set(id, makeElement('div'));
            return els.get(id);
        },
        createElement: (tag) => makeElement(tag),
        querySelector: () => null,
        querySelectorAll: () => [],
        addEventListener() { }, removeEventListener() { },
    };

    const timers = [];
    const setTimeoutStub = (fn) => {
        const id = timers.length + 1;
        timers.push({ id, fn, cancelled: false, fired: false });
        return id;
    };
    const clearTimeoutStub = (id) => {
        const timer = timers.find((item) => item.id === id);
        if (timer) timer.cancelled = true;
    };
    const pendingTimers = () => timers.filter((item) => !item.cancelled && !item.fired);
    async function flushTimers() {
        for (const timer of pendingTimers()) {
            timer.fired = true;
            timer.fn();
        }
        await settle();
    }

    const lifecycleHandlers = {};
    const win = {
        location: doc.location,
        addEventListener() { }, removeEventListener() { },
        innerWidth: 1200, innerHeight: 800,
        PluginLifecycle: {
            onShow(fn) { lifecycleHandlers.onShow = fn; },
            onHide(fn) { lifecycleHandlers.onHide = fn; },
            onDispose(fn) { lifecycleHandlers.onDispose = fn; },
        },
    };
    const parent = { location: { origin: 'http://127.0.0.1:18080' }, postMessage() { } };
    win.parent = parent;

    const bridge = { next: {}, calls: [] };
    const sandbox = {
        window: win,
        parent,
        document: doc,
        console,
        Bridge: {
            next: bridge,
            call(method) {
                bridge.calls.push(method);
                if (method === 'list_albums') return Promise.resolve(bridge.next);
                return Promise.resolve({});
            },
            callSystem: () => Promise.resolve([]),
            thumbUrl: (target) => '/thumbs/' + target,
        },
        Toast: { info() { }, error() { }, success() { }, warning() { } },
        confirmDialog: async () => true,
        Utils: { escapeHtml: (s) => String(s == null ? '' : s), debounce: (fn) => fn },
        Icons: { html: () => '' },
        ContentUI: { card: () => makeElement('div') },
        Freshness: { sync: async () => ({}), assetUrl: (p) => p },
        ChromeClient: {
            post() { },
            create() { return { bind() { }, push() { }, close() { } }; },
        },
        setTimeout: setTimeoutStub,
        clearTimeout: clearTimeoutStub,
        setInterval: () => 0,
        clearInterval() { },
        requestAnimationFrame: (fn) => setTimeoutStub(fn),
        encodeURIComponent, decodeURIComponent, String, Number, Math, JSON, Object, Array,
        Error, Promise, Map, Set, Date, RegExp, parseInt, parseFloat, isNaN, Infinity,
    };
    win.Icons = sandbox.Icons;
    win.ContentUI = sandbox.ContentUI;
    win.Utils = sandbox.Utils;
    win.Freshness = sandbox.Freshness;
    win.ChromeClient = sandbox.ChromeClient;
    vm.createContext(sandbox);
    for (const { rel, source } of readDeclaredScripts(FRONTEND)) {
        vm.runInContext(source, sandbox, { filename: `plugins/image-viewer/frontend/${rel}` });
    }
    vm.runInContext('globalThis.__IV = ImageViewer;', sandbox);
    return {
        ImageViewer: sandbox.__IV, doc, els, bridge, lifecycleHandlers,
        pendingTimers, flushTimers,
    };
}

const albumsHtml = (env) => env.doc.getElementById('iv-albums').innerHTML;

console.log('场景 1：warming 时渲染加载态而不是空态');
{
    const env = loadImageViewer();
    const iv = new env.ImageViewer();
    env.bridge.next = { albums: [], config: {}, warming: true, stale: true };

    await iv.loadAlbums();

    check('warming 标记被记下', iv.albumsWarming === true);
    check('渲染 .loading', albumsHtml(env).includes('class="loading"'), albumsHtml(env));
    check('不渲染空态', !albumsHtml(env).includes('empty-state'), albumsHtml(env));
    check('文案是"正在建立相册索引"', albumsHtml(env).includes('正在建立相册索引'),
        albumsHtml(env));
    check('排了一次重试', env.pendingTimers().length === 1,
        String(env.pendingTimers().length));
}

console.log('场景 2：非 warming 时清标记、清定时器');
{
    const env = loadImageViewer();
    const iv = new env.ImageViewer();
    env.bridge.next = { albums: [], config: {}, warming: true };
    await iv.loadAlbums();
    check('先进入 warming', iv.albumsWarming === true && env.pendingTimers().length === 1);

    env.bridge.next = { albums: [], config: {}, warming: false };
    await iv.loadAlbums();

    check('warming 标记被清', iv.albumsWarming === false);
    check('重试计数归零', iv._warmingTries === 0, String(iv._warmingTries));
    check('定时器被清掉', env.pendingTimers().length === 0);
    check('渲染普通空态', albumsHtml(env).includes('empty-state'), albumsHtml(env));
}

console.log('场景 3：重试用尽后落到可行动文案');
{
    const env = loadImageViewer();
    const iv = new env.ImageViewer();
    env.bridge.next = { albums: [], config: {}, warming: true };
    iv._warmingTries = 19;            // 只剩最后一次
    await iv.loadAlbums();            // 排第 20 次
    check('排到最后一次', env.pendingTimers().length === 1,
        String(env.pendingTimers().length));
    await env.flushTimers();          // 第 20 次仍然 warming → 用尽

    check('用尽后清掉 warming', iv.albumsWarming === false);
    check('置 indexMissing', iv._indexMissing === true);
    check('不再排重试', env.pendingTimers().length === 0,
        String(env.pendingTimers().length));
    check('文案可行动', albumsHtml(env).includes('索引尚未建立'), albumsHtml(env));
    check('提示点刷新', albumsHtml(env).includes('刷新'), albumsHtml(env));
    check('不再是加载态', !albumsHtml(env).includes('class="loading"'), albumsHtml(env));
}

console.log('场景 4：隐藏与销毁都停掉等待索引的定时器');
{
    const env = loadImageViewer();
    const iv = new env.ImageViewer();
    iv._bindPluginLifecycle();
    check('注册了生命周期钩子',
        typeof env.lifecycleHandlers.onHide === 'function'
        && typeof env.lifecycleHandlers.onDispose === 'function');

    env.bridge.next = { albums: [], config: {}, warming: true };
    await iv.loadAlbums();
    check('先有一次重试', env.pendingTimers().length === 1);

    env.lifecycleHandlers.onHide();
    check('onHide 清掉定时器', env.pendingTimers().length === 0,
        String(env.pendingTimers().length));

    // 走真实路径：onShow → 若仍 warming 就重新排上重试（`_syncFreshness` 在去抖/无变化
    // 时不会重载，只靠它页面会停在加载态）
    env.lifecycleHandlers.onShow();
    await settle();
    check('onShow 恢复重试（不依赖同步重载）', env.pendingTimers().length === 1,
        String(env.pendingTimers().length));

    env.lifecycleHandlers.onDispose();
    check('onDispose 清掉定时器', env.pendingTimers().length === 0,
        String(env.pendingTimers().length));
}

console.log(failures === 0 ? 'OK' : `FAILED (${failures})`);
process.exit(failures === 0 ? 0 : 1);
