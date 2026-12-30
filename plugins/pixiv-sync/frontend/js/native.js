// Pixiv 同步 native 逻辑页。
//
// 本页不渲染界面：它把同步状态、任务进度与设置编译成壳的原生内容 blocks（见
// shell/frontend/src/core/plugin-content.ts），由壳的 NativePanel 与 SchemaRenderer
// 画出来。用户操作以 cubby:native-action 回到这里，这里调后端后重新提交 blocks。
//
// 三条约束：
// - 本页在壳里是 display:none 的 iframe，页面内的 Toast / 弹窗用户看不见；提示与可重来的
//   二次确认用 banner / actions block，不可逆操作（清除 Token）用 confirm block，由壳的
//   NativePanel 画成面板内的模态层；
// - 不读宿主 DOM，也不读 parent 上的宿主对象；后端能力只走 Bridge.call；
// - 轮询只在本页进行：重复的 cubby:native-init 与反复调度都不会叠出第二个定时器，
//   iframe 被壳移除时（pagehide / beforeunload）停掉定时器。
//
// 版式：提交 blocks 时带 `layout: 'document'`，壳据此把正文收窄到 960px、组间放 24px。
// 页面结构是「状态行 → 指标 →（运行中或上次失败时）同步任务 →（有待补或上次补齐结果时）
// 信息待补 → 操作 →（有索引记录或校验在跑时）本地内容 → 账号 → 说明」；两个同步方向同权
// （accent，不设主按钮），刷新与重试是链接型第三级动作。
(function () {
  'use strict';

  // 长时间运行的旧服务进程 / 旧缓存页面可能没有 /shell/native-client.js。
  // 那种情况下 NativeExtension undefined，直接调用会在装载期抛错，面板永远停在
  // “正在加载…”。这里先向壳报一条 native-error，让用户看到可操作的原因。
  if (!window.NativeExtension || typeof window.NativeExtension.create !== 'function') {
    try {
      if (window.parent && window.parent !== window) {
        window.parent.postMessage({
          type: 'cubby:native-error',
          error: 'Pixiv 同步逻辑页缺少 /shell/native-client.js，请重启格子铺后再打开本面板。',
        }, window.location.origin);
      }
    } catch (e) {
      /* 没有可用的壳接收方：保持静默，避免二次异常 */
    }
    return;
  }

  const STATUS_IDLE_MS = 8000;
  const STATUS_RUNNING_MS = 1500;
  const STATUS_COOLDOWN_MS = 1000;
  const ACTIVE_STATES = { queued: true, running: true };
  const TASK_STATES = {
    queued: '排队中',
    running: '同步中',
    done: '完成',
    failed: '失败',
    cancelled: '已取消',
    paused: '已暂停（可重新同步续跑）',
  };
  const TASK_KINDS = {
    following: '同步关注作品',
    bookmarks: '同步收藏作品',
  };
  const MISSING_FIELDS = {
    title: '标题',
    user_name: '作者',
    tags: '标签',
  };
  const GIF_DIRECTIONS = {
    to_webp: '转 WebP',
    to_gif: '回退 GIF',
  };
  const UNKNOWN_REASONS = {
    source_lost_author_unknown: '来源 404 且作者无法确认',
  };
  /** 文档式版：壳把正文收窄到 960px 居中，组间 24px。 */
  const state = {
    view: 'main',           // main / oauth
    initialized: false,
    disposed: false,
    status: null,
    statusError: '',
    tokenConfigured: false,
    notice: null,           // {tone, text}：操作结果，走 Toast，不进 blocks
    // 是否观察到本地校验任务（library.task）在跑：被动同步也会让 library.busy 为真，
    // 只在任务本身跑过之后才在收尾时补「校验完成」提示，不把被动同步当成校验。
    libraryVerifyPending: false,
    pending: null,          // {text, confirm, cancel}：可重来的 inline 二次确认
    confirm: null,          // {title, text, confirm, cancel}：不可逆操作的阻断确认
    // 单张行草稿：change 动作只写这里，不触发 render、不进 signature；提交成功清空、
    // 失败保留。blocks 里的字段值每次渲染都从这里取。
    manual: { target: '', overwrite: false },
    oauth: { url: '', code: '' },
    // 进行中的动作计数：放行的取消动作结束时不会把别处正在进行的动作一起放行。
    submitting: 0,
  };

  let pollTimer = null;
  let client = null;
  let freshness = null;
  let lastSignature = '';
  /** 已经作为 Toast 发出去的通知键，避免同一条结果反复弹。 */
  let sentNotice = '';

  // ---------- 与壳的通道 ----------

  function render() {
    if (!client) return;
    lastSignature = signature();
    const options = { layout: 'document' };
    // 操作结果走一次性 Toast：不进 blocks、不占版面，也不会被下一次轮询覆盖成残留文案。
    const notice = state.notice;
    if (notice && notice.text && notice.tone !== 'danger') {
      // 成功与中性结果走一次性 Toast：不占版面，也不会被下一次轮询覆盖成残留文案。
      const key = (notice.tone || 'default') + ':' + notice.text;
      if (key !== sentNotice) {
        sentNotice = key;
        options.toast = { text: notice.text, tone: notice.tone || 'default' };
      }
    } else {
      // 失败不走 Toast（会自己消失），改为常驻 banner；这里清空去重键。
      sentNotice = '';
    }
    client.render(buildBlocks(), buildToolbar(), options);
  }

  function errText(error) {
    if (error && error.message) return String(error.message);
    return String(error == null ? '' : error);
  }

  function num(value) {
    const parsed = Number(value);
    return Number.isFinite(parsed) ? parsed : 0;
  }

  /** 计数展示：上万的作品数不加分隔符会很难扫读。 */
  function fmt(value) {
    const parsed = num(value);
    try {
      return parsed.toLocaleString('zh-CN');
    } catch (e) {
      return String(parsed);
    }
  }

  function clock(seconds) {
    const total = Math.max(0, Math.floor(num(seconds)));
    const minutes = String(Math.floor(total / 60)).padStart(2, '0');
    return minutes + ':' + String(total % 60).padStart(2, '0');
  }

  function timeText(epochSeconds) {
    if (!epochSeconds) return '';
    try {
      return new Date(num(epochSeconds) * 1000).toLocaleTimeString();
    } catch (e) {
      return '';
    }
  }

  function taskOf() {
    return state.status && state.status.task ? state.status.task : null;
  }

  function taskActive(task) {
    return !!task && ACTIVE_STATES[String(task.state)] === true;
  }

  /** 本地内容校验（含被动同步）是否在跑；与下面各任务忙判据一起组成统一的禁用口径。 */
  function libraryBusy() {
    const library = (state.status && state.status.library) || null;
    return !!(library && library.busy);
  }

  function taskBusy() {
    const status = state.status || {};
    return state.submitting > 0 || !!status.running || taskActive(taskOf())
      || libraryBusy() || recheckBusy() || fillBusy() || gifBusy() || infoBusy();
  }

  function recheckBusy() {
    const recheck = (state.status && state.status.recheck) || null;
    return !!(recheck && recheck.busy);
  }

  function fillBusy() {
    const fill = (state.status && state.status.manual_fill) || null;
    return !!(fill && fill.busy);
  }

  function gifBusy() {
    const gif = (state.status && state.status.gif_batch) || null;
    return !!(gif && gif.busy);
  }

  function infoBusy() {
    const info = (state.status && state.status.info_fill) || null;
    return !!(info && info.busy);
  }

  function taskKindLabel(task) {
    return TASK_KINDS[String(task && task.kind)] || '同步任务';
  }

  function isMain() {
    return state.view === 'main';
  }

  // 主视图之外有表单（OAuth 授权码）：轮询期间不重发 blocks，否则
  // SchemaRenderer 会按新 blocks 重建表单值，用户正在输入的内容被清掉。
  // 单张行的草稿（state.manual）不在签名里：输入本身不触发重发，重发时字段值也取自草稿。
  function signature() {
    return JSON.stringify({
      view: state.view,
      status: state.status,
      statusError: state.statusError,
      tokenConfigured: state.tokenConfigured,
      notice: state.notice,
      pending: state.pending,
      confirm: state.confirm,
    });
  }

  // ---------- blocks ----------

  function text(id, value, tone) {
    return { type: 'text', id: id, text: value, tone: tone || 'muted' };
  }

  function collect() {
    const out = [];
    for (let i = 0; i < arguments.length; i += 1) {
      const item = arguments[i];
      if (!item) continue;
      if (Array.isArray(item)) out.push.apply(out, item);
      else out.push(item);
    }
    return out;
  }

  /** 一行概要：Token / 下载根 / 名单 / 上次同步，压在指标区之上。 */
  function metaText() {
    const status = state.status || {};
    const parts = [state.tokenConfigured ? '已连接' : '未配置 Token'];
    if (status.root_dir) parts.push('下载根 ' + status.root_dir);
    parts.push(
      '画师名单 ' + (num(status.selected_artists) > 0
        ? num(status.selected_artists) + ' 位'
        : '全部关注画师'),
    );
    const task = taskOf();
    if (task && !taskActive(task) && task.finished_at) {
      parts.push('上次同步 ' + timeText(task.finished_at));
    }
    return parts.join(' · ');
  }

  /**
   * 指标区：关注/收藏合并一格；手动来源按“可用/失效”拆两格。
   * 可用显示总数，hint 补完整/缺页；失效显示仅本地保留数。旧后端缺新字段时退回
   * 原来的 manual 一格，避免状态接口升级顺序造成空白。
   */
  function statsBlock() {
    const status = state.status || {};
    const failed = num(status.failed_skipped);
    const manualDone = status.manual_done == null
      ? num(status.other_done) : num(status.manual_done);
    const manualTotal = status.manual_total == null
      ? manualDone : num(status.manual_total);
    const manualIncomplete = status.manual_incomplete == null
      ? Math.max(0, manualTotal - manualDone) : num(status.manual_incomplete);
    const metrics = [
      { label: '已下载', value: fmt(status.downloaded_total), hint: '张' },
      {
        label: '关注/收藏待下',
        value: fmt(status.pending_following) + '/' + fmt(status.pending_bookmarks),
        hint: '共 ' + fmt(status.following_total) + '/' + fmt(status.bookmarks_total),
      },
    ];
    if (status.manual_available_total == null) {
      if (manualTotal > 0 || manualDone > 0) {
        metrics.push({
          label: 'manual',
          value: fmt(manualDone),
          hint: manualIncomplete > 0
            ? '共 ' + fmt(manualTotal) + ' · 缺页 ' + fmt(manualIncomplete)
            : '共 ' + fmt(manualTotal),
        });
      }
    } else {
      const availableTotal = num(status.manual_available_total);
      const availableDone = num(status.manual_available_done);
      const availableIncomplete = status.manual_available_incomplete == null
        ? Math.max(0, availableTotal - availableDone)
        : num(status.manual_available_incomplete);
      const lost = num(status.manual_lost_total);
      if (availableTotal > 0) {
        metrics.push({
          label: '来源可用',
          value: fmt(availableTotal),
          hint: '完整 ' + fmt(availableDone) + ' · 缺页 ' + fmt(availableIncomplete),
        });
      }
      if (lost > 0) {
        metrics.push({ label: '仅本地', value: fmt(lost), hint: '标签不可得' });
      }
    }
    if (failed > 0) {
      metrics.push({ label: '失败跳过', value: fmt(failed), hint: '可重试', tone: 'danger' });
    }
    return { type: 'stats', id: 'status-stats', metrics: metrics };
  }

  /** 限流冷却与状态读取失败：横幅比正文里的红字更容易被看到。 */
  function alertBlocks() {
    const out = [];
    const cooldown = num((state.status || {}).rate_limit_cooldown);
    if (cooldown > 0) {
      out.push({
        type: 'banner',
        id: 'cooldown',
        tone: 'warning',
        icon: 'icon:triangle-alert',
        text: 'Pixiv 限流冷却约 ' + clock(cooldown) + '，建议冷却结束后再同步。',
      });
    }
    if (state.statusError && state.status) {
      out.push({
        type: 'banner',
        id: 'status-warning',
        tone: 'danger',
        icon: 'icon:triangle-alert',
        text: '状态刷新失败：' + state.statusError,
      });
    }
    return out;
  }

  /** 任务区：没有任务、或上次任务正常结束时整块不出现（结束时间在状态行里）。 */
  function taskSection() {
    const task = taskOf();
    if (!task) return null;
    const failed = String(task.state) === 'failed' || !!task.error;
    // 空闲页只有「状态行 + 指标 + 操作 + 账号」四块；失败是唯一需要占一块的终态，
    // 否则用户看不到错误原因。其余终态（完成/取消/暂停）一行放在状态行里。
    if (!taskActive(task) && !failed) return null;
    const label = TASK_STATES[String(task.state)] || String(task.state || '未知状态');
    const blocks = [];
    if (taskActive(task)) {
      const total = num(task.total);
      const done = num(task.done);
      // 阶段文案来自后端 current（"正在登录 Pixiv…" / "已扫描画师 12/30 位" / …）。
      // 没有阶段文案时才用启动兜底，并把已用时间带上：长任务最怕"只有一个准备中"。
      const phase = String(task.current || '').trim() || '正在启动…';
      const elapsed = num(task.started_at) > 0
        ? Math.max(0, Date.now() / 1000 - num(task.started_at))
        : 0;
      const parts = [phase, '已用 ' + clock(elapsed)];
      if (total > 0 || done > 0) {
        parts.push('作品 ' + fmt(done) + '/' + fmt(total)
          + ' · 下载 ' + fmt(task.downloaded)
          + ' · 跳过 ' + fmt(task.skipped)
          + ' · 失败 ' + fmt(task.failed));
      }
      blocks.push({
        type: 'progress',
        id: 'task-progress',
        value: done,
        total: total,
        // 扫名单阶段后端还没有总数：这时是“进行中”而不是 0%
        indeterminate: total <= 0,
        text: taskKindLabel(task) + ' · ' + label,
        detail: parts.join(' · '),
        cancel: { id: 'cancel-task', label: '取消任务', variant: 'link' },
      });
      return { type: 'section', id: 'task-section', title: '同步任务', blocks: blocks };
    }
    const summary = taskKindLabel(task) + ' · ' + label
      + ' · 作品 ' + fmt(task.done) + '/' + fmt(task.total)
      + '，下载 ' + fmt(task.downloaded)
      + '，跳过 ' + fmt(task.skipped)
      + '，失败 ' + fmt(task.failed);
    blocks.push(text('task-summary', summary, failed ? 'danger' : 'muted'));
    if (task.error) {
      blocks.push({
        type: 'banner',
        id: 'task-error',
        tone: 'danger',
        icon: 'icon:triangle-alert',
        text: '错误：' + task.error,
      });
    }
    return { type: 'section', id: 'task-section', title: '同步任务', blocks: blocks };
  }

  function gifDirectionLabel(direction) {
    return GIF_DIRECTIONS[String(direction || '')] || 'GIF 处理';
  }

  /**
   * 后台任务终态的可见性：失败（`success === false` / `state === 'failed'` / 带 `errors`）
   * 与取消要留在页面上，不能只靠一次性 Toast。运行中的任务 `success` 也是 false，
   * 所以只在任务不再运行时调用。
   */
  function taskOutcomeBlocks(task, idPrefix, label) {
    if (!task) return [];
    const stateName = String(task.state || '');
    if (stateName === 'queued' || stateName === 'running') return [];
    const errors = (Array.isArray(task.errors) ? task.errors : [])
      .map(item => String(item == null ? '' : item))
      .filter(Boolean);
    const totalErrors = Math.max(num(task.error_count), errors.length);
    // 只看 state：BackgroundTask 的 cancelled 是 stop 事件标志，任务正常结束之后才请求
    // 取消也会把它置真，不能据此把已完成的任务标成「已停止」。
    if (stateName === 'cancelled') {
      return [text(
        idPrefix + '-cancelled',
        label + '已停止' + (totalErrors ? '，记录了 ' + fmt(totalErrors) + ' 条错误' : ''),
        'muted',
      )];
    }
    const shown = errors.slice(0, 3).join('；') + (totalErrors > 3 ? '；等 ' + fmt(totalErrors) + ' 条' : '');
    if (task.success === false || stateName === 'failed') {
      return [{
        type: 'banner',
        id: idPrefix + '-failed',
        tone: 'danger',
        icon: 'icon:triangle-alert',
        text: label + '失败：' + (shown || '未返回错误详情'),
      }];
    }
    if (errors.length) {
      return [text(idPrefix + '-errors', label + '记录了错误：' + shown, 'danger')];
    }
    return [];
  }

  /** GIF 批量转换/回退的进度、上次摘要与结构化失败明细。 */
  function gifBlocks() {
    const gif = (state.status && state.status.gif_batch) || null;
    if (!gif) return [];
    const out = [];
    if (gif.busy && gif.task) {
      const task = gif.task;
      const total = num(task.total);
      const processed = num(task.processed);
      // 单条重试（retry_one）的任务 kind 与批量相同，只有 extra.mode 能区分。
      const extra = (task.extra && typeof task.extra === 'object') ? task.extra : {};
      const mode = String(extra.mode || '');
      const kind = String(task.kind || '');
      const retryOne = mode === 'retry_one';
      const retry = retryOne || mode === 'retry_all' || kind.includes('retry');
      const toGif = String(extra.direction || '') === 'to_gif' || kind.endsWith('to_gif');
      const progressText = retryOne ? '重试单条 GIF'
        : (retry ? '重试 GIF 失败项' : (toGif ? '回退原 GIF' : '全部转 WebP'));
      out.push({
        type: 'progress',
        id: 'gif-progress',
        value: processed,
        total: total,
        indeterminate: total <= 0,
        text: progressText,
        detail: [String(task.current || '处理中'), '页 ' + fmt(processed) + '/' + fmt(total)].join(' · '),
        cancel: { id: 'cancel-gif-batch', label: '停止 GIF 任务', variant: 'link' },
      });
    } else if (gif.last_report) {
      const report = gif.last_report;
      const mode = String(report.mode || 'all');
      let prefix = '上次 GIF 转 WebP';
      if (mode === 'retry_all') prefix = '上次重试 GIF 失败项';
      else if (mode === 'retry_one') prefix = '上次重试单条 GIF';
      else if (String(report.direction || '') === 'to_gif') prefix = '上次回退原 GIF';
      const parts = [prefix + '：完成 ' + fmt(report.completed) + ' / 目标 ' + fmt(report.targets)];
      if (num(report.failed)) parts.push('失败 ' + fmt(report.failed));
      if (num(report.skipped)) parts.push('跳过 ' + fmt(report.skipped));
      out.push(text('gif-summary', parts.join(' · ')));
    }
    if (!gif.busy) out.push(...taskOutcomeBlocks(gif.task, 'gif-task', 'GIF 批量'));
    const failures = Array.isArray(gif.failures) ? gif.failures : [];
    if (failures.length) {
      const locked = taskBusy() || !state.tokenConfigured;
      out.push({
        type: 'list',
        id: 'gif-failures',
        items: failures.map(failure => ({
          title: '作品 ' + failure.id + ' · 第 ' + (num(failure.page) + 1) + ' 页',
          sub: String(failure.reason || '未知错误'),
          meta: gifDirectionLabel(failure.direction) + (failure.url ? ' · ' + failure.url : ''),
          actions: [{
            id: 'gif-retry-one',
            label: '重试',
            size: 'sm',
            disabled: locked,
            payload: { id: failure.id, page: failure.page, direction: failure.direction },
          }],
        })),
      });
      out.push({
        type: 'actions',
        id: 'gif-failure-actions',
        actions: [{
          id: 'gif-retry-failed',
          label: '重试失败项（' + fmt(failures.length) + '）',
          size: 'sm',
          disabled: locked,
        }],
      });
    }
    return out;
  }

  /** 补齐缺页的后台进度、上次结果与结构化失败明细。 */
  function fillBlocks() {
    const fill = (state.status && state.status.manual_fill) || null;
    if (!fill) return [];
    const out = [];
    if (fill.busy && fill.task) {
      const task = fill.task;
      const total = num(task.total);
      const processed = num(task.processed);
      out.push({
        type: 'progress',
        id: 'fill-progress',
        value: processed,
        total: total,
        indeterminate: total <= 0,
        text: '补齐缺页',
        detail: [String(task.current || '准备补齐…'), '作品 ' + fmt(processed) + '/' + fmt(total)].join(' · '),
        cancel: { id: 'cancel-manual-fill', label: '停止补齐', variant: 'link' },
      });
    } else if (fill.last_report) {
      const report = fill.last_report;
      const parts = ['上次补齐缺页：补齐 ' + fmt(report.completed) + ' / 目标 ' + fmt(report.targets)];
      if (num(report.errors)) parts.push('失败 ' + fmt(report.errors));
      if (report.remaining != null) parts.push('剩余 ' + fmt(report.remaining));
      out.push(text('fill-summary', parts.join(' · ')));
    }
    if (!fill.busy) out.push(...taskOutcomeBlocks(fill.task, 'fill-task', '补齐缺页'));
    const failures = Array.isArray(fill.failures) ? fill.failures : [];
    if (failures.length) {
      const locked = taskBusy() || !state.tokenConfigured;
      out.push({
        type: 'list',
        id: 'fill-failures',
        items: failures.map(failure => ({
          title: '作品 ' + failure.id,
          sub: String(failure.reason || '未知错误'),
          actions: [{
            id: 'fill-retry-one',
            label: '重试',
            size: 'sm',
            disabled: locked,
            payload: { id: failure.id },
          }],
        })),
      });
      out.push({
        type: 'actions',
        id: 'fill-failure-actions',
        actions: [{
          id: 'fill-retry-failed',
          label: '重试失败项（' + fmt(failures.length) + '）',
          size: 'sm',
          disabled: locked,
        }],
      });
    }
    return out;
  }

  function missingText(missing) {
    const list = Array.isArray(missing) ? missing : [];
    const labels = list.map(key => MISSING_FIELDS[String(key)] || String(key));
    return labels.length ? labels.join('、') : '无';
  }

  function unknownReason(reason) {
    const value = String(reason || '').trim();
    if (!value) return '来源不可确认';
    return UNKNOWN_REASONS[value] || value;
  }

  function infoFillSummary(report) {
    if (!report) return '';
    const parts = ['上次补齐元数据：目标 ' + fmt(report.targets)];
    if (num(report.filled)) parts.push('补齐 ' + fmt(report.filled));
    if (num(report.lost)) parts.push('转仅本地 ' + fmt(report.lost));
    if (num(report.incomplete)) parts.push('仍缺字段 ' + fmt(report.incomplete));
    if (num(report.errors)) parts.push('失败 ' + fmt(report.errors));
    if (report.remaining != null) parts.push('剩余 ' + fmt(report.remaining));
    return parts.join('，');
  }

  /** 信息待补：元数据缺字段的作品与 unknown 条目统一展示、单条或批量处理。 */
  function infoPendingBlock() {
    const status = state.status || {};
    const pending = status.metadata_pending || { count: 0, items: [] };
    const unknown = status.unknown_works || { count: 0, items: [] };
    const pendingItems = Array.isArray(pending.items) ? pending.items : [];
    const unknownItems = Array.isArray(unknown.items) ? unknown.items : [];
    const pendingCount = num(pending.count);
    const unknownCount = num(unknown.count);
    // 列表在后端截断到前 100 条：count 大于已返回条目，或后端给了 truncated 标记。
    const pendingTruncated = pending.truncated === true || pendingCount > pendingItems.length;
    const unknownTruncated = unknown.truncated === true || unknownCount > unknownItems.length;
    const info = status.info_fill || null;
    const infoOutcome = (info && !info.busy)
      ? taskOutcomeBlocks(info.task, 'info-task', '补齐元数据') : [];
    const lastReport = info && info.last_report ? infoFillSummary(info.last_report) : '';
    if (!pendingCount && !unknownCount && !(info && info.busy) && !lastReport
        && !infoOutcome.length) return null;
    const locked = taskBusy() || !state.tokenConfigured;
    const blocks = [];
    const parts = [];
    if (pendingCount) parts.push('元数据待补 ' + fmt(pendingCount) + ' 条');
    if (unknownCount) parts.push('来源未知 ' + fmt(unknownCount) + ' 条');
    if (parts.length) blocks.push(text('info-pending-meta', parts.join(' · ')));
    if (pendingCount) {
      blocks.push({
        type: 'list',
        id: 'metadata-pending',
        items: pendingItems.map(item => ({
          title: '作品 ' + item.id + ' · ' + (String(item.title || '').trim() || '无标题'),
          sub: '缺失：' + missingText(item.missing),
          meta: String(item.user_name || '').trim() || '作者未知',
          actions: [{
            id: 'fill-metadata-one',
            label: '补齐',
            size: 'sm',
            disabled: locked,
            payload: { id: item.id },
          }],
        })),
      });
      blocks.push({
        type: 'actions',
        id: 'metadata-actions',
        actions: [{
          id: 'fill-metadata-all',
          label: '全部补齐（' + fmt(pendingCount) + '）',
          size: 'sm',
          disabled: locked,
        }],
      });
      if (pendingTruncated) {
        blocks.push(text(
          'metadata-pending-truncated',
          '仅显示前 ' + fmt(pendingItems.length) + ' 条，另有 '
            + fmt(Math.max(0, pendingCount - pendingItems.length)) + ' 条未显示',
        ));
      }
    }
    if (unknownCount) {
      blocks.push({
        type: 'list',
        id: 'unknown-works',
        items: unknownItems.map(item => ({
          title: '作品 ' + item.id,
          sub: unknownReason(item.reason)
            + (num(item.detected_at) > 0 ? ' · 发现于 ' + timeText(item.detected_at) : ''),
          meta: '来源未知',
          actions: [{
            id: 'unknown-to-local',
            label: '记为仅本地',
            size: 'sm',
            disabled: locked,
            payload: { id: item.id },
          }],
        })),
      });
      if (unknownTruncated) {
        blocks.push(text(
          'unknown-truncated',
          '仅显示前 ' + fmt(unknownItems.length) + ' 条，另有 '
            + fmt(Math.max(0, unknownCount - unknownItems.length)) + ' 条未显示',
        ));
      }
    }
    if (info && info.busy && info.task) {
      const task = info.task;
      const total = num(task.total);
      const processed = num(task.processed);
      blocks.push({
        type: 'progress',
        id: 'info-fill-progress',
        value: processed,
        total: total,
        indeterminate: total <= 0,
        text: '补齐元数据',
        detail: [
          String(task.current || '准备查询…'),
          '已处理 ' + fmt(processed) + '/' + fmt(total),
        ].join(' · '),
        cancel: { id: 'cancel-metadata-fill', label: '停止补齐', variant: 'link' },
      });
    }
    blocks.push(...infoOutcome);
    if (lastReport) blocks.push(text('info-fill-summary', lastReport));
    return { type: 'section', id: 'info-pending-section', title: '信息待补', blocks: blocks };
  }

  /** 来源重校验的进度与上次摘要；按钮已移到操作区维护行。 */
  function recheckBlocks() {
    const recheck = (state.status && state.status.recheck) || null;
    if (recheck && recheck.busy && recheck.task) {
      const task = recheck.task;
      const total = num(task.total);
      const processed = num(task.processed);
      return [{
        type: 'progress',
        id: 'recheck-progress',
        value: processed,
        total: total,
        indeterminate: total <= 0,
        text: '重校验来源',
        detail: [
          String(task.current || '扫描中'),
          '目标 ' + fmt(total),
          '已处理 ' + fmt(processed),
        ].join(' · '),
        cancel: { id: 'cancel-recheck', label: '取消重校验', variant: 'link' },
      }];
    }
    if (recheck && recheck.last_report) {
      return [text('recheck-summary', recheckSummary(recheck.last_report))];
    }
    return [];
  }

  function actionsSection() {
    // 同步、本地校验、补齐缺页、来源重校验、GIF 批量与信息补齐共用一个忙判据。
    const busy = taskBusy();
    // 没有 Token 时同步/刷新/重试都会在后台线程里认证失败，按钮直接禁用，
    // 把入口收窄到「获取 Token」与顶栏设置。
    const locked = busy || !state.tokenConfigured;
    const main = [
      // 两个方向同权：都用 accent（强调非实心），不制造“主/次”的暗示。
      { id: 'sync-following', label: '同步关注作品', icon: 'icon:download', variant: 'accent', disabled: locked },
      { id: 'sync-bookmarks', label: '同步收藏作品', icon: 'icon:heart', variant: 'accent', disabled: locked },
    ];
    const secondary = [];
    if (num((state.status || {}).failed_skipped) > 0) {
      secondary.push({
        id: 'retry-failed',
        label: '重试失败作品（' + fmt((state.status || {}).failed_skipped) + '）',
        variant: 'link',
        disabled: locked,
      });
    }
    const blocks = [{ type: 'actions', id: 'main-actions', actions: main }];
    if (secondary.length) blocks.push({ type: 'actions', id: 'secondary-actions', actions: secondary });
    blocks.push(manualRow());
    blocks.push(gifRow());
    const incomplete = num((state.status || {}).manual_available_incomplete);
    const maintenance = [];
    if (incomplete > 0) {
      maintenance.push({
        id: 'fill-missing',
        label: '补齐缺页（' + fmt(incomplete) + '）',
        size: 'sm',
        disabled: locked,
      });
    }
    maintenance.push(
      { id: 'rebuild-all', label: '全量重建', size: 'sm', disabled: locked },
      { id: 'verify-library', label: '校验本地内容', size: 'sm', disabled: busy },
      { id: 'recheck-sources', label: '重校验来源', size: 'sm', disabled: locked },
    );
    blocks.push({
      type: 'row',
      id: 'maintenance-row',
      label: '维护',
      blocks: [{ type: 'actions', id: 'maintenance-actions', actions: maintenance }],
    });
    blocks.push(...gifBlocks(), ...fillBlocks(), ...recheckBlocks());
    return {
      type: 'section',
      id: 'actions-section',
      title: '操作',
      blocks: blocks,
    };
  }

  /** GIF 行：开关（即时保存）+ 全部转 WebP；右侧 actions 负责回退原 GIF。 */
  function gifRow() {
    const status = state.status || {};
    const busy = taskBusy();
    const locked = busy || !state.tokenConfigured;
    return {
      type: 'row',
      id: 'gif-row',
      label: 'GIF',
      blocks: [
        {
          type: 'form',
          id: 'gif-form',
          layout: 'inline',
          fields: [{
            key: 'gif_webp',
            label: '下载时 GIF 默认转 WebP',
            type: 'switch',
            value: !!status.gif_to_webp,
            disabled: busy,
            change: { id: 'gif-default-change' },
          }],
          submit: { id: 'gif-all-webp', label: '全部转 WebP', size: 'sm', disabled: locked },
        },
        {
          type: 'actions',
          id: 'gif-actions',
          actions: [{ id: 'gif-restore', label: '回退原 GIF', size: 'sm', disabled: locked }],
        },
      ],
    };
  }

  /** 单张作品：操作区内的一行紧凑表单，外层统一用 row 提供标签。 */
  function manualRow() {
    return {
      type: 'row',
      id: 'manual-row',
      label: '单张',
      blocks: [manualInlineForm()],
    };
  }

  function manualInlineForm() {
    const busy = taskBusy();
    return {
      type: 'form',
      id: 'manual-form',
      layout: 'inline',
      fields: [
        {
          key: 'work',
          label: '',
          type: 'text',
          value: state.manual.target,
          placeholder: '作品 ID / 链接',
          // 输入时把草稿交给逻辑页（只更新 state.manual，不重发 blocks）：轮询重绘时
          // 字段值仍取自草稿，输入不会被清掉。
          change: { id: 'manual-draft' },
        },
        {
          key: 'overwrite',
          label: '覆盖已有',
          type: 'switch',
          value: state.manual.overwrite,
          change: { id: 'manual-draft' },
        },
      ],
      submit: {
        id: 'single-download',
        label: '下载',
        size: 'sm',
        disabled: busy || !state.tokenConfigured,
      },
    };
  }

  function accountSection() {
    const status = state.status || {};
    const parts = ['Token 已配置'];
    const cooldown = num(status.rate_limit_cooldown);
    parts.push(cooldown > 0 ? '请求限速 冷却 ' + clock(cooldown) : '请求限速 正常');
    const library = status.library || null;
    if (library && num(library.entries) > 0) {
      parts.push('本地索引 ' + fmt(library.entries) + ' 项');
    }
    // 同步、校验、重校验或补齐缺页在跑时，清除 Token 也禁用。
    const busy = taskBusy();
    return {
      type: 'section',
      id: 'account-section',
      title: '账号',
      blocks: [
        text('account-status', parts.join(' · ')),
        {
          type: 'actions',
          id: 'account-actions',
          actions: [
            { id: 'logout', label: '清除 Token', variant: 'danger', size: 'sm', disabled: busy },
          ],
        },
      ],
    };
  }

  function recheckSummary(report) {
    if (!report) return '';
    const parts = ['上次重校验：目标 ' + fmt(report.targets)];
    if (num(report.imported)) parts.push('补来源 ' + fmt(report.imported));
    if (num(report.incomplete)) parts.push('缺页 ' + fmt(report.incomplete));
    if (num(report.local_confirmed)) parts.push('本地确认 ' + fmt(report.local_confirmed));
    if (num(report.unavailable)) parts.push('不可下载 ' + fmt(report.unavailable));
    if (num(report.unknown)) parts.push('未知 ' + fmt(report.unknown));
    if (num(report.old_ugoira)) parts.push('旧动图重新入队 ' + fmt(report.old_ugoira));
    if (num(report.errors)) parts.push('失败 ' + fmt(report.errors));
    return parts.join('，');
  }

  function mainBlocks() {
    const meta = text('status-meta', metaText());
    // 一行状态 + 语义色圆点：已连接是绿色，未配置是红色（后面还有空态兜底）。
    meta.dot = state.tokenConfigured ? 'success' : 'danger';
    const blocks = collect(
      failureBanner(),
      pendingBlock(),
      confirmBlock(),
      meta,
    );

    if (!state.tokenConfigured) {
      blocks.push({
        type: 'empty',
        id: 'no-token',
        icon: 'icon:key-round',
        text: '尚未配置 Pixiv Refresh Token',
        hint: '没有 Token 无法同步。用「获取 Token」走内置 OAuth 登录，或在设置里粘贴 refresh_token。',
        submit: { id: 'oauth-start', label: '获取 Token' },
      });
      return blocks;
    }

    return blocks.concat(collect(
      alertBlocks(),
      statsBlock(),
      taskSection(),
      infoPendingBlock(),
      actionsSection(),
      librarySection(),
      accountSection(),
      text(
        'hint',
        '下载的画作会出现在「图片相册」中，重复作品按 Pixiv 作品 ID 自动跳过；'
          + '下载目录、Token 与并发数在设置里修改。',
      ),
    ));
  }

  /**
   * 失败提示：常驻横幅 + 「知道了」关闭。
   *
   * 判据与成功相反——成功可以瞬时（Toast），失败必须留在原地让用户看到并处理，
   * 不能像 Toast 那样 2 秒多就消失。
   */
  function failureBanner() {
    if (!state.notice || state.notice.tone !== 'danger') return null;
    return {
      type: 'banner',
      id: 'notice-alert',
      tone: 'danger',
      icon: 'icon:triangle-alert',
      text: state.notice.text,
      action: { id: 'notice-dismiss', label: '知道了', variant: 'link' },
    };
  }

  /** 可重来的二次确认：就地横幅 + 两个按钮，不打断页面。 */
  function pendingBlock() {
    if (!state.pending) return null;
    return [
      { type: 'banner', id: 'pending-banner', tone: 'warning', icon: 'icon:triangle-alert', text: state.pending.text },
      { type: 'actions', id: 'pending-actions', actions: [state.pending.confirm, state.pending.cancel] },
    ];
  }

  /**
   * 不可逆操作的阻断确认：块交给壳的 NativePanel 画成模态层。
   * 只用于「清除 Token」这类破坏用户凭据的操作；派生数据的清除仍走 pendingBlock。
   */
  function confirmBlock() {
    if (!state.confirm) return null;
    return {
      type: 'confirm',
      id: 'confirm-dialog',
      tone: 'danger',
      title: state.confirm.title,
      text: state.confirm.text,
      confirm: state.confirm.confirm,
      cancel: state.confirm.cancel,
    };
  }

  function oauthBlocks() {
    const blocks = [{
      type: 'banner',
      id: 'oauth-warning',
      tone: 'danger',
      icon: 'icon:triangle-alert',
      text: '下面步骤中不要重新点「获取 Token」，否则验证码会失效，需要重来。',
    }];
    if (state.oauth.url) {
      blocks.push({
        type: 'code',
        id: 'oauth-url',
        language: '登录地址',
        text: state.oauth.url,
        copyable: true,
        wrap: true,
      });
    } else {
      blocks.push(text('oauth-no-url', '还没有登录地址：点顶栏「重新获取登录地址」生成。'));
    }
    blocks.push({
      type: 'section',
      id: 'oauth-steps',
      title: '登录步骤',
      blocks: [
        text(
          'oauth-step-1',
          '1. 浏览器通常会自动打开 Pixiv 登录页；若没有，把上面的地址粘贴到已登录的浏览器新标签页回车。',
        ),
        text(
          'oauth-step-2',
          '2. 登录后页面会跳转或报「协议未知，无法导航」。按 F12 打开 Console，'
            + '从报错或 Network 里找到 callback?...&code=XXXX，复制 code= 后面那串。',
        ),
        text('oauth-step-3', '3. 粘贴到下面并点「完成登录」；授权码几分钟内有效。'),
        {
          type: 'form',
          id: 'oauth-form',
          fields: [{
            key: 'code',
            label: '授权码 code',
            type: 'text',
            value: state.oauth.code,
            placeholder: '粘贴 code= 后面的字符串',
          }],
          submit: { id: 'oauth-finish', label: '完成登录' },
        },
      ],
    });
    return blocks;
  }

  function buildToolbar() {
    if (state.view === 'oauth') {
      return [
        { id: 'oauth-close', label: '返回', icon: 'icon:arrow-left' },
        {
          id: 'oauth-restart', label: '重新获取登录地址', icon: 'icon:key-round',
          disabled: state.submitting > 0,
        },
      ];
    }
    const busy = taskBusy();
    return [
      {
        id: 'refresh-status', label: '刷新状态', icon: 'icon:refresh-cw',
        disabled: state.submitting > 0,
      },
      { id: 'oauth-start', label: '获取 Token', icon: 'icon:key-round', disabled: busy },
      { id: 'open-config', label: '画师名单文件', icon: 'icon:folder-open', disabled: busy },
      { id: 'open-settings', label: '设置', icon: 'icon:settings', disabled: busy },
    ];
  }

  function buildBlocks() {
    // 失败横幅在每个视图都要能出现：OAuth 失败的提示不能因为换了视图就丢掉。
    if (state.view === 'oauth') return collect(failureBanner(), oauthBlocks());
    if (state.statusError && !state.status) {
      return collect(failureBanner(), [{
        type: 'empty',
        id: 'load-error',
        icon: 'icon:triangle-alert',
        text: '读取同步状态失败',
        hint: state.statusError + '。请确认「图片相册」已加载，然后重试。',
        submit: { id: 'reload', label: '重试' },
      }]);
    }
    if (!state.status) {
      return [{
        type: 'empty',
        id: 'loading',
        icon: 'icon:loader',
        text: '正在读取同步状态…',
        hint: '原生面板与插件后端通过本机接口通信。',
      }];
    }
    return mainBlocks();
  }

  // ---------- 数据 ----------

  async function loadStatus() {
    try {
      const result = await Bridge.call('get_status');
      if (result && typeof result === 'object') {
        state.status = result;
        state.tokenConfigured = !!result.token_configured;
        state.statusError = '';
        // 校验任务从"在跑"变成"不在跑"的这一刻补一条结果提示：进度块消失后，
        // 光看页面是看不出校验完成还是被停掉的。`library.busy` 也覆盖被动同步，
        // 所以只有观察到校验任务（library.task）本身在跑之后才结算，不把被动同步
        // 误报成校验完成。
        const library = result.library || null;
        const task = library && library.task ? library.task : null;
        const busy = !!(library && library.busy);
        const taskState = task ? String(task.state || '') : '';
        const taskRunning = taskState === 'queued' || taskState === 'running';
        if (taskRunning) state.libraryVerifyPending = true;
        if (state.libraryVerifyPending && !busy && task && !taskRunning) {
          state.notice = {
            tone: taskState === 'done' ? 'success' : 'muted',
            text: verifySummary(
              task,
              library && typeof library.entries === 'number' ? library.entries : null,
            ),
          };
          state.libraryVerifyPending = false;
        }
      } else {
        state.statusError = '后端返回的状态不是对象';
      }
    } catch (e) {
      state.statusError = errText(e);
    }
  }

  // ---------- 统一刷新（被动同步 / 校验） ----------
  //
  // 已下载记录是"本地图片树 → 作品集合"的派生数据，由共享刷新基建驱动。控件只渲染
  // 状态并读一次投影，**它自己不扫盘** —— 被动同步必须由持有句柄的本页发起：打开面板
  // 时一次，之后由 `onChange` 在报告有变化时重读状态。本页是隐藏的逻辑 iframe，
  // 所以控件挂在隐藏节点上（不占面板版面）。

  /** 挂载刷新控件；`/shell/freshness.js` 缺失时静默跳过，不影响其余动作。 */
  function mountFreshness() {
    if (typeof window.Freshness === 'undefined' || !window.Freshness
        || typeof window.Freshness.mount !== 'function') return;
    let host = document.getElementById('pixiv-freshness');
    if (!host) {
      host = document.createElement('div');
      host.id = 'pixiv-freshness';
      host.hidden = true;
      document.body.appendChild(host);
    }
    try {
      freshness = window.Freshness.mount({
        plugin: 'pixiv-sync',
        container: host,
        unit: '张',
        // 被动同步/校验发现本地内容变化：索引条目数与待更新标记都在 get_status.library 里。
        onChange: function () { void reloadAfterSync(); },
      });
    } catch (e) {
      freshness = null;   // 控件不可用不影响面板其余部分
    }
  }

  /** 被动同步一次（去抖与单飞在控件与壳侧引擎里）。 */
  function syncFreshness() {
    if (freshness && typeof freshness.autoSync === 'function') {
      freshness.autoSync('');
    }
  }

  /** 报告有变化时重读本地内容：只更新状态，不重建 OAuth 表单里正在输入的值。 */
  async function reloadAfterSync() {
    if (state.disposed) return;
    await loadStatus();
    if (state.disposed) return;
    if (isMain() && signature() !== lastSignature) render();
  }

  // ---------- 轮询 ----------

  function stopPoll() {
    if (pollTimer) {
      clearTimeout(pollTimer);
      pollTimer = null;
    }
  }

  function schedulePoll(delay) {
    if (state.disposed || pollTimer) return;
    const wait = Number.isFinite(delay) && delay >= 0 ? delay : STATUS_IDLE_MS;
    pollTimer = setTimeout(tick, wait);
  }

  function restartPoll(delay) {
    stopPoll();
    schedulePoll(delay);
  }

  function nextDelay() {
    if (taskActive(taskOf())) return STATUS_RUNNING_MS;
    // 本地校验在跑时也要快轮询：它的进度是逐目录推进的，8s 一次会像卡住。
    if (state.status && state.status.library && state.status.library.busy) {
      return STATUS_RUNNING_MS;
    }
    if (recheckBusy()) return STATUS_RUNNING_MS;
    if (fillBusy()) return STATUS_RUNNING_MS;
    if (gifBusy()) return STATUS_RUNNING_MS;
    if (infoBusy()) return STATUS_RUNNING_MS;
    if (num(state.status && state.status.rate_limit_cooldown) > 0) return STATUS_COOLDOWN_MS;
    return STATUS_IDLE_MS;
  }

  async function tick() {
    pollTimer = null;
    if (state.disposed) return;
    await loadStatus();
    if (state.disposed) return;
    if (isMain() && signature() !== lastSignature) render();
    schedulePoll(nextDelay());
  }

  function dispose() {
    state.disposed = true;
    stopPoll();
    // 控件在挂载时就开始轮询状态，文档销毁前把它停掉。
    if (freshness && typeof freshness.destroy === 'function') freshness.destroy();
    freshness = null;
  }

  async function init() {
    if (state.initialized) return;
    state.initialized = true;
    mountFreshness();
    await loadStatus();
    if (state.disposed) return;
    render();
    restartPoll(STATUS_RUNNING_MS);
    // 打开面板时做一次被动同步：外部改动（手动放进下载根、另一个窗口删了文件）
    // 只有走过一趟同步才会反映到「本地内容」的索引条目数与待更新标记上。
    syncFreshness();
  }

  // ---------- 动作 ----------

  async function startTask(method, label) {
    state.pending = null;
    try {
      const result = await Bridge.call(method);
      if (result && result.ok === false) {
        state.notice = { tone: 'danger', text: label + '启动失败：' + (result.error || '未知错误') };
      } else {
        state.notice = { tone: 'default', text: label + '已启动，进度会自动刷新' };
      }
    } catch (e) {
      state.notice = { tone: 'danger', text: label + '启动失败：' + errText(e) };
    }
    await loadStatus();
    restartPoll(STATUS_RUNNING_MS);
  }

  async function refreshNow() {
    // loadStatus 可能在"校验刚结束"时补一条结果提示；手动刷新不能把它清掉。
    const previous = state.notice;
    await loadStatus();
    if (state.statusError) {
      state.notice = { tone: 'danger', text: '状态刷新失败：' + state.statusError };
    } else if (state.notice === previous) {
      state.notice = null;
    }
    restartPoll(nextDelay());
  }

  async function cancelTask() {
    state.pending = null;
    // 乐观取消：点下去立刻就是"已取消"，不等后台线程。后端 `cancel_task` 会
    // 立刻把任务定稿为 cancelled，在途请求的结果随后被丢弃，所以两边看到的是
    // 同一个状态；这里先改本地状态是为了让按钮点击反馈不依赖一次网络往返。
    const task = taskOf();
    if (task) {
      task.state = 'cancelled';
      task.current = '';
      task.finished_at = task.finished_at || Date.now() / 1000;
    }
    state.notice = { tone: 'muted', text: '已取消' };
    render();
    try {
      const result = await Bridge.call('cancel_task');
      if (result && result.ok === false) {
        state.notice = { tone: 'danger', text: '取消失败：' + (result.error || '未知错误') };
      }
    } catch (e) {
      state.notice = { tone: 'danger', text: '取消失败：' + errText(e) };
    }
    await loadStatus();
    restartPoll(nextDelay());
  }

  async function retryFailed() {
    state.pending = null;
    try {
      const result = await Bridge.call('retry_failed');
      if (result && result.ok === false) {
        state.notice = { tone: 'danger', text: '重试启动失败：' + (result.error || '未知错误') };
      } else {
        const kind = result && result.kind === 'bookmarks' ? '同步收藏作品' : '同步关注作品';
        state.notice = {
          tone: 'default',
          text: '已清除 ' + num(result && result.cleared) + ' 条失败跳过记录，并按「' + kind + '」重新同步',
        };
      }
    } catch (e) {
      state.notice = { tone: 'danger', text: '重试启动失败：' + errText(e) };
    }
    await loadStatus();
    restartPoll(STATUS_RUNNING_MS);
  }

  async function startOauth() {
    state.pending = null;
    state.view = 'oauth';
    state.oauth.code = '';
    try {
      const result = await Bridge.call('start_oauth');
      if (result && result.ok === false) {
        state.oauth.url = '';
        state.notice = { tone: 'danger', text: '获取登录地址失败：' + (result.error || '未知错误') };
      } else {
        state.oauth.url = String((result && result.url) || '');
        state.notice = { tone: 'muted', text: '登录地址已生成，浏览器通常会自动打开' };
      }
    } catch (e) {
      state.oauth.url = '';
      state.notice = { tone: 'danger', text: '获取登录地址失败：' + errText(e) };
    }
  }

  async function finishOauth(payload) {
    const values = (payload && payload.values) || {};
    const code = String(values.code == null ? '' : values.code).trim();
    state.oauth.code = code;
    if (!code) {
      state.notice = { tone: 'danger', text: '请先粘贴授权码 code' };
      return;
    }
    try {
      const result = await Bridge.call('finish_oauth', code);
      if (result && result.ok) {
        state.oauth.url = '';
        state.oauth.code = '';
        state.view = 'main';
        state.notice = {
          tone: 'default',
          text: 'Token 获取成功并已保存' + (result.user_id ? '（用户 ' + result.user_id + '）' : ''),
        };
        await loadStatus();
        restartPoll(STATUS_RUNNING_MS);
      } else {
        state.notice = { tone: 'danger', text: '获取失败：' + ((result && result.error) || '未知错误') };
      }
    } catch (e) {
      state.notice = { tone: 'danger', text: '获取失败：' + errText(e) };
    }
  }

  async function clearToken() {
    state.pending = null;
    // 确认块一被移除，壳的模态层就关闭（开关由 blocks 派生）。
    state.confirm = null;
    try {
      // 空字符串是后端约定的"清除凭据"；掩码原样回传才表示"不改动"。
      const result = await Bridge.call('save_settings', { refresh_token: '' });
      if (result && result.success === false) {
        state.notice = { tone: 'danger', text: '清除失败：' + (result.error || '未知错误') };
      } else {
        state.notice = { tone: 'success', text: '已清除保存的 Refresh Token' };
      }
    } catch (e) {
      state.notice = { tone: 'danger', text: '清除失败：' + errText(e) };
    }
    await loadStatus();
  }

  async function singleDownload(payload) {
    const values = (payload && payload.values) || {};
    const target = String(values.work == null ? '' : values.work).trim();
    const overwrite = !!values.overwrite;
    state.manual.target = target;
    state.manual.overwrite = overwrite;
    if (!target) {
      state.notice = { tone: 'danger', text: '请输入作品 ID 或 Pixiv 链接' };
      return;
    }
    try {
      // 单张下载同时可能写文件、去重记录与清单 done：有同步/校验在跑时由后端拒绝。
      // 注意 Bridge.call 的参数是位置参数；传对象会落到 target 形参上而无法解析。
      const result = await Bridge.call('download_work', target, overwrite);
      if (result && result.ok) {
        state.notice = {
          tone: 'success',
          text: result.message || ('作品 ' + target + ' 已下载'),
        };
        state.manual.target = '';
        state.manual.overwrite = false;
      } else {
        state.notice = {
          tone: 'danger',
          text: '单张下载失败：' + ((result && result.error) || '未知错误'),
        };
      }
    } catch (e) {
      state.notice = { tone: 'danger', text: '单张下载失败：' + errText(e) };
    }
    await loadStatus();
    restartPoll(nextDelay());
  }

  async function openConfig() {
    try {
      const result = await Bridge.call('open_config');
      if (result && result.ok === false) {
        state.notice = { tone: 'danger', text: result.error || '打开画师名单文件失败' };
      } else {
        state.notice = {
          tone: 'default',
          text: '已打开画师名单文件所在目录' + (result && result.file ? '：' + result.file : ''),
        };
      }
    } catch (e) {
      state.notice = { tone: 'danger', text: '打开画师名单文件失败：' + errText(e) };
    }
  }

  function askRetryFailed() {
    state.notice = null;
    state.pending = {
      text: '清除失败跳过记录并立即重新同步一次？同步会先刷新名单再下载新作。',
      confirm: { id: 'retry-failed-confirm', label: '清除并重试', variant: 'danger' },
      cancel: { id: 'pending-cancel', label: '取消' },
    };
  }

  function askRebuild() {
    state.notice = null;
    state.pending = {
      text: '全量重建会重新扫描全部关注画师并补齐/下载缺失作品（不删除本地文件）；'
        + '按每轮 150 次请求、轮间 90 秒运行，遇到限流会自动等冷却后继续，可能耗时较长。',
      confirm: { id: 'rebuild-start', label: '开始全量重建', variant: 'accent' },
      cancel: { id: 'pending-cancel', label: '取消' },
    };
  }

  /**
   * 本地内容：索引概要（条目数 / 上次校验 / 是否待更新）与校验进度。
   *
   * 校验是后台任务（几万个文件、几十秒量级），进度由 `get_status.library` 投影过来：
   * 目录数 processed/total + 当前目录。空闲时保留一行概要，否则点完「校验本地内容」
   * 结果只留在一次性 Toast 里，面板上看不出上次校验过什么、索引是否落后。
   */
  function librarySection() {
    const lib = (state.status && state.status.library) || null;
    if (!lib || lib.available === false) return null;
    const entries = num(lib.entries);
    const verifiedAt = num(lib.last_verify_at);
    if (!lib.busy && !entries && !verifiedAt) return null;
    // `library.busy` 同时覆盖被动同步与全量校验；只有后台校验任务才能真正取消。
    // 被动同步期间不能把进度条画成「校验本地内容」并给出无效的「停止校验」。
    const verifyTask = lib.task || null;
    const verifying = lib.busy && taskActive(verifyTask);

    const parts = [];
    if (entries > 0) parts.push('已索引 ' + fmt(entries) + ' 项');
    parts.push(verifiedAt > 0 ? '上次校验 ' + timeText(verifiedAt) : '尚未校验');
    if (lib.version_stale) {
      const stale = num(lib.stale_dirs);
      parts.push(stale > 0 ? '索引待更新（' + fmt(stale) + ' 个目录）' : '索引待更新');
    }
    if (!lib.busy) {
      const summary = lastLibrarySummary(lib.task);
      if (summary) parts.push(summary);
    }

    const blocks = [text('library-meta', parts.join(' · '))];
    if (verifying) {
      const task = verifyTask || {};
      const total = num(task.total);
      const processed = num(task.processed);
      const detail = [
        task.current ? '正在处理：' + task.current : '正在遍历目录…',
        '已处理 ' + fmt(processed) + (total > 0 ? ' / ' + fmt(total) : '') + ' 个目录',
      ].join(' · ');
      blocks.push({
        type: 'progress',
        id: 'library-progress',
        value: processed,
        total: total,
        indeterminate: total <= 0,
        text: '校验本地内容',
        detail: detail,
        cancel: { id: 'cancel-verify', label: '停止校验', variant: 'link' },
      });
    } else if (lib.busy) {
      blocks.push(text('library-sync', '正在同步本地索引…'));
    }
    return { type: 'section', id: 'library-section', title: '本地内容', blocks: blocks };
  }

  /** 上次校验的变更计数（引擎任务 extra 里的 pass_end 摘要）；没有变化时返回空串。 */
  function lastLibrarySummary(task) {
    if (!task || taskActive(task)) return '';
    if (String(task.state) === 'cancelled') return '上次校验已停止';
    const extra = task.extra || {};
    const parts = [];
    if (num(extra.imported)) parts.push('新增 ' + fmt(extra.imported));
    if (num(extra.stale_removed)) parts.push('移除失效 ' + fmt(extra.stale_removed));
    if (num(extra.incomplete)) parts.push('缺页重新入队 ' + fmt(extra.incomplete));
    if (num(extra.zero_removed)) parts.push('清 0 字节 ' + fmt(extra.zero_removed));
    return parts.join(' · ');
  }

  /**
   * 校验结束时的结果文案；「共 N 张」取本地索引条目数（文件数），与「本地内容」区的
   * entries 同口径；任务 extra 里的 total 是作品数，只在缺 entries 时不再冒充图片数。
   */
  function verifySummary(task, entries) {
    if (task && String(task.state) === 'cancelled') return '本地内容校验已停止';
    const extra = (task && task.extra) || {};
    const imported = num(extra.imported);
    const stale = num(extra.stale_removed);
    const incomplete = num(extra.incomplete);
    const parts = [entries == null ? '本地内容已校验'
      : '本地内容已校验：共 ' + fmt(entries) + ' 张'];
    if (imported) parts.push('新增 ' + fmt(imported));
    if (stale) parts.push('移除失效 ' + fmt(stale));
    if (incomplete) parts.push('缺页重新入队 ' + fmt(incomplete));
    if (parts.length === 1) parts.push('没有变化');
    return parts.join('，');
  }

  /** 校验本地内容：启动后台任务，进度由轮询的 get_status.library 带回来。 */
  async function verifyLibrary() {
    let finished = null;
    try {
      const result = await Bridge.call('verify_downloaded');
      if (result && result.ok === false) {
        state.notice = { tone: 'danger', text: '校验启动失败：' + (result.error || '未知错误') };
      } else if (result && result.finished) {
        // 旧壳没有刷新基建：同步走盘后直接拿到了结果；条数改为读随后重读的索引条目数
        finished = result;
      } else {
        state.notice = { tone: 'muted', text: '正在校验本地内容，进度见「本地内容」' };
      }
    } catch (e) {
      state.notice = { tone: 'danger', text: '校验启动失败：' + errText(e) };
    }
    await loadStatus();
    if (finished) {
      const library = (state.status && state.status.library) || null;
      const entries = library && library.available !== false
        && typeof library.entries === 'number' ? library.entries : null;
      state.notice = {
        tone: 'success',
        text: verifySummary({ extra: finished, state: 'done' }, entries),
      };
    }
    restartPoll(STATUS_RUNNING_MS);
  }

  /** 重校验来源：补录本地真图、绑定作者、清理占位图；进度由 get_status.recheck 带回来。 */
  async function recheckSources() {
    try {
      const result = await Bridge.call('recheck_sources');
      if (result && result.ok === false) {
        state.notice = { tone: 'danger', text: '重校验启动失败：' + (result.error || '未知错误') };
      } else {
        state.notice = { tone: 'muted', text: '正在重校验来源，进度见「操作」' };
      }
    } catch (e) {
      state.notice = { tone: 'danger', text: '重校验启动失败：' + errText(e) };
    }
    await loadStatus();
    restartPoll(STATUS_RUNNING_MS);
  }

  async function saveGifDefault(payload) {
    const values = (payload && payload.values) || {};
    const checked = !!values.gif_webp;
    try {
      const result = await Bridge.call('save_settings', { gif_to_webp: checked });
      if (result && result.success === false) {
        state.notice = { tone: 'danger', text: '保存 GIF 设置失败：' + (result.error || '未知错误') };
      } else {
        state.notice = { tone: 'success', text: checked ? '已开启下载时 GIF 转 WebP' : '已关闭下载时 GIF 转 WebP' };
      }
    } catch (e) {
      state.notice = { tone: 'danger', text: '保存 GIF 设置失败：' + errText(e) };
    }
    await loadStatus();
  }

  async function startGifBatch(direction) {
    try {
      const method = direction === 'to_gif' ? 'restore_gifs' : 'gif_to_webp_all';
      const result = await Bridge.call(method);
      if (result && result.ok === false) {
        state.notice = { tone: 'danger', text: 'GIF 批量任务启动失败：' + (result.error || '未知错误') };
      } else {
        state.notice = {
          tone: 'muted',
          text: direction === 'to_gif' ? '正在回退原 GIF，进度见操作区' : '正在把 GIF 转 WebP，进度见操作区',
        };
      }
    } catch (e) {
      state.notice = { tone: 'danger', text: 'GIF 批量任务启动失败：' + errText(e) };
    }
    await loadStatus();
    restartPoll(STATUS_RUNNING_MS);
  }

  async function cancelGifBatch() {
    try {
      const result = await Bridge.call('cancel_gif_batch');
      state.notice = result && result.ok === false
        ? { tone: 'danger', text: '停止 GIF 任务失败：' + (result.error || '未知错误') }
        : { tone: 'muted', text: '已请求停止 GIF 批量任务' };
    } catch (e) {
      state.notice = { tone: 'danger', text: '停止 GIF 任务失败：' + errText(e) };
    }
    await loadStatus();
  }

  /** 启动补齐 manual 缺页；进度与取消走 manual_fill 投影。 */
  async function fillMissing() {
    try {
      const result = await Bridge.call('fill_missing_pages');
      if (result && result.ok === false) {
        state.notice = { tone: 'danger', text: '补齐缺页启动失败：' + (result.error || '未知错误') };
      } else {
        state.notice = { tone: 'muted', text: '正在补齐手动缺页，进度见「操作」' };
      }
    } catch (e) {
      state.notice = { tone: 'danger', text: '补齐缺页启动失败：' + errText(e) };
    }
    await loadStatus();
    restartPoll(STATUS_RUNNING_MS);
  }

  async function cancelManualFill() {
    try {
      const result = await Bridge.call('cancel_manual_fill');
      state.notice = result && result.ok === false
        ? { tone: 'danger', text: '停止补齐缺页失败：' + (result.error || '未知错误') }
        : { tone: 'muted', text: '已请求停止补齐缺页' };
    } catch (e) {
      state.notice = { tone: 'danger', text: '停止补齐缺页失败：' + errText(e) };
    }
    await loadStatus();
  }

  function payloadId(payload) {
    const value = payload && payload.id;
    return value == null || value === '' ? null : value;
  }

  /** 启动元数据补齐任务（批量或单条），进度由 get_status.info_fill 带回。 */
  async function startMetadataTask(method, label, ...args) {
    state.pending = null;
    try {
      const result = await Bridge.call(method, ...args);
      if (result && result.ok === false) {
        state.notice = { tone: 'danger', text: label + '启动失败：' + (result.error || '未知错误') };
      } else {
        state.notice = { tone: 'muted', text: '正在' + label + '，进度见「信息待补」' };
      }
    } catch (e) {
      state.notice = { tone: 'danger', text: label + '启动失败：' + errText(e) };
    }
    await loadStatus();
    restartPoll(STATUS_RUNNING_MS);
  }

  async function fillMetadata() {
    await startMetadataTask('fill_metadata', '补齐元数据');
  }

  async function fillMetadataOne(payload) {
    const id = payloadId(payload);
    if (id == null) {
      state.notice = { tone: 'danger', text: '补齐元数据失败：缺少作品 ID' };
      return;
    }
    await startMetadataTask('fill_metadata_one', '补齐作品 ' + id + ' 元数据', id);
  }

  async function cancelMetadataFill() {
    try {
      const result = await Bridge.call('cancel_metadata_fill');
      state.notice = result && result.ok === false
        ? { tone: 'danger', text: '停止信息补齐失败：' + (result.error || '未知错误') }
        : { tone: 'muted', text: '已请求停止信息补齐' };
    } catch (e) {
      state.notice = { tone: 'danger', text: '停止信息补齐失败：' + errText(e) };
    }
    await loadStatus();
  }

  /** unknown 转仅本地会写入来源失效记录：先就地确认，确认前不调后端。 */
  function askUnknownToLocal(payload) {
    const id = payloadId(payload);
    if (id == null) return;
    state.notice = null;
    state.pending = {
      text: '把作品 ' + id + ' 记为仅本地（来源失效）？本地图片会保留，不会删除。',
      confirm: { id: 'unknown-to-local-confirm', label: '记为仅本地', payload: { id: id } },
      cancel: { id: 'pending-cancel', label: '取消' },
    };
  }

  async function unknownToLocal(payload) {
    state.pending = null;
    const id = payloadId(payload);
    if (id == null) {
      state.notice = { tone: 'danger', text: '记为仅本地失败：缺少作品 ID' };
      return;
    }
    try {
      const result = await Bridge.call('unknown_to_local', id);
      if (result && result.ok === false) {
        state.notice = { tone: 'danger', text: '记为仅本地失败：' + (result.error || '未知错误') };
      } else {
        state.notice = { tone: 'success', text: '作品 ' + id + ' 已记为仅本地（来源失效）' };
      }
    } catch (e) {
      state.notice = { tone: 'danger', text: '记为仅本地失败：' + errText(e) };
    }
    await loadStatus();
    restartPoll(nextDelay());
  }

  /** 重试 GIF 失败项：全部失败项或单条（按作品、页码、方向定位）。 */
  async function retryGifFailures() {
    state.pending = null;
    try {
      const result = await Bridge.call('retry_gif_failures');
      if (result && result.ok === false) {
        state.notice = { tone: 'danger', text: '重试 GIF 失败项失败：' + (result.error || '未知错误') };
      } else {
        state.notice = { tone: 'muted', text: '正在重试 GIF 失败项，进度见操作区' };
      }
    } catch (e) {
      state.notice = { tone: 'danger', text: '重试 GIF 失败项失败：' + errText(e) };
    }
    await loadStatus();
    restartPoll(STATUS_RUNNING_MS);
  }

  async function retryGifOne(payload) {
    state.pending = null;
    const id = payloadId(payload);
    if (id == null) {
      state.notice = { tone: 'danger', text: '重试 GIF 失败项失败：缺少作品 ID' };
      return;
    }
    const page = payload && payload.page != null ? payload.page : 0;
    const direction = payload && payload.direction ? String(payload.direction) : '';
    try {
      const result = await Bridge.call('retry_gif_failure', id, page, direction);
      if (result && result.ok === false) {
        state.notice = { tone: 'danger', text: '重试 GIF 失败项失败：' + (result.error || '未知错误') };
      } else {
        state.notice = { tone: 'muted', text: '正在重试作品 ' + id + ' 的 GIF 处理，进度见操作区' };
      }
    } catch (e) {
      state.notice = { tone: 'danger', text: '重试 GIF 失败项失败：' + errText(e) };
    }
    await loadStatus();
    restartPoll(STATUS_RUNNING_MS);
  }

  /** 重试补齐缺页失败项：全部或单条。 */
  async function retryFillFailures() {
    state.pending = null;
    try {
      const result = await Bridge.call('retry_fill_failures');
      if (result && result.ok === false) {
        state.notice = { tone: 'danger', text: '重试补齐失败项失败：' + (result.error || '未知错误') };
      } else {
        state.notice = { tone: 'muted', text: '正在重试补齐缺页失败项，进度见操作区' };
      }
    } catch (e) {
      state.notice = { tone: 'danger', text: '重试补齐失败项失败：' + errText(e) };
    }
    await loadStatus();
    restartPoll(STATUS_RUNNING_MS);
  }

  async function retryFillOne(payload) {
    state.pending = null;
    const id = payloadId(payload);
    if (id == null) {
      state.notice = { tone: 'danger', text: '重试补齐失败项失败：缺少作品 ID' };
      return;
    }
    try {
      const result = await Bridge.call('retry_fill_failure', id);
      if (result && result.ok === false) {
        state.notice = { tone: 'danger', text: '重试补齐失败项失败：' + (result.error || '未知错误') };
      } else {
        state.notice = { tone: 'muted', text: '正在重试作品 ' + id + ' 的补齐缺页，进度见操作区' };
      }
    } catch (e) {
      state.notice = { tone: 'danger', text: '重试补齐失败项失败：' + errText(e) };
    }
    await loadStatus();
    restartPoll(STATUS_RUNNING_MS);
  }

  /** 停止来源重校验。 */
  async function cancelRecheck() {
    try {
      const result = await Bridge.call('cancel_recheck');
      state.notice = result && result.ok === false
        ? { tone: 'danger', text: '停止重校验失败：' + (result.error || '未知错误') }
        : { tone: 'muted', text: '已请求停止重校验' };
    } catch (e) {
      state.notice = { tone: 'danger', text: '停止重校验失败：' + errText(e) };
    }
    await loadStatus();
  }

  /** 停止本地内容校验。 */
  async function cancelVerify() {
    try {
      const result = await Bridge.call('cancel_verify');
      if (result && result.ok === false) {
        state.notice = {
          tone: 'danger',
          text: '停止校验失败：' + (result.error || '当前没有正在执行的校验'),
        };
      } else if (result && result.cancelled === false) {
        state.notice = { tone: 'muted', text: '校验已结束，无需停止' };
      } else {
        state.notice = { tone: 'muted', text: '已请求停止校验' };
      }
    } catch (e) {
      state.notice = { tone: 'danger', text: '停止校验失败：' + errText(e) };
    }
    await loadStatus();
  }

  /** 清除凭据不可逆：走壳的阻断确认（模态），不是就地横幅。 */
  function askLogout() {
    state.notice = null;
    state.confirm = {
      title: '清除 Pixiv Refresh Token？',
      text: '清除后需要重新登录才能同步，已下载的作品不受影响。',
      confirm: { id: 'logout-confirm', label: '清除 Token' },
      cancel: { id: 'confirm-cancel', label: '取消' },
    };
  }

  async function handleAction(action, payload) {
    if (!action) return;
    // 单张行草稿：输入或切换只更新本地状态，不重发 blocks（否则重建表单会打断输入），
    // 也不进 signature；提交时用表单值，成功清空、失败保留（见 singleDownload）。
    if (action === 'manual-draft') {
      const values = (payload && payload.values) || {};
      if (Object.prototype.hasOwnProperty.call(values, 'work')) {
        state.manual.target = String(values.work == null ? '' : values.work);
      }
      if (Object.prototype.hasOwnProperty.call(values, 'overwrite')) {
        state.manual.overwrite = !!values.overwrite;
      }
      return;
    }
    // 两个「取消」任何时候都要能关闭确认层，否则弹窗会被 submitting 卡住。
    if (state.submitting > 0 && action !== 'pending-cancel' && action !== 'confirm-cancel') return;
    state.submitting += 1;
    try {
      switch (action) {
        case 'reload':
          state.notice = null;
          await loadStatus();
          restartPoll(nextDelay());
          break;
        case 'refresh-status':
          await refreshNow();
          break;
        case 'sync-following':
          await startTask('sync_following', '同步关注作品');
          break;
        case 'sync-bookmarks':
          await startTask('sync_bookmarks', '同步收藏作品');
          break;
        case 'cancel-task':
          await cancelTask();
          break;
        case 'retry-failed':
          askRetryFailed();
          break;
        case 'retry-failed-confirm':
          await retryFailed();
          break;
        case 'pending-cancel':
          state.pending = null;
          break;
        case 'notice-dismiss':
          // 失败横幅的显式关闭：用户看过之后由他自己清掉。
          state.notice = null;
          break;
        case 'confirm-cancel':
          state.confirm = null;
          break;
        case 'oauth-start':
        case 'oauth-restart':
          await startOauth();
          break;
        case 'oauth-finish':
          await finishOauth(payload);
          break;
        case 'oauth-close':
          state.view = 'main';
          state.oauth = { url: '', code: '' };
          state.notice = null;
          break;
        case 'logout':
          askLogout();
          break;
        case 'verify-library':
          await verifyLibrary();
          break;
        case 'rebuild-all':
          askRebuild();
          break;
        case 'rebuild-start':
          await startTask('rebuild_following', '全量重建');
          break;
        case 'cancel-verify':
          await cancelVerify();
          break;
        case 'recheck-sources':
          await recheckSources();
          break;
        case 'fill-missing':
          await fillMissing();
          break;
        case 'cancel-manual-fill':
          await cancelManualFill();
          break;
        case 'fill-metadata-all':
          await fillMetadata();
          break;
        case 'fill-metadata-one':
          await fillMetadataOne(payload);
          break;
        case 'cancel-metadata-fill':
          await cancelMetadataFill();
          break;
        case 'unknown-to-local':
          askUnknownToLocal(payload);
          break;
        case 'unknown-to-local-confirm':
          await unknownToLocal(payload);
          break;
        case 'gif-default-change':
          await saveGifDefault(payload);
          break;
        case 'gif-all-webp':
          await startGifBatch('to_webp');
          break;
        case 'gif-restore':
          await startGifBatch('to_gif');
          break;
        case 'cancel-gif-batch':
          await cancelGifBatch();
          break;
        case 'gif-retry-failed':
          await retryGifFailures();
          break;
        case 'gif-retry-one':
          await retryGifOne(payload);
          break;
        case 'fill-retry-failed':
          await retryFillFailures();
          break;
        case 'fill-retry-one':
          await retryFillOne(payload);
          break;
        case 'cancel-recheck':
          await cancelRecheck();
          break;
        case 'logout-confirm':
          await clearToken();
          break;
        case 'open-settings':
          // 由壳拦截后在壳文档里打开 PluginSettingsModal，不会下发到这里；
          // 保留空分支说明动作归属，避免以后误加一份内容区设置表单。
          break;
        case 'settings-saved':
          // 壳弹窗已提示保存成功；这里只重读状态（凭据、下载根目录与计数可能变化）。
          state.pending = null;
          state.notice = null;
          await loadStatus();
          restartPoll(nextDelay());
          break;
        case 'open-config':
          await openConfig();
          break;
        case 'single-download':
          await singleDownload(payload);
          break;
        default:
          break;
      }
    } catch (e) {
      state.notice = { tone: 'danger', text: '操作失败：' + errText(e) };
    } finally {
      state.submitting = Math.max(0, state.submitting - 1);
    }
    render();
  }

  // ---------- 启动 ----------

  client = window.NativeExtension.create({
    onInit: init,
    onAction: handleAction,
    onDispose: dispose,
  });
})();
