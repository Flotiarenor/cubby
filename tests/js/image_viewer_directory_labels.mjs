// image-viewer 目录显示名的前端回归（无头）：
//   - 相册卡片 / 标题优先显示 display_name，缺失时回退物理目录名；
//   - 子相册瓦片的文字与 alt 用 display_name，搜索可按显示名或物理路径命中；
//   - 排序仍按物理目录名（name），显示标签不参与排序；
//   - 卡片的 data.path、封面 / 缩略图地址仍用物理相对路径。
// 装载 index.html 声明的真实脚本，只替身壳注入的全局对象与 DOM。
import assert from 'node:assert/strict';
import path from 'node:path';
import vm from 'node:vm';
import { fileURLToPath } from 'node:url';

import { createDom } from './dom_stub.mjs';
import { readDeclaredScripts } from './script_load_contract.mjs';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..', '..');
const FRONTEND = path.join(ROOT, 'plugins/image-viewer/frontend');

const check = (name, ok, detail = '') => {
    assert.ok(ok, `${name}${detail ? `：${detail}` : ''}`);
    console.log(`ok - ${name}`);
};

function load() {
    const { document, makeEl } = createDom();
    const origin = 'http://127.0.0.1:18080';
    const locationStub = {
        origin,
        href: `${origin}/plugins/image-viewer/frontend/index.html?content=1`,
    };
    document.location = locationStub;
    document.createDocumentFragment = () => makeEl('div');
    const posted = [];
    const bridge = { calls: [], next: {} };
    const lifecycle = { onShow: null, onHide: null, onDispose: null };
    const sandbox = {
        console,
        setTimeout, clearTimeout, setInterval, clearInterval,
        requestAnimationFrame: (fn) => setTimeout(fn, 0),
        cancelAnimationFrame: (id) => clearTimeout(id),
        document,
        location: locationStub,
        localStorage: { getItem: () => null, setItem() { }, removeItem() { } },
        Utils: { escapeHtml: (value) => String(value == null ? '' : value), debounce: (fn) => fn },
        Icons: { html: () => '<svg></svg>' },
        Toast: { success() { }, error() { }, warning() { }, info() { } },
        Motion: { retrigger() { }, stagger() { } },
        confirmDialog: async () => true,
        PluginLifecycle: {
            onShow(fn) { lifecycle.onShow = fn; },
            onHide(fn) { lifecycle.onHide = fn; },
            onDispose(fn) { lifecycle.onDispose = fn; },
        },
        Freshness: { sync: async () => ({}) },
        ChromeClient: { post(payload) { posted.push(payload); } },
        ContentUI: {
            card: (opts) => {
                const card = makeEl('div');
                card.className = 'cui-card';
                card.__opts = opts;
                const media = makeEl('div');
                media.className = 'cui-media';
                card.appendChild(media);
                const body = makeEl('div');
                body.className = 'cui-body';
                card.appendChild(body);
                const title = makeEl('div');
                title.className = 'cui-title';
                title.textContent = String(opts.title == null ? '' : opts.title);
                body.appendChild(title);
                const sub = makeEl('div');
                sub.className = 'cui-sub';
                sub.textContent = String(opts.sub == null ? '' : opts.sub);
                body.appendChild(sub);
                return card;
            },
            grid: (opts) => {
                const grid = makeEl('div');
                grid.className = opts.className || '';
                grid.replaceChildren = () => { grid.children = []; };
                return grid;
            },
        },
        Bridge: {
            call: (method) => {
                bridge.calls.push(method);
                return Promise.resolve(bridge.next[method] ?? {});
            },
            originalUrl: (value) => `/file?path=${encodeURIComponent(value)}`,
            thumbUrl: (value) => `/thumb?path=${encodeURIComponent(value)}`,
        },
        URL,
        URLSearchParams,
    };
    sandbox.window = sandbox;
    sandbox.parent = { location: { origin }, postMessage() { } };
    vm.createContext(sandbox);
    for (const { rel, source } of readDeclaredScripts(FRONTEND)) {
        vm.runInContext(source, sandbox, { filename: rel });
    }
    const grid = makeEl('div');
    grid.id = 'image-grid';
    grid.clientWidth = 900;
    for (const id of ['iv-albums', 'pagination', 'iv-content']) {
        const el = makeEl('div');
        el.id = id;
    }
    return {
        ImageViewer: vm.runInContext('ImageViewer', sandbox),
        makeEl, grid, posted, bridge, lifecycle, document,
    };
}

/** 把微任务队列跑空（onShow 的相册重取是 async 的）。 */
async function settle() {
    for (let i = 0; i < 12; i += 1) await Promise.resolve();
}

const { ImageViewer, makeEl, grid } = load();

// ---------- 展示标签与回退 ----------
{
    const iv = new ImageViewer();
    const album = { path: 'pixiv/トプtopu', name: 'トプtopu', display_name: 'トプ/topu' };
    check('display_name 优先于物理目录名', iv._albumLabel(album) === 'トプ/topu');
    check('没有 display_name 时回退 name',
        iv._albumLabel({ path: 'other', name: 'other' }) === 'other');
    iv.albums = [album, { path: 'pixiv/空作者', name: '空作者', display_name: '空作者展示' }];
    check('按路径取展示标题（作者目录）',
        iv._albumLabelByPath('pixiv/トプtopu') === 'トプ/topu');
    check('按路径取展示标题（空目录层）',
        iv._albumLabelByPath('pixiv/空作者') === '空作者展示');
    check('列表里没有该路径时回退路径末段',
        iv._albumLabelByPath('pixiv/未知') === '未知');
}

// ---------- 相册卡片：标题用显示名，路径 / 封面仍用物理路径 ----------
{
    const iv = new ImageViewer();
    const album = {
        path: 'pixiv/トプtopu', name: 'トプtopu', display_name: 'トプ/topu',
        cover: 'pixiv/トプtopu/1001.png', cover_mtime: 1700000000, mtime: 1700000000,
        readable: 3, direct_count: 3, image_count: 3, has_children: true, depth: 1,
        use_time_name: true,
    };
    const sets = { collapsed: new Set(), promoted: new Set(), visibleEmpty: new Set() };
    const card = iv._albumCard(album, {}, sets);
    const opts = card.__opts;
    check('相册卡片标题取显示名', opts.title === 'トプ/topu', `title=${opts.title}`);
    check('相册卡片 ariaLabel 用显示名',
        opts.ariaLabel.startsWith('トプ/topu，'), opts.ariaLabel);
    check('相册卡片 data.path 仍是物理相对路径',
        opts.data.path === 'pixiv/トプtopu', JSON.stringify(opts.data));
    check('相册卡片封面地址仍指向物理路径',
        String(opts.image.src).includes(encodeURIComponent('pixiv/トプtopu/1001.png')),
        opts.image.src);
    const title = card.querySelector('.cui-title');
    check('渲染出的标题节点是显示名',
        title && title.textContent === 'トプ/topu', title && title.textContent);

    const fallbackCard = iv._albumCard(
        { ...album, display_name: '' }, {}, sets);
    check('没有映射时卡片标题回退物理目录名',
        fallbackCard.__opts.title === 'トプtopu', fallbackCard.__opts.title);
}

// ---------- 排序仍按物理 name，不按显示名 ----------
{
    const iv = new ImageViewer();
    const albums = [
        { path: 'a', name: 'a', display_name: 'Z显示名', mtime: 1, image_count: 1 },
        { path: 'b', name: 'b', display_name: 'A显示名', mtime: 2, image_count: 1 },
    ];
    const sorted = iv._sortAlbums(albums, 'name', 'asc');
    check('按名称排序使用物理目录名',
        sorted.map(a => a.name).join(',') === 'a,b', sorted.map(a => a.name).join(','));
}

// ---------- 子相册瓦片：文字 / alt 用显示名，搜索兼容 ----------
{
    const iv = new ImageViewer();
    iv.currentRowHeight = 200;
    iv.selectedImages = new Set();
    const items = [
        {
            type: 'album', path: 'pixiv/トプtopu', name: 'トプtopu',
            display_name: 'トプ/topu', cover: 'pixiv/トプtopu/1001.png',
            mtime: 1700000000, cover_mtime: 1700000000, width: 800, height: 600,
            image_count: 2, has_children: true, pending: false, total_count: 2,
            use_time_name: true,
        },
    ];
    iv.currentItems = items;
    iv.currentAllImages = [{ url: 'pixiv/トプtopu/1001.png', width: 800, height: 600 }];
    iv.renderJustifiedLayout(items);
    const card = grid.children[0];
    const caption = card.querySelector('p');
    const img = card.querySelector('img');
    check('子相册瓦片文字用显示名',
        caption && caption.textContent === 'トプ/topu', caption && caption.textContent);
    check('子相册瓦片 alt 用显示名',
        img && img.alt === 'トプ/topu', img && img.alt);
    check('子相册瓦片 data.path 仍是物理路径',
        card.dataset.path === 'pixiv/トプtopu', card.dataset.path);

    iv.filterCurrentImages('トプ/topu');
    check('搜索按显示名命中瓦片',
        iv.filteredSeqIndexes && iv.filteredSeqIndexes.size === 1);
    iv.filterCurrentImages('pixiv/トプtopu');
    check('搜索仍可按物理路径命中瓦片',
        iv.filteredSeqIndexes && iv.filteredSeqIndexes.size === 1);
}

// ---------- 重新可见 / 导航：重取相册树，显示名变化不依赖刷新报告 ----------
const albumPayload = (label) => ({
    albums: [{ path: 'pixiv/トプtopu', name: 'トプtopu', display_name: label }],
    config: {},
});
{
    const env = load();
    const iv = new env.ImageViewer();
    iv.albums = albumPayload('旧名').albums;
    iv._bindPluginLifecycle();
    env.bridge.next.list_albums = albumPayload('新名');
    env.bridge.calls.length = 0;

    env.lifecycle.onShow();
    await settle();

    check('onShow 重取 list_albums',
        env.bridge.calls.filter((m) => m === 'list_albums').length === 1,
        JSON.stringify(env.bridge.calls));
    check('onShow 后相册显示名更新（刷新报告没有变化也要更新）',
        iv.albums[0] && iv.albums[0].display_name === '新名',
        JSON.stringify(iv.albums));
}
{
    const env = load();
    const iv = new env.ImageViewer();
    iv.albums = albumPayload('旧名').albums;
    iv._bindPluginLifecycle();
    env.lifecycle.onShow();
    await settle();
    env.bridge.next.list_albums = albumPayload('导航新名');
    env.bridge.calls.length = 0;

    iv._applyHostView('albums');
    await settle();

    check('导航（cubby:view）重取 list_albums',
        env.bridge.calls.filter((m) => m === 'list_albums').length === 1,
        JSON.stringify(env.bridge.calls));
    check('导航后相册显示名更新',
        iv.albums[0] && iv.albums[0].display_name === '导航新名',
        JSON.stringify(iv.albums));
    check('导航仍切到目标视图', iv.currentView === 'albums');
}

console.log('ok - image_viewer_directory_labels');
