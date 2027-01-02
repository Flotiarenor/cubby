// media-player 前端脚本装载契约（共享检查器见 script_load_contract.mjs）。
//
// 这份清单是"拆媒体播放器 app.js（1993 行，83 个成员）"时的搬移契约：逐个搬走都必须
// 仍然存在。它是子集断言 —— 新增方法不必更新本文件，只有**丢方法或改名**才会失败。
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import vm from 'node:vm';

import { runScriptLoadContract } from './script_load_contract.mjs';

const FRONTEND = path.resolve(path.dirname(fileURLToPath(import.meta.url)),
    '../../plugins/media-player/frontend');

const REQUIRED_METHODS = [
    '_applyEQPreset', '_bindContentDelegation', '_bindFsMove', '_bindKeyboard',
    '_bindThumbPrefetch', '_bindUI', '_buildEmpty', '_buildEQBands',
    '_clearNeteaseCache', '_clearQueue', '_closePlaylistMenu', '_confirmEQName',
    '_confirmPlaylistModal', '_doScan', '_ensureIndex', '_enterFullscreen',
    '_exitFullscreen', '_findAlbumCover', '_findAlbumName', '_handleRowAction',
    '_hideControls', '_hideEQ', '_highlightRows', '_isSameDay',
    '_isVideoShowing', '_loadCurrentView', '_loadEQPresets', '_ncmCacheGet',
    '_ncmCacheSet', '_neteaseToMediaItem', '_observeThumbImgs', '_onDocumentClick',
    '_onStageClick', '_openAddToPlaylist', '_openPlaylistModal', '_openSettings',
    '_prefetchThumbs', '_prepareNeteaseItems', '_refreshRowState', '_renderAlbums',
    '_renderDetail', '_renderEmpty', '_renderList', '_renderNeteaseCliMissing',
    '_renderNeteaseLogin', '_renderNeteasePlaylists', '_renderQueue', '_resetEQ',
    '_restorePlayback', '_rowHtml', '_scheduleAutoHide', '_setLoading',
    '_showControls', '_stopAutoHide', '_toggleCurrentFavorite', '_toggleEQ',
    '_toggleLyrics', '_toggleQueue', '_toggleVideoMode', '_toggleWideMode',
    '_updateFavButton', '_updateMiniEq', '_updatePlayerCover', '_updateStageBackdrop',
    '_updateStageCover', '_updateStats',
    'init', 'onPlayStateChange', 'onTimeUpdate',
    'onTrackChange', 'openAlbum', 'openNeteasePlaylist', 'openNeteaseView',
    'openPlaylist', 'showPlaylistMenu', 'switchView', 'toggleFullscreen',
    'updatePlayModeUI', 'updateStageLyrics', 'updateVolumeUI',
];

const contractFailures = runScriptLoadContract({
    label: 'media-player',
    frontendDir: FRONTEND,
    className: 'MediaPlayerApp',
    requiredMethods: REQUIRED_METHODS,
});

// ---------------------------------------------------------------------------
// 倍速菜单定位与挂载约束（DOM 集成用例之外的纯逻辑回归）
//
// 菜单保留在舞台/歌词页原 DOM 内，播放全屏时才是全屏元素的后代；这里直接调用
// `_positionSpeedMenu` 的定位算法，锁住贴边约束、上方空间不足时翻到按钮下方，
// 以及不再把菜单挂到 document.body。
// ---------------------------------------------------------------------------
let menuFailures = 0;
function check(name, cond, extra = '') {
    if (cond) {
        console.log(`  PASS  ${name}`);
    } else {
        menuFailures++;
        console.log(`  FAIL  ${name} ${extra}`);
    }
}

const context = vm.createContext({
    MediaPlayerApp: function MediaPlayerApp() { },
    MPUtils: {},
    window: { innerWidth: 800, innerHeight: 600 },
    document: { documentElement: { clientWidth: 800, clientHeight: 600 } },
    console,
});
const uiEventsSource = fs.readFileSync(path.join(FRONTEND, 'js/app-ui-events.js'), 'utf8');
vm.runInContext(uiEventsSource, context, { filename: 'app-ui-events.js' });
const positionSpeedMenu = vm.runInContext('MediaPlayerApp.prototype._positionSpeedMenu', context);

function makeMenu() {
    return { offsetWidth: 72, offsetHeight: 168, style: {} };
}

const normalBtn = {
    getBoundingClientRect: () => ({ left: 700, right: 760, top: 560, bottom: 590 }),
};
const normalMenu = makeMenu();
positionSpeedMenu(normalBtn, normalMenu);
check('普通播放栏：菜单右对齐按钮并位于上方',
    normalMenu.style.left === '688px' && normalMenu.style.top === '384px',
    JSON.stringify(normalMenu.style));

context.window.innerWidth = 760;
const edgeMenu = makeMenu();
positionSpeedMenu(normalBtn, edgeMenu);
check('贴近视口右缘：菜单左移并保留 8px 边距', edgeMenu.style.left === '680px',
    JSON.stringify(edgeMenu.style));

context.window.innerWidth = 800;
const topBtn = {
    getBoundingClientRect: () => ({ left: 300, right: 360, top: 60, bottom: 90 }),
};
const topMenu = makeMenu();
positionSpeedMenu(topBtn, topMenu);
check('上方空间不足：菜单翻到按钮下方', topMenu.style.top === '98px',
    JSON.stringify(topMenu.style));

const bottomBtn = {
    getBoundingClientRect: () => ({ left: 300, right: 360, top: 590, bottom: 620 }),
};
const bottomMenu = makeMenu();
positionSpeedMenu(bottomBtn, bottomMenu);
check('贴近视口底缘：菜单不越出视口', bottomMenu.style.top === '414px',
    JSON.stringify(bottomMenu.style));

context.window.innerWidth = 100;
context.window.innerHeight = 100;
const tinyMenu = makeMenu();
positionSpeedMenu(bottomBtn, tinyMenu);
check('极小视口：菜单仍保持至少 8px 的内边距',
    tinyMenu.style.left === '20px' && tinyMenu.style.top === '8px',
    JSON.stringify(tinyMenu.style));

check('倍速菜单不再挂载到 document.body',
    !uiEventsSource.includes('document.body.appendChild(menu)'));

process.exit(contractFailures === 0 && menuFailures === 0 ? 0 : 1);
