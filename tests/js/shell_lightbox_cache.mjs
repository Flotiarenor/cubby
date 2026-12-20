// 灯箱「解码位图内存缓存」的无头验证脚本（由 test_shell_lightbox_cache_js.py 调用）。
//
// 背景：客户端持有文件字节 ≠ 显示时不卡。实测同一张 10 MB / 数千像素的原图，重复
// 打开有两种表现 —— 有时整张瞬出，有时**从上到下一行行刷**。后者是渲染进程把
// **解码后的位图**丢掉了，于是重新解码 + 渐进绘制；HTTP 缓存与系统页缓存都是无辜的
// （请求可能只回一个 304，位图仍要重建）。
//
// 保住位图的唯一现实做法是让持有它的 <img> 元素活着，所以灯箱多养一小池离屏
// <img>（`createLightbox().setDecodedLimit(n)`）。本脚本锁住三件事：
//   ① 上限生效：池子张数不超过设定值，超出时淘汰最久未用的；
//   ② 0 = 关闭：不再保留任何位图；
//   ③ 关灯箱即清空：不把内存留到下次打开。
// 用最小 DOM 桩（vm 沙箱）跑，不需要真浏览器。
import vm from 'node:vm';

import { loadShellRuntime } from './shell_scripts.mjs';

let failures = 0;
function check(name, cond, extra = '') {
    if (cond) {
        console.log(`  PASS  ${name}`);
    } else {
        failures++;
        console.log(`  FAIL  ${name} ${extra}`);
    }
}

// ---------- 极简 DOM ----------
// 事件记录：灯箱的拖动链路把 mousedown 挂在 img、mousemove/mouseup 挂在 document，
// 回归用例必须能派发这些事件，所以桩要记住监听器（原来直接忽略）。
function recordListeners(obj) {
    obj._h = new Map();
    obj.addEventListener = (type, fn) => {
        if (!obj._h.has(type)) obj._h.set(type, []);
        obj._h.get(type).push(fn);
    };
    obj.removeEventListener = (type, fn) => {
        const list = obj._h.get(type);
        if (!list) return;
        const i = list.indexOf(fn);
        if (i >= 0) list.splice(i, 1);
    };
    obj.fire = (type, evt = {}) => {
        const list = (obj._h.get(type) || []).slice();
        const event = { target: obj, preventDefault() { }, stopPropagation() { }, ...evt };
        list.forEach((fn) => fn(event));
    };
    return obj;
}

function makeEl(tag = 'div') {
    const el = {
        tagName: tag, className: '', style: {}, dataset: {}, innerHTML: '',
        textContent: '', src: '', currentSrc: '', children: [],
        offsetWidth: 0, offsetHeight: 0,
        classList: {
            _s: new Set(),
            add(c) { this._s.add(c); },
            remove(c) { this._s.delete(c); },
            toggle(c, on) { if (on === undefined) { this._s.has(c) ? this._s.delete(c) : this._s.add(c); } else if (on) { this._s.add(c); } else { this._s.delete(c); } },
            contains(c) { return this._s.has(c); },
        },
        querySelector() { return null },
        appendChild(c) { this.children.push(c); return c },
        cloneNode() { const copy = makeEl(tag); copy.src = this.src; copy.currentSrc = this.currentSrc; return copy },
        remove() { },
    };
    return recordListeners(el);
}

// 组件先 createElement('div') 再 el.innerHTML = 模板，然后 el.querySelector(...) 取
// 内部节点。桩必须让同一个元素对同一选择器稳定返回同一个对象：每次返回新对象时
// 事件绑定会拿到 null 而抛错。
const imgEl = makeEl('img');
const infoEl = makeEl('div');
function attachQuery(root) {
    const cache = new Map();
    root.querySelector = (sel) => {
        if (sel === '#lightbox-img') return imgEl;
        if (sel === '.lightbox-info') return infoEl;
        if (!cache.has(sel)) cache.set(sel, makeEl('div'));
        return cache.get(sel);
    };
    return root;
}

const createdElements = [];
const sandbox = {
    window: { addEventListener() { }, innerWidth: 1280, innerHeight: 800 },
    parent: null,
    document: recordListeners({
        createElement: (tag) => {
            const el = attachQuery(makeEl(tag));
            createdElements.push(el);
            return el;
        },
        querySelector: () => null,
        body: { appendChild() { } },
    }),
    console,
    encodeURIComponent, decodeURIComponent, String, Math, Date, JSON, Object, Array, Error, Set, Map,
    setTimeout, clearTimeout,
    Utils: { iconHtml: () => '', formatFileSize: (n) => `${n} B` },
};
const ctx = vm.createContext(sandbox);
loadShellRuntime(ctx);

// 页面里 `Bridge` 是全局名字（共享运行时内部直接写 `Bridge.originalUrl(...)`），
// 而它只挂在 window 上；vm 沙箱里两者是分开的：把 window 上的再挂回沙箱全局。
// `createLightbox` 是顶层函数声明，直接落在沙箱全局上。
sandbox.Bridge = sandbox.window.Bridge || sandbox.Bridge;
const Bridge = sandbox.Bridge;
const createLightbox = sandbox.createLightbox;
Bridge.setPrefix('image-viewer');

const items = [0, 1, 2, 3, 4, 5].map((i) => ({ url: `a/p${i}.jpg` }));
const lightbox = createLightbox({ getImageUrl: (item) => item.url });
const pool = () => lightbox.getDecodedCount();

console.log('场景 1：上限 = 2，超出时淘汰最久未用的');
lightbox.setDecodedLimit(2);
check('setDecodedLimit 可调用', typeof lightbox.setDecodedLimit === 'function');
lightbox.show(items, 0);
check('打开第 1 张后池内 1 张', pool() === 1, `pool=${pool()}`);
lightbox.navigate(1);
lightbox.navigate(2);
check('看过 3 张后池内不超过上限 2 张', pool() === 2, `pool=${pool()}`);
lightbox.navigate(-1);
lightbox.navigate(-1);
check('切回看过的图不新增池条目', pool() === 2, `pool=${pool()}`);

console.log('场景 2：0 = 关闭');
lightbox.setDecodedLimit(0);
check('设为 0 立即清空', pool() === 0, `pool=${pool()}`);
lightbox.navigate(4);
lightbox.navigate(5);
check('关闭后不再保留任何位图', pool() === 0, `pool=${pool()}`);

console.log('场景 3：关灯箱即清空');
lightbox.setDecodedLimit(8);
lightbox.show(items, 0);
check('打开时保留位图', pool() >= 1, `pool=${pool()}`);
lightbox.navigate(1);
lightbox.hide();
check('关灯箱后池清空', pool() === 0, `pool=${pool()}`);

console.log('场景 4：非法值归一为 0');
lightbox.setDecodedLimit(-3);
lightbox.show(items, 2);
check('负数按 0 处理', pool() === 0, `pool=${pool()}`);
lightbox.setDecodedLimit('abc');
lightbox.navigate(3);
check('非数字按 0 处理', pool() === 0, `pool=${pool()}`);

// ---------- 场景 5：信息栏只走 textContent（尺寸字段来自插件 / 后端数据） ----------
const INFO_PAYLOAD = '\'"><img src=x onerror=alert(1)>&';
console.log('场景 5：信息栏不接受 HTML（size/width/height 不是本组件的输入）');
const infoLightbox = createLightbox({ getImageUrl: (item) => item.url });
infoEl.innerHTML = '';
infoEl.textContent = '';
infoEl.children = [];
infoLightbox.show([{ url: 'a/p0.jpg', size: 1024, width: INFO_PAYLOAD, height: 1 }], 0);
check('分辨率/尺寸不拼进 innerHTML', !String(infoEl.innerHTML).includes('<img'),
    `innerHTML=${infoEl.innerHTML}`);
check('分辨率载荷作为文本原样显示',
    (infoEl.children || []).some((row) => String(row.textContent).includes(INFO_PAYLOAD)),
    `rows=${JSON.stringify((infoEl.children || []).map((row) => row.textContent))}`);

// ---------- 场景 6：isOpen() / onClose（插件在壳返回/导航时先关灯箱） ----------
console.log('场景 6：isOpen / onClose 生命周期');
let closeCalls = 0;
const lifecycle = createLightbox({
    getImageUrl: (item) => item.url,
    onClose: () => { closeCalls += 1; },
});
const isOpenOf = (box) => (typeof box.isOpen === 'function' ? box.isOpen() : false);
check('isOpen() 是公开 API', typeof lifecycle.isOpen === 'function');
check('初始未打开', isOpenOf(lifecycle) === false);
lifecycle.show(items, 0);
check('show 之后 isOpen() 为 true', isOpenOf(lifecycle) === true, `isOpen=${isOpenOf(lifecycle)}`);
lifecycle.hide();
check('hide 之后 isOpen() 为 false', isOpenOf(lifecycle) === false);
check('hide 触发一次 onClose', closeCalls === 1, `closeCalls=${closeCalls}`);
lifecycle.hide();
check('未打开时重复 hide 不再触发 onClose', closeCalls === 1, `closeCalls=${closeCalls}`);

// ---------- 场景 7：拖动期间必须去掉 transform 过渡 ----------
// 背景：base.css 给 `.lightbox img` 挂了 `transition: transform 0.1s ease-out`，
// 而拖动是每次 mousemove 直接写 `img.style.transform`。过渡挂着时每次写入都会重新
// 起一段缓动，元素只能追在指针后面 —— 表现是图像落后于鼠标且一顿一顿。
// 所以按下时置 none、松手恢复（滚轮缩放仍要那一段平滑）。
console.log('场景 7：拖动期间去掉 transform 过渡');
const dragBox = createLightbox({ getImageUrl: (item) => item.url });
dragBox.show(items, 0);
check('刚打开时过渡为空（走 base.css 默认）', imgEl.style.transition === '',
    `transition=${imgEl.style.transition}`);
// 放大态才允许拖：滚轮每次 -0.1 的 deltaY 抬 0.1 倍
for (let i = 0; i < 15; i += 1) imgEl.fire('wheel', { deltaY: -1 });
check('滚轮放大后过渡仍为空（缩放要平滑）', imgEl.style.transition === '',
    `transition=${imgEl.style.transition}`);
imgEl.fire('mousedown', { clientX: 10, clientY: 10 });
check('按下开始拖动时过渡被置为 none', imgEl.style.transition === 'none',
    `transition=${imgEl.style.transition}`);
const transformBefore = imgEl.style.transform;
sandbox.document.fire('mousemove', { clientX: 60, clientY: 40 });
check('拖动写入新的 transform', imgEl.style.transform !== transformBefore,
    `before=${transformBefore} after=${imgEl.style.transform}`);
sandbox.document.fire('mouseup', {});
check('松手后恢复过渡', imgEl.style.transition === '',
    `transition=${imgEl.style.transition}`);
dragBox.hide();

// ---------- 场景 8：触摸缩放只在灯箱内，外部点击不能穿透 ----------
console.log('场景 8：触摸缩放与遮罩关闭');
const touchBox = createLightbox({ getImageUrl: (item) => item.url });
const overlays = createdElements.filter((el) => el.className === 'lightbox');
const overlay = overlays[overlays.length - 1];
touchBox.show(items, 0);
imgEl.getBoundingClientRect = () => ({ left: 100, top: 50, width: 400, height: 300 });
const noDefault = { preventDefault() { } };
overlay.fire('touchstart', {
    target: overlay, ...noDefault,
    touches: [
        { target: imgEl, clientX: 200, clientY: 150 },
        { target: imgEl, clientX: 400, clientY: 150 },
    ],
});
overlay.fire('touchmove', {
    target: overlay, ...noDefault,
    touches: [
        { target: imgEl, clientX: 100, clientY: 150 },
        { target: imgEl, clientX: 500, clientY: 150 },
    ],
});
check('双指张开把灯箱图片放大', String(imgEl.style.transform).includes('scale(2)'),
    `transform=${imgEl.style.transform}`);
overlay.fire('touchend', { target: overlay, touches: [] });
check('双指松手恢复过渡', imgEl.style.transition === '', `transition=${imgEl.style.transition}`);
touchBox.hide();

const clickBox = createLightbox({ getImageUrl: (item) => item.url });
const clickOverlay = createdElements.filter((el) => el.className === 'lightbox').at(-1);
clickBox.show(items, 0);
clickOverlay.fire('pointerdown', { target: clickOverlay });
check('遮罩 pointerdown 不再提前关闭并穿透', clickBox.isOpen() === true);
clickOverlay.fire('click', { target: clickOverlay });
check('遮罩 click 正常关闭灯箱', clickBox.isOpen() === false);

console.log(failures === 0 ? '\nALL PASS' : `\n${failures} 项失败`);
process.exit(failures === 0 ? 0 : 1);
