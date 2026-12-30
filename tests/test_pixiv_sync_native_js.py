"""pixiv-sync 原生逻辑页（`frontend/js/native.js`）与 `/shell/native-client.js` 的契约用例。

背景：pixiv-sync 是「逻辑页只提交 schema blocks」的形态，native.js 是它的全部前端逻辑
（`frontend/native.html` 只装载统一客户端）。它自己实现 OAuth 两步流、任务进度、
两步确认、secret 清除与轮询；这些行为没有 Python 侧可测的钩子，只能把真实脚本装进 node。

本用例通过临时 harness（Python 写出、node 执行）装载**真实的** native-client.js 与
native.js，锁住：
  1. `NativeExtension.create` 的 ready/init/action/schema 通道与 pagehide 清理；
  2. 未配置 Token 的空态与禁用按钮；任务运行时 progress 块的字段名；
  3. OAuth：start_oauth → form(code) → finish_oauth 参数与回到主视图；
  4. 「清除 Token」两步确认后真的只提交 `{refresh_token: ''}`（清空=清除的契约）；
  5. `settings-saved` 会重读状态；
  6. 缺 `/shell/native-client.js` 时向壳报 `cubby:native-error`，而不是静默空白；
  7. 本地内容的空闲概要（上次校验 / 索引待更新 / 上次变更计数）与校验进度块；
  8. 统一刷新控件：打开面板时挂到隐藏节点并发起一次被动同步，报告有变化时重读
     `get_status`，pagehide 时销毁控件（被动同步不依赖旧回落页）；
  9. 单张行草稿：`manual-draft` 只更新本地状态、不重发 blocks，成功清空、失败保留；
  10. 禁用态统一：本地校验期间单张行、信息待补、GIF/补齐失败重试都禁用；
  11. GIF/补齐/信息补齐任务终态：失败横幅、错误与取消可见；单条 GIF 重试按
      `task.extra.mode` 显示重试文案；
  12. 信息待补与 unknown 列表截断时提示只显示前 100 条；
  13. 取消动作、GIF 默认开关即时保存、就地确认的取消/确认、重复 native-init 幂等；
  14. 被动同步收尾不误报校验完成、校验提示用索引条目数（文件数）、并发动作不提前放行新动作。

harness 写成字符串而不是 tests/js/*.mjs：pixiv-sync 的 node 用例统一放在
`tests/test_pixiv_sync*.py` 里，临时脚本随用例一起生成、用完即删。

无 node 时跳过。

运行：
    python -m unittest tests.test_pixiv_sync_native_js -v
"""

import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent

HARNESS = r"""
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const ROOT = process.argv[2];
const CLIENT = path.join(ROOT, 'shell', 'frontend', 'public', 'shell', 'native-client.js');
const NATIVE = path.join(ROOT, 'plugins', 'pixiv-sync', 'frontend', 'js', 'native.js');

let failed = 0;
let total = 0;
async function check(name, fn) {
  total++;
  try {
    await fn();
    console.log('  PASS  ' + name);
  } catch (e) {
    failed++;
    console.log('  FAIL  ' + name + ' — ' + (e && e.message ? e.message : e));
  }
}
function assert(cond, message) {
  if (!cond) throw new Error(message || 'assertion failed');
}
function sameJson(actual, expected) {
  const a = JSON.stringify(actual);
  const b = JSON.stringify(expected);
  if (a !== b) throw new Error(a + ' !== ' + b);
}

function setup(initialStatus) {
  const messages = [];
  const listeners = {};
  const calls = [];
  const timers = new Map();
  const overrides = {};
  const freshnessLog = { mounts: [], syncs: [], destroyed: 0 };
  let timerSeq = 0;
  let status = initialStatus;
  const parent = { postMessage: (payload) => messages.push(payload) };
  const fakeWindow = {
    parent,
    location: { origin: 'http://127.0.0.1:18080' },
    addEventListener(type, fn) { (listeners[type] = listeners[type] || []).push(fn); },
    // 原生页经 window.Freshness 挂刷新控件（真实页面由 /shell/freshness.js 定义）。
    Freshness: {
      mount(opts) {
        freshnessLog.mounts.push(opts);
        return {
          state: () => ({ busy: false, task: null }),
          verify: async () => { },
          cancel: async () => { },
          autoSync: (scope) => { freshnessLog.syncs.push(scope); },
          destroy: () => { freshnessLog.destroyed += 1; },
        };
      },
    },
  };
  const sandbox = {
    window: fakeWindow,
    // 隐藏挂载点：真实页面自带 #pixiv-freshness；这里按"节点不存在"走创建分支。
    document: {
      getElementById: () => null,
      createElement: (tag) => ({ tagName: tag, hidden: false }),
      body: { appendChild: () => { } },
    },
    console,
    Bridge: {
      async call(method, ...args) {
        calls.push({ method, args });
        // 按方法覆盖返回：维护类接口的返回形状由用例决定。
        if (Object.prototype.hasOwnProperty.call(overrides, method)) {
          const value = overrides[method];
          return typeof value === 'function' ? value(...args) : value;
        }
        if (method === 'get_status') return status;
        if (method === 'start_oauth') return { ok: true, url: 'https://app-api.pixiv.net/web/v1/login?code_challenge=x' };
        if (method === 'finish_oauth') return { ok: true, user_id: 'u1' };
        return { ok: true };
      },
    },
    setTimeout(fn, ms) { const id = ++timerSeq; timers.set(id, { fn, ms }); return id; },
    clearTimeout(id) { timers.delete(id); },
    setInterval() { return 0; },
    clearInterval() { },
  };
  const ctx = vm.createContext(sandbox);
  vm.runInContext(fs.readFileSync(CLIENT, 'utf8'), ctx);
  vm.runInContext(fs.readFileSync(NATIVE, 'utf8'), ctx);
  const flush = () => new Promise((resolve) => setImmediate(resolve));
  const send = async (data) => {
    for (const fn of listeners.message || []) {
      await fn({ source: parent, origin: fakeWindow.location.origin, data });
    }
    await flush();
  };
  const schema = () => messages.filter(m => m.type === 'cubby:schema').at(-1);
  const schemaCount = () => messages.filter(m => m.type === 'cubby:schema').length;
  const blocks = () => (schema() && schema().blocks) || [];
  const toolbar = () => (schema() && schema().toolbar) || [];
  // blocks 可被 section 嵌套（文档式版把指标/任务/操作分区），查找必须递归。
  const flatten = (list) => (list || []).reduce(
    (acc, item) => acc.concat(item, item.blocks ? flatten(item.blocks) : []), []);
  const block = (id) => flatten(blocks()).find(b => b.id === id) || null;
  return {
    messages, listeners, calls, timers, freshnessLog,
    status: (next) => { status = next; },
    /** 指定某个 Bridge 方法的返回值（用于维护类接口）。 */
    bridgeResult: (method, value) => { overrides[method] = value; },
    send, schema, schemaCount, blocks, toolbar, block,
    init: () => send({ type: 'cubby:native-init' }),
    action: (name, payload) => send({ type: 'cubby:native-action', action: name, payload }),
    lastCall: (method) => calls.filter(c => c.method === method).at(-1),
    callCount: (method) => calls.filter(c => c.method === method).length,
  };
}

const IDLE_STATUS = {
  token_configured: false,
  downloaded_total: 12,
  following_total: 3,
  pending_following: 2,
  bookmarks_total: 5,
  pending_bookmarks: 1,
  manual_total: 14,
  manual_done: 11,
  manual_incomplete: 3,
  manual_available_total: 9,
  manual_available_done: 7,
  manual_available_incomplete: 2,
  manual_lost_total: 5,
  manual_fill: { available: true, busy: false, task: null, last_report: null, failures: [] },
  gif_to_webp: true,
  gif_batch: { available: true, busy: false, task: null, last_report: null, failures: [] },
  recheck: { available: true, busy: false, task: null, last_report: null },
  info_fill: { available: true, busy: false, task: null, last_report: null },
  metadata_pending: { count: 0, items: [], truncated: false },
  unknown_works: { count: 0, items: [], truncated: false },
  selected_artists: 0,
  root_dir: 'D:\\pixiv',
  rate_limit_cooldown: 0,
  task: null,
};

// 每个 check 都必须 await：早先版本直接串行调用、随后立即 process.exit，
// 于是所有 async 断言都在退出前没跑完，用例永远"通过"。现在由 run() 顺序 await。
async function run() {
  await check('装载即发 cubby:native-ready；native-init 后提交 schema 与 toolbar', async () => {
    const env = setup(IDLE_STATUS);
    assert(env.messages.some(m => m.type === 'cubby:native-ready'), '装载期要发 native-ready');
    await env.init();
    const schema = env.schema();
    assert(schema, 'native-init 后要提交 schema');
    assert(Array.isArray(schema.blocks) && schema.blocks.length > 0, 'blocks 不能为空');
    assert(Array.isArray(schema.toolbar), 'toolbar 必须是数组');
    assert(schema.layout === 'document', '版式要声明 document（壳据此收窄正文）');
    sameJson(schema.toolbar.map(a => a.id), ['refresh-status', 'oauth-start', 'open-config', 'open-settings']);
    assert(env.block('no-token'), '未配置 Token 要有空态块');
    assert(env.block('no-token').icon, '空态要带图标');
    assert(env.block('no-token').submit.id === 'oauth-start', '空态的主操作是获取 Token');
    // 没有 Token 时同步一定失败：空态取代禁用按钮，而不是留一排灰按钮。
    assert(!env.block('main-actions'), '未配置 Token 时不渲染同步按钮');
  });

  await check('指标区：待下合并为一格，来源可用/仅本地拆两格', async () => {
    const env = setup({ ...IDLE_STATUS, token_configured: true, failed_skipped: 0 });
    await env.init();
    const stats = env.block('status-stats');
    assert(stats && stats.type === 'stats', '要有 stats 块');
    sameJson(stats.metrics.map(m => m.label),
      ['已下载', '关注/收藏待下', '来源可用', '仅本地']);
    assert(stats.metrics[0].value === '12', '指标值由插件格式化（千分位/单位）');
    assert(stats.metrics[1].value === '2/1', '关注/收藏待下是 待下/待下');
    sameJson(stats.metrics[1].hint, '共 3/5');
    assert(stats.metrics[2].value === '9', '来源可用显示来源可用的总数');
    sameJson(stats.metrics[2].hint, '完整 7 · 缺页 2');
    assert(stats.metrics[3].value === '5', '仅本地显示来源失效的保留数');
    sameJson(stats.metrics[3].hint, '标签不可得');
    const main = env.block('main-actions').actions;
    assert(main.length === 2, '主操作只留两个同步按钮（刷新名单入口已移除）');
    sameJson(main.map(a => a.variant), ['accent', 'accent']);
    sameJson(main.map(a => a.label), ['同步关注作品', '同步收藏作品']);
    assert(!env.block('secondary-actions'), '没有失败跳过时不出现重试入口');
    const meta = env.block('status-meta');
    assert(meta.dot === 'success', '已连接要有绿色状态点');
    const maintenance = env.block('maintenance-actions');
    const maintenanceRow = env.block('maintenance-row');
    assert(maintenanceRow && maintenanceRow.label === '维护',
      '维护行标签由 row 提供');
    assert(maintenance && maintenance.actions, '维护行包含 actions');
    const verify = maintenance.actions.find(a => a.id === 'verify-library');
    const recheck = maintenance.actions.find(a => a.id === 'recheck-sources');
    const fill = maintenance.actions.find(a => a.id === 'fill-missing');
    const rebuild = maintenance.actions.find(a => a.id === 'rebuild-all');
    assert(rebuild && rebuild.size === 'sm' && !rebuild.variant,
      '维护行要有「全量重建」小按钮');
    assert(verify && verify.size === 'sm' && !verify.variant,
      '维护行要有「校验本地内容」小按钮');
    assert(recheck && recheck.size === 'sm', '维护行要有「重校验来源」小按钮');
    assert(fill && /补齐缺页（2）/.test(fill.label) && fill.size === 'sm',
      '来源可用且有缺页时要出现补齐按钮');
    const acct = env.block('account-actions').actions;
    const logout = acct.find(a => a.id === 'logout');
    assert(logout && logout.size === 'sm' && logout.variant === 'danger', '清除 Token 是小号危险按钮');
    assert(!acct.find(a => a.id === 'verify-library' || a.id === 'recheck-sources'),
      '维护按钮已从账号区移走');
    assert(!env.block('task-section'), '上次任务正常结束时任务区整块隐藏');
  });

  await check('有失败跳过时：追加失败计数格，并出现重试入口', async () => {
    const env = setup({ ...IDLE_STATUS, token_configured: true, failed_skipped: 3 });
    await env.init();
    const stats = env.block('status-stats');
    const last = stats.metrics.find(m => m.label === '失败跳过');
    assert(last && last.value === '3', '失败计数单独占一格');
    assert(last.tone === 'danger', '失败计数用语义色');
    const retry = env.block('secondary-actions').actions.find(a => a.id === 'retry-failed');
    assert(retry && /3/.test(retry.label), '失败>0 才出现重试入口，且带数量');
  });

  await check('任务运行中：progress 块字段名与 native 契约一致（value/total/text/detail/cancel）', async () => {
    const env = setup({
      ...IDLE_STATUS,
      token_configured: true,
      task: {
        kind: 'following', state: 'running', done: 3, total: 10,
        downloaded: 2, skipped: 1, failed: 0, current: '作品 123',
      },
    });
    await env.init();
    const progress = env.block('task-progress');
    assert(progress, '运行中要有 progress 块');
    assert(progress.type === 'progress');
    assert(progress.value === 3 && progress.total === 10, '进度取 done/total');
    assert(progress.text.indexOf('同步关注作品') === 0, '进度文案带任务类型');
    assert(progress.detail.indexOf('作品 3/10') > 0, '明细行给计数');
    assert(/已用 \d+:\d\d/.test(progress.detail), '明细行要带已用时间，避免只有一个“准备中”');
    assert(progress.indeterminate === false, '有总数时不是不确定进度');
    assert(progress.cancel && progress.cancel.id === 'cancel-task', 'progress 自带取消动作');
    assert(progress.detail.indexOf('作品 123') === 0, '阶段文案（当前处理项）放在明细行最前面');
    assert(!env.block('main-actions').actions.some(a => a.disabled === false),
      '任务运行中同步按钮应禁用');
  });

  await check('总数未定时 progress 标为 indeterminate，不画假百分比', async () => {
    const env = setup({
      ...IDLE_STATUS,
      token_configured: true,
      task: { kind: 'following', state: 'running', done: 0, total: 0, downloaded: 0, skipped: 0, failed: 0 },
    });
    await env.init();
    assert(env.block('task-progress').indeterminate === true, '扫名单阶段要标 indeterminate');
    const idle = env.block('task-progress');
    assert(idle.detail.indexOf('已用') > 0, '没有总数时也要给阶段与已用时间');
  });

  await check('OAuth：start_oauth 后提交登录地址与 form(code)，完成后回到主视图', async () => {
    const env = setup({ ...IDLE_STATUS, token_configured: true });
    await env.init();
    await env.action('oauth-start');
    assert(env.lastCall('start_oauth'), '要调 start_oauth');
    const form = env.block('oauth-form');
    assert(form && form.type === 'form', 'OAuth 视图要有授权码表单');
    sameJson(form.fields.map(f => f.key), ['code']);
    const code = env.block('oauth-url');
    assert(code && code.type === 'code', '登录地址要用可复制的 code 块');
    assert(code.text.indexOf('https://app-api.pixiv.net') === 0, '登录地址要能被复制');
    assert(code.copyable === true, '要支持复制');
    sameJson(env.toolbar().map(a => a.id), ['oauth-close', 'oauth-restart']);

    await env.action('oauth-finish', { values: { code: '  abc123  ' } });
    assert(env.lastCall('finish_oauth'), '要调 finish_oauth');
    assert(env.lastCall('finish_oauth').args[0] === 'abc123', '授权码要去空白后提交');
    // 操作结果走消息级 toast，不进 blocks（旧版是正文里的 banner）。
    const toast = env.schema().toast;
    assert(toast && /Token 获取成功/.test(toast.text), '结果提示用消息级 toast');
    assert(!env.block('notice'), '操作结果不再占用 blocks');
    assert(env.block('main-actions'), '完成后回到主视图');
  });

  await check('单张作品：表单提交 ID 与覆盖选项，成功走 Toast', async () => {
    const env = setup({ ...IDLE_STATUS, token_configured: true });
    env.bridgeResult('download_work', {
      ok: true,
      message: '作品 123 已下载 1 个、覆盖 0 个',
    });
    await env.init();
    const form = env.block('manual-form');
    assert(form && form.type === 'form', '操作区要有单张作品表单');
    assert(form.layout === 'inline', '单张作品是操作区内的 inline 行');
    const manualRow = env.block('manual-row');
    assert(manualRow && manualRow.label === '单张', '单张行标签由 row 提供');
    sameJson(form.fields.map(f => f.key), ['work', 'overwrite']);
    assert(form.fields.find(f => f.key === 'overwrite').type === 'switch',
      '覆盖选项是 switch');
    assert(form.submit && form.submit.size === 'sm' && form.submit.label === '下载',
      '提交按钮是小号「下载」');
    assert(!env.block('manual-section'), '不再渲染独立的单张作品 section');
    await env.action('single-download', { values: { work: ' 123 ', overwrite: true } });
    const call = env.lastCall('download_work');
    assert(call, '提交表单要调 download_work');
    assert(call.args[0] === '123', '作品输入要去空白');
    assert(call.args[1] === true, '覆盖选项按布尔值传给后端');
    const toast = env.schema().toast;
    assert(toast && /作品 123 已下载/.test(toast.text), '结果用 Toast 反馈');
    assert(!env.block('notice-alert'), '成功不产生常驻失败横幅');
  });

  await check('清除 Token：模态确认块由 blocks 派生，确认后才写设置', async () => {
    const env = setup({ ...IDLE_STATUS, token_configured: true });
    await env.init();
    await env.action('logout');
    const dialog = env.block('confirm-dialog');
    assert(dialog && dialog.type === 'confirm', '清除 Token 要弹阻断确认');
    assert(dialog.tone === 'danger' && dialog.title, '确认块带标题与危险语义');
    sameJson([dialog.confirm.id, dialog.cancel.id], ['logout-confirm', 'confirm-cancel']);
    assert(env.callCount('save_settings') === 0, '确认前不能写设置');

    await env.action('confirm-cancel');
    assert(!env.block('confirm-dialog'), '取消后确认块消失（壳据此关闭模态）');
    assert(env.callCount('save_settings') === 0, '取消不能写设置');

    await env.action('logout');
    await env.action('logout-confirm');
    const call = env.lastCall('save_settings');
    assert(call, '确认后要写设置');
    sameJson(call.args[0], { refresh_token: '' });
    assert(!env.block('confirm-dialog'), '执行后确认块消失');
    assert(/已清除/.test(env.schema().toast.text), '结果用 toast 反馈');
  });

  await check('失败用常驻横幅（可关闭），成功才用 Toast', async () => {
    const env = setup({ ...IDLE_STATUS, token_configured: true });
    await env.init();
    await env.action('oauth-start');
    // 空授权码是本地校验失败，不碰网络：OAuth 视图里必须能看到持续可见的错误。
    await env.action('oauth-finish', { values: { code: '   ' } });
    const alert = env.block('notice-alert');
    assert(alert && alert.type === 'banner', '失败要常驻横幅，不是一闪而过的 Toast');
    assert(alert.tone === 'danger', '失败用危险色');
    assert(alert.action && alert.action.id === 'notice-dismiss', '横幅要能手动关闭');
    assert(!env.schema().toast, '失败不弹 Toast');
    await env.action('notice-dismiss');
    assert(!env.block('notice-alert'), '点「知道了」后横幅消失');

    // 成功路径：清除 Token 成功只弹 Toast，不占版面。
    await env.action('oauth-close');
    await env.action('logout');
    await env.action('logout-confirm');
    assert(env.schema().toast && /已清除/.test(env.schema().toast.text), '成功用 Toast');
    assert(!env.block('notice-alert'), '成功不产生常驻横幅');
  });

  await check('重试失败：可重来的操作走就地确认，不弹模态', async () => {
    const env = setup({ ...IDLE_STATUS, token_configured: true, failed_skipped: 2 });
    await env.init();
    await env.action('retry-failed');
    assert(env.block('pending-actions'), '就地二次确认');
    assert(!env.block('confirm-dialog'), '派生数据的清除不弹模态');
    const ids = env.block('pending-actions').actions.map(a => a.id);
    sameJson(ids, ['retry-failed-confirm', 'pending-cancel']);
  });

  await check('限流冷却用横幅提示，不混在正文里', async () => {
    const env = setup({ ...IDLE_STATUS, token_configured: true, rate_limit_cooldown: 84 });
    await env.init();
    const banner = env.block('cooldown');
    assert(banner && banner.type === 'banner' && banner.tone === 'warning', '冷却要有 warning 横幅');
    assert(/01:24/.test(banner.text), '横幅带冷却时间');
  });

  await check('全量重建：先就地确认，确认后才启动后端任务', async () => {
    const env = setup({ ...IDLE_STATUS, token_configured: true });
    env.bridgeResult('rebuild_following', { ok: true, data: { kind: 'following' } });
    await env.init();
    const button = env.block('maintenance-actions').actions.find(a => a.id === 'rebuild-all');
    assert(button && !button.disabled, '维护行要有可用的全量重建按钮');
    await env.action('rebuild-all');
    const pending = env.block('pending-actions');
    sameJson(pending.actions.map(a => a.id), ['rebuild-start', 'pending-cancel']);
    assert(!env.lastCall('rebuild_following'), '确认前不调用后端');
    await env.action('rebuild-start');
    assert(env.lastCall('rebuild_following'), '确认后调用 rebuild_following');
    const toast = env.schema().toast;
    assert(toast && /全量重建/.test(toast.text), '启动后给出全量重建 Toast');
  });

  await check('校验本地内容：启动后台任务，失败留在横幅', async () => {
    const env = setup({ ...IDLE_STATUS, token_configured: true });
    env.bridgeResult('verify_downloaded', { ok: true, started: true, running: true });
    await env.init();
    await env.action('verify-library');
    assert(env.lastCall('verify_downloaded'), '按钮要调 verify_downloaded');
    const toast = env.schema().toast;
    assert(toast && /正在校验本地内容/.test(toast.text), '启动后要给"正在校验"的 Toast');
    assert(!env.block('notice-alert'), '启动成功不产生横幅');

    const failing = setup({ ...IDLE_STATUS, token_configured: true });
    failing.bridgeResult('verify_downloaded', { ok: false, error: '同步任务进行中' });
    await failing.init();
    await failing.action('verify-library');
    const alert = failing.block('notice-alert');
    assert(alert && /校验启动失败/.test(alert.text), '启动失败留在常驻横幅');
    assert(!failing.schema().toast, '失败不弹 Toast');
  });

  await check('校验本地内容：后台任务期间有进度块，结束后补结果 Toast', async () => {
    const running = {
      ...IDLE_STATUS, token_configured: true,
      library: {
        available: true, busy: true, entries: 0, dirs: 0, last_verify_at: 0,
        task: { state: 'running', total: 9054, processed: 1516,
                current: 'Leafpie/106706225', extra: {} },
      },
    };
    const env = setup(running);
    await env.init();
    const progress = env.block('library-progress');
    assert(progress && progress.type === 'progress', '校验期间要有进度块');
    assert(progress.value === 1516 && progress.total === 9054, '进度取 processed/total');
    assert(/个目录/.test(progress.detail), '明细要说明已处理目录数');
    assert(/Leafpie/.test(progress.detail), '明细要给出当前目录');
    assert(progress.cancel && progress.cancel.id === 'cancel-verify', '要有停止校验动作');
    assert(env.block('main-actions').actions.every(a => a.disabled === true),
      '校验在跑时同步按钮要禁用');
    assert(env.block('account-actions').actions.every(a => a.disabled === true),
      '校验在跑时维护按钮要禁用');
    assert(env.block('maintenance-actions').actions.every(a => a.disabled === true),
      '校验在跑时维护行按钮要禁用');

    // 结束：busy=false，结果计数来自引擎任务 extra 的 pass_end 摘要
    env.status({
      ...IDLE_STATUS, token_configured: true,
      library: {
        available: true, busy: false, entries: 29534, dirs: 9083, last_verify_at: 1,
        task: { state: 'done', extra: {
          total: 29534, imported: 3, stale_removed: 1, incomplete: 2 } },
      },
    });
    await env.action('refresh-status');
    const toast = env.schema().toast;
    assert(toast && /本地内容已校验/.test(toast.text), '结束后要有结果 Toast');
    assert(/新增 3/.test(toast.text) && /移除失效 1/.test(toast.text)
      && /缺页重新入队 2/.test(toast.text), 'Toast 要给出三个业务计数');
    assert(!env.block('library-progress'), '结束后进度块消失');
    assert(/本地索引 29,534 项/.test(env.block('account-status').text), '账号区显示索引条目数');
  });

  await check('本地索引被动同步阶段：显示同步说明，不冒充校验也不给停止按钮', async () => {
    const env = setup({
      ...IDLE_STATUS, token_configured: true,
      library: {
        available: true, busy: true, entries: 120, dirs: 30, last_verify_at: 1,
        task: { state: 'done', extra: {} }, version_stale: true, stale_dirs: 30,
      },
    });
    await env.init();
    assert(!env.block('library-progress'), '被动同步阶段不能显示校验进度与停止校验');
    const sync = env.block('library-sync');
    assert(sync && /正在同步本地索引/.test(sync.text), '被动同步阶段要说明正在同步索引');
    assert(env.block('main-actions').actions.every(a => a.disabled === true),
      '被动同步进行中同步按钮仍要禁用');
  });

  await check('停止校验：已结束按中性结果提示，明确失败不再显示未知错误', async () => {
    const running = {
      ...IDLE_STATUS, token_configured: true,
      library: {
        available: true, busy: true, entries: 0, dirs: 0, last_verify_at: 0,
        task: { state: 'running', total: 10, processed: 1, current: 'a', extra: {} },
      },
    };
    const ended = setup(running);
    ended.bridgeResult('cancel_verify', { ok: true, cancelled: false });
    await ended.init();
    await ended.action('cancel-verify');
    assert(ended.lastCall('cancel_verify'), '停止校验要调 cancel_verify');
    const toast = ended.schema().toast;
    assert(toast && /校验已结束/.test(toast.text), '刚结束的校验按中性结果提示');
    assert(!ended.block('notice-alert'), '刚结束的校验不产生失败横幅');

    const refused = setup(running);
    refused.bridgeResult('cancel_verify', {
      ok: false, error: '本地索引正在同步，校验尚未开始，无法停止',
    });
    await refused.init();
    await refused.action('cancel-verify');
    const alert = refused.block('notice-alert');
    assert(alert && /无法停止/.test(alert.text), '失败原因要来自后端');
    assert(!/未知错误/.test(alert.text), '不能把无原因的失败显示成未知错误');
  });

  await check('重校验来源：有入口、进度与取消，运行期间禁用同步', async () => {
    const env = setup({ ...IDLE_STATUS, token_configured: true });
    env.bridgeResult('recheck_sources', { ok: true, started: true, running: true });
    await env.init();
    const button = env.block('maintenance-actions').actions.find(a => a.id === 'recheck-sources');
    assert(button && button.size === 'sm', '维护行要有「重校验来源」小按钮');
    await env.action('recheck-sources');
    assert(env.lastCall('recheck_sources'), '按钮要调 recheck_sources');
    const toast = env.schema().toast;
    assert(toast && /正在重校验来源/.test(toast.text), '启动后要给"正在重校验"的 Toast');

    const running = setup({
      ...IDLE_STATUS, token_configured: true,
      recheck: {
        available: true, busy: true,
        task: { state: 'running', total: 343, processed: 10,
                current: '查询作品 123427390（10/343）', extra: {} },
      },
    });
    await running.init();
    const progress = running.block('recheck-progress');
    assert(progress && progress.type === 'progress', '重校验期间要有进度块');
    assert(progress.value === 10 && progress.total === 343, '进度取 processed/total');
    assert(/查询作品 123427390/.test(progress.detail), '明细要有当前作品');
    assert(progress.cancel && progress.cancel.id === 'cancel-recheck', '要有取消重校验动作');
    assert(running.block('main-actions').actions.every(a => a.disabled === true),
      '重校验在跑时同步按钮要禁用');
    assert(running.block('account-actions').actions.every(a => a.disabled === true),
      '重校验在跑时维护按钮要禁用');
    assert(running.block('maintenance-actions').actions.every(a => a.disabled === true),
      '重校验在跑时维护行按钮要禁用');
  });

  await check('补齐缺页：维护行按钮启动任务，并显示进度与取消', async () => {
    const env = setup({ ...IDLE_STATUS, token_configured: true });
    env.bridgeResult('fill_missing_pages', { ok: true, started: true, running: true });
    await env.init();
    const button = env.block('maintenance-actions').actions.find(a => a.id === 'fill-missing');
    assert(button && /补齐缺页（2）/.test(button.label), '维护行要有补齐缺页按钮');
    await env.action('fill-missing');
    assert(env.lastCall('fill_missing_pages'), '按钮要调 fill_missing_pages');

    const running = setup({
      ...IDLE_STATUS, token_configured: true,
      manual_fill: {
        available: true, busy: true,
        task: { state: 'running', total: 2, processed: 1,
                current: '补齐作品 99302545（1/2）' },
      },
    });
    await running.init();
    const progress = running.block('fill-progress');
    assert(progress && progress.type === 'progress', '补齐期间要有进度块');
    assert(progress.value === 1 && progress.total === 2, '进度取 processed/total');
    assert(progress.cancel && progress.cancel.id === 'cancel-manual-fill', '要有停止补齐动作');
    assert(running.block('maintenance-actions').actions.every(a => a.disabled === true),
      '补齐在跑时维护行按钮要禁用');
  });

  await check('GIF 行：row 包 switch+全部转 WebP，再挂回退动作', async () => {
    const env = setup({ ...IDLE_STATUS, token_configured: true });
    await env.init();
    const row = env.block('gif-row');
    assert(row && row.type === 'row' && row.label === 'GIF', 'GIF 行用 row 提供标签');
    const form = env.block('gif-form');
    const actions = env.block('gif-actions');
    assert(form && form.layout === 'inline' && form.fields[0].type === 'switch',
      'GIF 行左侧是 inline form + switch');
    assert(form.fields[0].change && form.fields[0].change.id === 'gif-default-change',
      '开关切换要即时保存');
    assert(form.submit.id === 'gif-all-webp', 'form 的 submit 是全部转 WebP');
    assert(actions.actions.some(a => a.id === 'gif-restore'), 'actions 里是回退原 GIF');
    await env.action('gif-all-webp');
    assert(env.lastCall('gif_to_webp_all'), '全部转 WebP 要调 gif_to_webp_all');
    await env.action('gif-restore');
    assert(env.lastCall('restore_gifs'), '回退原 GIF 要调 restore_gifs');
  });

  await check('GIF 批量：进度在操作区，运行期间禁用维护行', async () => {
    const running = setup({
      ...IDLE_STATUS, token_configured: true,
      gif_batch: {
        available: true, busy: true,
        task: { kind: 'pixiv-sync-gif-to_webp', state: 'running', total: 231,
                processed: 10, current: '处理作品 123 第 2 页（10/231）' },
      },
    });
    await running.init();
    const progress = running.block('gif-progress');
    assert(progress && progress.value === 10 && progress.total === 231, 'GIF 任务要有进度');
    assert(progress.cancel && progress.cancel.id === 'cancel-gif-batch', 'GIF 任务可取消');
    assert(running.block('maintenance-actions').actions.every(a => a.disabled === true),
      'GIF 任务在跑时维护行按钮禁用');
  });

  await check('信息待补：元数据列表、批量/单条补齐与 unknown 转仅本地确认', async () => {
    const env = setup({
      ...IDLE_STATUS, token_configured: true,
      metadata_pending: {
        count: 1,
        items: [{ id: 111, title: '别标题', user_name: '', missing: ['user_name', 'tags'] }],
      },
      unknown_works: {
        count: 1,
        items: [{ id: 222, reason: 'source_lost_author_unknown', detected_at: 1700000000 }],
      },
    });
    await env.init();
    const section = env.block('info-pending-section');
    assert(section && section.type === 'section' && section.title === '信息待补',
      '有待补时显示「信息待补」区块');
    const meta = env.block('info-pending-meta');
    assert(meta && /元数据待补 1 条/.test(meta.text) && /来源未知 1 条/.test(meta.text),
      '摘要同时给出元数据待补与来源未知数量');
    const pending = env.block('metadata-pending');
    assert(pending && pending.type === 'list', '元数据待补用 list 展示');
    assert(/111/.test(pending.items[0].title) && /别标题/.test(pending.items[0].title),
      '列表项含作品 ID 与标题');
    assert(/作者、标签/.test(pending.items[0].sub), '列表项列出缺失字段');
    assert(pending.items[0].actions[0].id === 'fill-metadata-one', '单条补齐按钮');
    assert(pending.items[0].actions[0].payload.id === 111, '单条补齐携带作品 ID');
    const all = env.block('metadata-actions').actions[0];
    assert(all.id === 'fill-metadata-all' && /全部补齐（1）/.test(all.label),
      '批量补齐按钮带数量');
    await env.action('fill-metadata-all');
    assert(env.lastCall('fill_metadata'), '批量补齐调 fill_metadata');
    await env.action('fill-metadata-one', { id: 111 });
    assert(env.lastCall('fill_metadata_one').args[0] === 111, '单条补齐传作品 ID');

    const unknown = env.block('unknown-works');
    assert(unknown && unknown.type === 'list', 'unknown 条目并入同一区块');
    assert(/222/.test(unknown.items[0].title), 'unknown 列表项含作品 ID');
    assert(/来源 404 且作者无法确认/.test(unknown.items[0].sub), 'unknown 原因用可读文案');
    assert(unknown.items[0].actions[0].id === 'unknown-to-local', '提供记为仅本地动作');
    await env.action('unknown-to-local', { id: 222 });
    assert(env.callCount('unknown_to_local') === 0, '确认前不能写后端');
    const confirm = env.block('pending-actions').actions.map(a => a.id);
    sameJson(confirm, ['unknown-to-local-confirm', 'pending-cancel']);
    await env.action('unknown-to-local-confirm', { id: 222 });
    assert(env.lastCall('unknown_to_local').args[0] === 222, '确认后传作品 ID');
    const toast = env.schema().toast;
    assert(toast && /已记为仅本地/.test(toast.text), '转为仅本地用 Toast 反馈');

    const none = setup({ ...IDLE_STATUS, token_configured: true });
    await none.init();
    assert(!none.block('info-pending-section'), '没有待补与 unknown 时整块不出现');
  });

  await check('信息待补：补齐任务进度、取消与运行期间禁用', async () => {
    const env = setup({
      ...IDLE_STATUS, token_configured: true,
      metadata_pending: { count: 2, items: [
        { id: 111, title: '', missing: ['title'] },
        { id: 112, title: '', missing: ['title'] },
      ] },
      info_fill: {
        available: true, busy: true,
        task: { state: 'running', total: 2, processed: 1, current: '查询作品 111（1/2）' },
      },
    });
    await env.init();
    const progress = env.block('info-fill-progress');
    assert(progress && progress.value === 1 && progress.total === 2, '信息补齐要显示进度');
    assert(/查询作品 111/.test(progress.detail), '进度明细带当前作品');
    assert(progress.cancel && progress.cancel.id === 'cancel-metadata-fill', '可停止信息补齐');
    assert(env.block('metadata-actions').actions.every(a => a.disabled === true),
      '信息补齐在跑时待补操作禁用');
    await env.action('cancel-metadata-fill');
    assert(env.lastCall('cancel_metadata_fill'), '停止动作调 cancel_metadata_fill');
  });

  await check('GIF/补齐失败明细：列表、单条重试与重试失败项', async () => {
    const env = setup({
      ...IDLE_STATUS, token_configured: true,
      gif_batch: {
        available: true, busy: false, task: null,
        last_report: { targets: 2, completed: 1, failed: 1, direction: 'to_webp', mode: 'all' },
        failures: [{
          id: 123, page: 1, url: 'https://img/123.gif',
          reason: 'download HTTP 404: https://img/123.gif', direction: 'to_webp',
        }],
        failure_count: 1,
      },
      manual_fill: {
        available: true, busy: false, task: null,
        last_report: { targets: 1, completed: 0, errors: 1, remaining: 1 },
        failures: [{ id: 456, reason: '作品 456 不存在或已删除（HTTP 404）' }],
        failure_count: 1,
      },
    });
    await env.init();
    const gifList = env.block('gif-failures');
    assert(gifList && gifList.type === 'list', 'GIF 失败项用 list 展示');
    const gifItem = gifList.items[0];
    assert(/123/.test(gifItem.title) && /第 2 页/.test(gifItem.title), '失败项含作品与页码');
    assert(/download HTTP 404/.test(gifItem.sub), '失败项显示错误原因');
    assert(/转 WebP/.test(gifItem.meta) && /https:\/\/img\/123\.gif/.test(gifItem.meta),
      '失败项显示方向与 URL');
    assert(gifItem.actions[0].id === 'gif-retry-one', '单条重试动作');
    await env.action('gif-retry-one', gifItem.actions[0].payload);
    const gifCall = env.lastCall('retry_gif_failure');
    sameJson(gifCall.args, [123, 1, 'to_webp']);
    const gifRetryAll = env.block('gif-failure-actions').actions[0];
    assert(gifRetryAll.id === 'gif-retry-failed' && /重试失败项（1）/.test(gifRetryAll.label),
      '重试失败项按钮带数量');
    await env.action('gif-retry-failed');
    assert(env.lastCall('retry_gif_failures'), '重试失败项调 retry_gif_failures');

    const fillList = env.block('fill-failures');
    assert(fillList && fillList.type === 'list', '补齐失败项用 list 展示');
    const fillItem = fillList.items[0];
    assert(/456/.test(fillItem.title) && /HTTP 404/.test(fillItem.sub), '补齐失败项含作品与原因');
    await env.action('fill-retry-one', fillItem.actions[0].payload);
    assert(env.lastCall('retry_fill_failure').args[0] === 456, '补齐单条重试传作品 ID');
    await env.action('fill-retry-failed');
    assert(env.lastCall('retry_fill_failures'), '补齐重试失败项调 retry_fill_failures');
  });

  await check('本地内容空闲时保留概要：上次校验、索引待更新与上次变更计数', async () => {
    const env = setup({
      ...IDLE_STATUS, token_configured: true,
      library: {
        available: true, busy: false, entries: 120, dirs: 30, last_verify_at: 1700000000,
        version_stale: true, stale_dirs: 4,
        task: { state: 'done', extra: {
          total: 120, imported: 2, stale_removed: 1, incomplete: 3, zero_removed: 1 } },
      },
    });
    await env.init();
    const meta = env.block('library-meta');
    assert(meta && meta.type === 'text', '空闲时也要给一行索引概要');
    assert(/已索引 120 项/.test(meta.text), '概要带条目数');
    assert(/上次校验/.test(meta.text), '概要带上次校验时间');
    assert(/索引待更新（4 个目录）/.test(meta.text), '版本落后要说明，并给待盖章目录数');
    assert(/新增 2/.test(meta.text) && /移除失效 1/.test(meta.text)
      && /缺页重新入队 3/.test(meta.text) && /清 0 字节 1/.test(meta.text),
      '上次校验的变更计数留在面板上');
    assert(!env.block('library-progress'), '空闲时没有进度块');

    // 从未索引也从未校验：整块不出现，不给一行空文案。
    const fresh = setup({
      ...IDLE_STATUS, token_configured: true,
      library: {
        available: true, busy: false, entries: 0, dirs: 0, last_verify_at: 0,
        version_stale: false, stale_dirs: 0, task: null,
      },
    });
    await fresh.init();
    assert(!fresh.block('library-meta'), '没有索引也没有校验记录时整块不出现');
  });

  await check('取消是乐观的：点击后界面立刻变，不等后端返回', async () => {
    const env = setup({
      ...IDLE_STATUS,
      token_configured: true,
      running: true,
      task: {
        kind: 'following', state: 'running', done: 3, total: 10,
        downloaded: 2, skipped: 1, failed: 0, current: '作品 123',
      },
    });
    // 后端永不返回：如果实现是"等 cancel_task 回来再改界面"，进度块就会留在原地。
    env.bridgeResult('cancel_task', new Promise(() => {}));
    await env.init();
    assert(env.block('task-progress'), '取消前有进度块');
    void env.action('cancel-task');
    assert(!env.block('task-progress'), '点击后立刻不再显示进度块（乐观取消）');
    const toast = env.schema().toast;
    assert(toast && /已取消/.test(toast.text), '点击后立刻给“已取消”的提示');
  });

  await check('settings-saved 由壳回发后重读 get_status', async () => {
    const env = setup({ ...IDLE_STATUS, token_configured: true });
    await env.init();
    const before = env.callCount('get_status');
    await env.action('settings-saved');
    assert(env.callCount('get_status') > before, '设置保存后要重读状态');
  });

  await check('单张行草稿：manual-draft 不重发 blocks，成功清空、失败保留', async () => {
    const env = setup({ ...IDLE_STATUS, token_configured: true });
    await env.init();
    let form = env.block('manual-form');
    assert(form, '要有单张行表单');
    sameJson(form.fields.map(f => f.change && f.change.id), ['manual-draft', 'manual-draft'],
      'work/overwrite 两个字段都配置 change，草稿交给逻辑页');
    const before = env.schemaCount();
    await env.action('manual-draft', { values: { work: ' 777 ' } });
    assert(env.schemaCount() === before, '输入草稿不能重发 blocks（否则重建表单打断输入）');
    await env.action('manual-draft', { values: { overwrite: true } });
    assert(env.schemaCount() === before, '切换覆盖开关也不重发 blocks');
    // 下一次渲染（刷新状态）把草稿写回字段值
    await env.action('refresh-status');
    form = env.block('manual-form');
    assert(form.fields.find(f => f.key === 'work').value === ' 777 ', '重发 blocks 时字段值取自草稿');
    assert(form.fields.find(f => f.key === 'overwrite').value === true, '覆盖开关草稿要保留');

    // 失败保留输入
    env.bridgeResult('download_work', { ok: false, error: '未找到作品' });
    await env.action('single-download', { values: { work: '888', overwrite: true } });
    form = env.block('manual-form');
    assert(form.fields.find(f => f.key === 'work').value === '888', '失败后保留用户输入');
    assert(form.fields.find(f => f.key === 'overwrite').value === true, '失败后保留覆盖开关');
    assert(env.block('notice-alert'), '失败走常驻横幅');

    // 成功清空
    env.bridgeResult('download_work', { ok: true, message: '作品 999 已下载 1 个' });
    await env.action('single-download', { values: { work: '999', overwrite: true } });
    form = env.block('manual-form');
    assert(form.fields.find(f => f.key === 'work').value === '', '成功后清空输入');
    assert(form.fields.find(f => f.key === 'overwrite').value === false, '成功后复位覆盖开关');
  });

  await check('本地校验期间：单张行、信息待补与 GIF/补齐重试都禁用', async () => {
    const env = setup({
      ...IDLE_STATUS, token_configured: true,
      library: {
        available: true, busy: true, entries: 0, dirs: 0, last_verify_at: 0,
        task: { state: 'running', total: 10, processed: 1, current: 'a', extra: {} },
      },
      metadata_pending: { count: 1, truncated: false, items: [
        { id: 11, title: 't', user_name: '', missing: ['tags'] }] },
      unknown_works: { count: 1, truncated: false, items: [
        { id: 22, reason: 'source_lost_author_unknown', detected_at: 0 }] },
      gif_batch: {
        available: true, busy: false, task: null, last_report: null,
        failures: [{ id: 33, page: 0, url: 'https://img/33.gif', reason: 'x', direction: 'to_webp' }],
      },
      manual_fill: {
        available: true, busy: false, task: null, last_report: null,
        failures: [{ id: 44, reason: 'y' }],
      },
    });
    await env.init();
    assert(env.block('manual-form').submit.disabled === true, '校验期间单张「下载」禁用');
    assert(env.block('metadata-actions').actions.every(a => a.disabled === true),
      '信息待补的批量补齐禁用');
    assert(env.block('metadata-pending').items.every(
      item => item.actions.every(a => a.disabled === true)), '待补条目的单条补齐禁用');
    assert(env.block('unknown-works').items.every(
      item => item.actions.every(a => a.disabled === true)), 'unknown 的记为仅本地禁用');
    assert(env.block('gif-form').fields[0].disabled === true, 'GIF 默认开关禁用');
    assert(env.block('gif-failures').items.every(
      item => item.actions.every(a => a.disabled === true)), 'GIF 失败单条重试禁用');
    assert(env.block('gif-failure-actions').actions.every(a => a.disabled === true),
      'GIF 重试失败项禁用');
    assert(env.block('fill-failures').items.every(
      item => item.actions.every(a => a.disabled === true)), '补齐失败单条重试禁用');
    assert(env.block('fill-failure-actions').actions.every(a => a.disabled === true),
      '补齐重试失败项禁用');
  });

  await check('后台任务失败/取消在页面上可见：GIF 失败、补齐取消、信息补齐错误', async () => {
    const env = setup({
      ...IDLE_STATUS, token_configured: true,
      gif_batch: {
        available: true, busy: false,
        task: { kind: 'pixiv-sync-gif-to_webp', state: 'done', success: false,
                error_count: 1, errors: ['登录失败: HTTP 401'] },
        last_report: { targets: 1, completed: 0, failed: 0, skipped: 0, direction: 'to_webp', mode: 'all' },
        failures: [],
      },
      manual_fill: {
        available: true, busy: false,
        task: { kind: 'pixiv-sync-fill', state: 'cancelled', cancelled: true, success: false, errors: [] },
        last_report: { targets: 5, completed: 2, errors: 0, remaining: 3 },
        failures: [],
      },
      info_fill: {
        available: true, busy: false,
        task: { kind: 'pixiv-sync-metadata', state: 'done', success: true,
                error_count: 1, errors: ['作品 9 查询失败: HTTP 500'] },
        last_report: { targets: 2, filled: 1, lost: 0, incomplete: 0, errors: 1, remaining: 0 },
      },
    });
    await env.init();
    const gifFailed = env.block('gif-task-failed');
    assert(gifFailed && gifFailed.type === 'banner' && gifFailed.tone === 'danger',
      'GIF 任务致命失败用危险横幅');
    assert(/登录失败/.test(gifFailed.text), '失败横幅列出 task.errors');
    const fillCancelled = env.block('fill-task-cancelled');
    assert(fillCancelled && /补齐缺页已停止/.test(fillCancelled.text), '补齐取消要留在页面上');
    const infoErrors = env.block('info-task-errors');
    assert(infoErrors && /HTTP 500/.test(infoErrors.text) && infoErrors.tone === 'danger',
      '信息补齐记录的错误可见');
  });

  await check('GIF 单条重试进度按 task.extra.mode 显示重试文案', async () => {
    const single = setup({
      ...IDLE_STATUS, token_configured: true,
      gif_batch: {
        available: true, busy: true,
        task: { kind: 'pixiv-sync-gif-to_webp', state: 'running', total: 1, processed: 0,
                current: '处理作品 123 第 2 页（1/1）',
                extra: { mode: 'retry_one', direction: 'to_webp' } },
      },
    });
    await single.init();
    assert(/重试单条 GIF/.test(single.block('gif-progress').text),
      '单条重试不能显示成「全部转 WebP」');
    const all = setup({
      ...IDLE_STATUS, token_configured: true,
      gif_batch: {
        available: true, busy: true,
        task: { kind: 'pixiv-sync-gif-retry', state: 'running', total: 1, processed: 0,
                current: '处理作品 123 第 2 页（1/1）',
                extra: { mode: 'retry_all', direction: 'retry' } },
      },
    });
    await all.init();
    assert(/重试 GIF 失败项/.test(all.block('gif-progress').text), '全部重试保持重试文案');
  });

  await check('信息待补/unknown 列表截断时提示只显示前 100 条', async () => {
    const env = setup({
      ...IDLE_STATUS, token_configured: true,
      metadata_pending: {
        count: 150, truncated: true,
        items: Array.from({ length: 100 }, (_, i) => ({ id: i + 1, title: '', missing: ['title'] })),
      },
      unknown_works: {
        count: 120, truncated: true,
        items: Array.from({ length: 100 }, (_, i) => ({
          id: 1000 + i, reason: 'source_lost_author_unknown', detected_at: 0 })),
      },
    });
    await env.init();
    const meta = env.block('metadata-pending-truncated');
    assert(meta && /前 100 条/.test(meta.text) && /50 条未显示/.test(meta.text),
      '待补截断要说明还有 50 条');
    const unknown = env.block('unknown-truncated');
    assert(unknown && /前 100 条/.test(unknown.text) && /20 条未显示/.test(unknown.text),
      'unknown 截断要说明还有 20 条');
  });

  await check('取消动作：停止校验/重校验/补齐/GIF 各调对应后端接口', async () => {
    const env = setup({ ...IDLE_STATUS, token_configured: true });
    await env.init();
    const cases = [
      ['cancel-verify', 'cancel_verify'],
      ['cancel-recheck', 'cancel_recheck'],
      ['cancel-manual-fill', 'cancel_manual_fill'],
      ['cancel-gif-batch', 'cancel_gif_batch'],
    ];
    for (const [action, method] of cases) {
      await env.action(action);
      assert(env.lastCall(method), action + ' 要调 ' + method);
      const toast = env.schema().toast;
      assert(toast && /已请求停止/.test(toast.text), action + ' 成功要给停止提示');
    }
  });

  await check('GIF 默认开关：切换即时保存 gif_to_webp 并回读状态', async () => {
    const env = setup({ ...IDLE_STATUS, token_configured: true });
    env.bridgeResult('save_settings', { success: true });
    await env.init();
    await env.action('gif-default-change', { values: { gif_webp: false } });
    sameJson(env.lastCall('save_settings').args[0], { gif_to_webp: false });
    assert(/已关闭下载时 GIF 转 WebP/.test(env.schema().toast.text), '关闭有提示');
    await env.action('gif-default-change', { values: { gif_webp: true } });
    sameJson(env.lastCall('save_settings').args[0], { gif_to_webp: true });
    assert(/已开启下载时 GIF 转 WebP/.test(env.schema().toast.text), '开启有提示');
  });

  await check('就地确认：取消不调后端，确认才调 retry_failed', async () => {
    const env = setup({ ...IDLE_STATUS, token_configured: true, failed_skipped: 2 });
    await env.init();
    await env.action('retry-failed');
    assert(env.block('pending-actions'), '先出就地确认');
    await env.action('pending-cancel');
    assert(!env.block('pending-actions'), '取消后确认块消失');
    assert(env.callCount('retry_failed') === 0, '取消不能调后端');
    await env.action('retry-failed');
    await env.action('retry-failed-confirm');
    assert(env.callCount('retry_failed') === 1, '确认后才调 retry_failed');
    assert(!env.block('pending-actions'), '确认后确认块消失');
  });

  await check('就地确认：unknown 转仅本地可取消，取消不写后端', async () => {
    const env = setup({
      ...IDLE_STATUS, token_configured: true,
      unknown_works: { count: 1, truncated: false,
        items: [{ id: 222, reason: 'source_lost_author_unknown', detected_at: 0 }] },
    });
    await env.init();
    await env.action('unknown-to-local', { id: 222 });
    await env.action('pending-cancel');
    assert(env.callCount('unknown_to_local') === 0, '取消不写后端');
    assert(!env.block('pending-actions'), '取消后确认块消失');
  });

  await check('重复 cubby:native-init 不重复加载、不叠定时器', async () => {
    const env = setup({ ...IDLE_STATUS, token_configured: true });
    await env.init();
    const statusCalls = env.callCount('get_status');
    const schemas = env.schemaCount();
    await env.init();
    assert(env.callCount('get_status') === statusCalls, '重复 init 不再拉状态');
    assert(env.schemaCount() === schemas, '重复 init 不重发 blocks');
    assert(env.timers.size === 1, '只保留一个轮询定时器');
  });

  await check('被动同步收尾不误报「本地内容已校验」', async () => {
    const env = setup({
      ...IDLE_STATUS, token_configured: true,
      library: {
        available: true, busy: true, entries: 0, dirs: 0, last_verify_at: 0,
        task: null, version_stale: true, stale_dirs: 1,
      },
    });
    await env.init();
    env.status({
      ...IDLE_STATUS, token_configured: true,
      library: {
        available: true, busy: false, entries: 120, dirs: 30, last_verify_at: 0,
        task: null, version_stale: false, stale_dirs: 0,
      },
    });
    await env.action('refresh-status');
    const toast = env.schema().toast;
    assert(!toast || !/本地内容已校验/.test(toast.text),
      '被动同步收尾不能弹校验完成提示');
  });

  await check('校验完成提示的总数取索引条目数（文件数）而不是作品数', async () => {
    const running = setup({
      ...IDLE_STATUS, token_configured: true,
      library: {
        available: true, busy: true, entries: 0, dirs: 0, last_verify_at: 0,
        task: { state: 'running', total: 9000, processed: 10, current: 'a', extra: {} },
      },
    });
    await running.init();
    running.status({
      ...IDLE_STATUS, token_configured: true,
      library: {
        available: true, busy: false, entries: 29534, dirs: 9083, last_verify_at: 1,
        task: { state: 'done', extra: {
          total: 20000, imported: 3, stale_removed: 1, incomplete: 2 } },
      },
    });
    await running.action('refresh-status');
    const toast = running.schema().toast;
    assert(toast && /本地内容已校验：共 29,534 张/.test(toast.text),
      '总数用 entries（文件数）');
    assert(!/共 20,000 张/.test(toast.text), '不能用 extra.total（作品数）');
  });

  await check('旧刷新路径的 finished 结果：校验提示仍可见并保留变更计数', async () => {
    const env = setup({
      ...IDLE_STATUS, token_configured: true,
      library: {
        available: false, busy: false, task: null, entries: 0, dirs: 0,
        last_verify_at: 0, version_stale: false, stale_dirs: 0,
      },
    });
    env.bridgeResult('verify_downloaded', {
      ok: true, started: false, finished: true, total: 3, imported: 2,
    });
    await env.init();
    await env.action('verify-library');
    const toast = env.schema().toast;
    assert(toast && /本地内容已校验/.test(toast.text), '旧路径给出校验提示');
    assert(/新增 2/.test(toast.text), '保留变更计数');
    assert(!/共 0 张/.test(toast.text), '拿不到索引条目数时不报 0 张');
  });

  await check('并发动作：取消动作结束后不提前放行新动作', async () => {
    const env = setup({
      ...IDLE_STATUS, token_configured: true, running: true,
      task: { kind: 'following', state: 'running', done: 1, total: 10,
              downloaded: 0, skipped: 0, failed: 0 },
    });
    env.bridgeResult('cancel_task', new Promise(() => {}));
    await env.init();
    void env.action('cancel-task');
    await new Promise((resolve) => setImmediate(resolve));
    await env.action('pending-cancel');
    await env.action('sync-following');
    assert(env.callCount('sync_following') === 0,
      '前一个动作未结束时不能因为取消动作结束就开始新动作');
  });

  await check('原生面板挂载统一刷新控件：打开即被动同步一次，容器是隐藏节点', async () => {
    const env = setup({ ...IDLE_STATUS, token_configured: true });
    await env.init();
    assert(env.freshnessLog.mounts.length === 1, '控件只挂载一次');
    const mount = env.freshnessLog.mounts[0];
    assert(mount.plugin === 'pixiv-sync', 'plugin 名要与 manifest 一致');
    assert(mount.unit === '张', '单位与后端声明一致');
    assert(typeof mount.onChange === 'function', '报告有变化时要有重读回调');
    assert(mount.container && mount.container.tagName === 'div', '容器是真实节点');
    assert(mount.container.hidden === true, '隐藏节点不占面板版面');
    sameJson(env.freshnessLog.syncs, [''], '打开面板时同步一次，作用域为空串（全部根）');
  });

  await check('被动同步发现有变化时重读本地内容（get_status）', async () => {
    const env = setup({ ...IDLE_STATUS, token_configured: true });
    await env.init();
    const before = env.callCount('get_status');
    env.freshnessLog.mounts[0].onChange({ action: 'sync', added: 1 });
    await new Promise((resolve) => setImmediate(resolve));
    assert(env.callCount('get_status') > before,
      'onChange 必须重读一次状态（本地内容索引在 get_status.library 里）');
    assert(env.freshnessLog.mounts.length === 1, '重读不能重新挂载控件');
  });

  await check('pagehide 销毁刷新控件（不留轮询与挂载句柄）', async () => {
    const env = setup(IDLE_STATUS);
    await env.init();
    for (const fn of env.listeners.pagehide || []) fn({});
    assert(env.freshnessLog.destroyed === 1, 'onDispose 要销毁控件');
  });

  await check('pagehide 清理轮询定时器（iframe 被移除后不残留 timer）', async () => {
    const env = setup(IDLE_STATUS);
    await env.init();
    assert(env.timers.size > 0, '初始化后应有一个轮询定时器');
    for (const fn of env.listeners.pagehide || []) fn({});
    assert(env.timers.size === 0, 'pagehide 后不能继续轮询');
  });

  await check('缺少 /shell/native-client.js 时向壳报 native-error，而不是空白面板', async () => {
    const messages = [];
    const sandbox = {
      window: {
        parent: { postMessage: (payload) => messages.push(payload) },
        location: { origin: 'http://127.0.0.1:18080' },
        addEventListener() { },
      },
      document: {},
      console,
    };
    const ctx = vm.createContext(sandbox);
    vm.runInContext(fs.readFileSync(NATIVE, 'utf8'), ctx);
    const error = messages.find(m => m.type === 'cubby:native-error');
    assert(error, '缺客户端时要报 native-error');
    assert(/native-client\.js/.test(error.error), '错误文案要指出缺哪个文件');
  });
}

run().then(() => {
  console.log(failed ? ('\n' + failed + ' 例失败') : ('\npixiv-sync 原生面板 ' + total + ' 例通过'));
  process.exit(failed ? 1 : 0);
}, (e) => {
  console.log('用例执行崩溃：' + (e && e.message ? e.message : e));
  process.exit(1);
});
"""


@unittest.skipUnless(shutil.which('node'), '未检测到 node，跳过 pixiv-sync 原生面板用例')
class PixivSyncNativeJsTest(unittest.TestCase):
    def test_native_client_contract(self):
        with tempfile.TemporaryDirectory() as tmp:
            harness = Path(tmp) / 'pixiv_native_harness.js'
            harness.write_text(HARNESS, encoding='utf-8')
            proc = subprocess.run(
                ['node', str(harness), str(PROJECT_ROOT)],
                cwd=str(PROJECT_ROOT), capture_output=True, text=True,
                encoding='utf-8', errors='replace', timeout=120,
            )
        if proc.returncode != 0:
            self.fail(f'pixiv-sync 原生面板用例失败（exit={proc.returncode}）\n'
                      f'--- stdout ---\n{proc.stdout}\n--- stderr ---\n{proc.stderr}')


if __name__ == '__main__':   # pragma: no cover
    unittest.main()
