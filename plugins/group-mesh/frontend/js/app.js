/**
 * group-mesh 插件前端。
 *
 * 只做四件事：读状态、切面板、渲染、把用户动作转成 Bridge.call。所有判定都在后端 ——
 * 前端不持有任何"谁能做什么"的规则（客户端隐藏按钮不构成授权）。
 *
 * 统一刷新：同步 / 校验控件由壳挂载，内容页在切回前台时按全部共享根同步一次，
 * 壳随后用 `cubby:freshness`（带报告）或旧的 `refresh` 动作通知重读状态。
 *
 * 页面骨架（品牌块 / 左栏 / 顶栏 / 状态栏 / 分隔条）由壳按 manifest 的
 * `frontend.chrome` 渲染；壳给内容 iframe 追加 `?content=1`，本页只有内容区
 * （`.view-body > .view-content`），不再包含 `.view-sub-sidebar` / `.view-toolbar`。
 * 面板切换是**纯显隐**（改 `data-active`，不销毁 DOM）：与壳"iframe 常驻、切走只是
 * v-show"的策略一致，也让所有 id 在任何面板下都存在，渲染函数不必关心当前在哪一页。
 * 面板的标题/副标题写在 index.html 的 `data-title` / `data-sub` 上（单一来源），
 * 新增一个面板 = manifest 的 `chrome.nav` 加一项 + 这里加一个同 id 的
 * `section[data-panel]`（壳点击导航项后发 `cubby:view`）。
 *
 * 远端分片（设备 → 共享项 → 目录 → 取回/上传）在 js/remote.js，由 init() 注入回调；
 * index.html 里 remote.js 必须排在 app.js 之前（契约见 tests/js/plugin_asset_contract.mjs）。
 */
(function () {
  'use strict';

  var state = {
    status: null,
    panel: 'machine',
    // 壳渲染页面骨架后，这些值通过 postMessage 上报（不再写自己的侧栏/顶栏 DOM）
    statusText: '正在读取状态…',
    statusState: 'idle',
    sharesCount: 0,
    peersCount: 0
  };

  var STATUS_POLL_MS = 8000;
  var statusPollTimer = null;
  var lifecycleVisible = true;
  var silentRefreshing = false;

  // ── 工具 ────────────────────────────────────────────────────────────────

  function el(id) { return document.getElementById(id); }

  // 壳在 `cubby:freshness` 之后紧跟一条旧的 `cubby:action: refresh`，两条属于同一次
  // 同步。回声那条靠 **payload** 识别：壳把 `{plugin, scope, report}` 附在 refresh 上，
  // `/shell/chrome-client.js` 的 `onAction(action, payload)` 第二参就是它，因此"带
  // payload 的 refresh"说明富事件已经重载过，跳过即可；没有 payload 的 refresh 是用户
  // 点顶栏「刷新」，照常重读。不用时间窗：那会吞掉紧跟一次同步之后的真实点击。

  // ── 与壳的页面骨架通信 ────────────────────────────────────────────────
  // chrome（品牌块/左栏/顶栏/状态栏）由壳渲染；本页只上报标题、徽标与状态。
  // 收发规则在 /shell/chrome-client.js（内容页共用一份），这里只是本页的调用出口。
  function postHost(payload) {
    window.ChromeClient.post(payload);
  }

  function sectionOf(name) {
    return document.querySelector('#gm-panels > .gm-panel[data-panel="' + name + '"]');
  }

  function pushChrome() {
    var section = sectionOf(state.panel);
    var badges = {};
    if (state.sharesCount) { badges.shares = String(state.sharesCount); }
    if (state.peersCount) { badges.remote = String(state.peersCount); }
    var statusText = state.statusText;
    var pending = pendingRequestsCount();
    if (pending > 0) {
      var pendingHint = pending + ' 条待审批';
      if (statusText.indexOf(pendingHint) < 0) {
        statusText = statusText ? statusText + ' · ' + pendingHint : pendingHint;
      }
    }
    postHost({
      type: 'cubby:chrome',
      title: section ? (section.getAttribute('data-title') || '团体组网') : '团体组网',
      subtitle: section ? (section.getAttribute('data-sub') || '') : '',
      badges: badges,
      status: { text: statusText, state: state.statusState },
      // 共享根是目录集合而不是当前位置：没有可表达的单一子目录，同步覆盖全部根。
      freshness_scope: ''
    });
  }

  function toast(message, isError) {
    // 提示只有一份实现：壳注入的 /shell/toast.js（与壳页面共用）。本页其余接口也都要
    // 走壳的 Bridge，脱离壳直接打开本来就不可用，所以不再保留第二套自绘提示。
    if (!window.Toast) return;
    (isError ? window.Toast.error : window.Toast.success)(message);
  }

  function call(method) {
    var args = Array.prototype.slice.call(arguments, 1);
    if (!window.Bridge || typeof window.Bridge.call !== 'function') {
      return Promise.reject(new Error('Bridge 不可用：请从格子铺壳内打开本页面'));
    }
    return window.Bridge.call.apply(window.Bridge, [method].concat(args));
  }

  function escapeHtml(text) {
    return String(text === null || text === undefined ? '' : text)
      .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
  }

  /** 字节数 → 人读的容量。共享项用量由后端的刷新钩子算出，可能缺失（还没算过）。 */
  function formatSize(bytes) {
    var value = Number(bytes);
    if (!isFinite(value) || value <= 0) { return '0 B'; }
    var units = ['B', 'KiB', 'MiB', 'GiB', 'TiB'];
    var index = 0;
    while (value >= 1024 && index < units.length - 1) {
      value /= 1024;
      index += 1;
    }
    return (index === 0 ? String(Math.round(value)) : value.toFixed(1)) + ' ' + units[index];
  }

  /** 名单成员的虚拟 IP 列表：优先 devices_detail，兜底 virtual_ips / device_vips。 */
  function memberVirtualIps(member) {
    var ips = [];
    function push(value) {
      var text = String(value === null || value === undefined ? '' : value).trim();
      if (text && ips.indexOf(text) < 0) { ips.push(text); }
    }
    if (member && Array.isArray(member.devices_detail)) {
      member.devices_detail.forEach(function (device) {
        if (device && device.virtual_ip) { push(device.virtual_ip); }
      });
    }
    if (member && Array.isArray(member.virtual_ips)) {
      member.virtual_ips.forEach(function (ip) {
        if (ip) { push(ip); }
      });
    }
    if (member && member.device_vips && typeof member.device_vips === 'object') {
      Object.keys(member.device_vips).forEach(function (key) {
        if (member.device_vips[key]) { push(member.device_vips[key]); }
      });
    }
    return ips;
  }

  function rosterVipChips(member) {
    var ips = memberVirtualIps(member);
    if (!ips.length) { return '-'; }
    return ips.map(function (ip) {
      return '<button type="button" class="gm-tun-ip-pill" data-copy-vip="' +
        escapeHtml(ip) + '" title="复制虚拟 IP">' + escapeHtml(ip) + '</button>';
    }).join(' ');
  }

  function copyVip(ip) {
    var text = String(ip === null || ip === undefined ? '' : ip).trim();
    if (!text) { return; }
    if (typeof navigator !== 'undefined' && navigator.clipboard &&
        typeof navigator.clipboard.writeText === 'function') {
      navigator.clipboard.writeText(text).then(function () {
        toast('已复制虚拟 IP：' + text);
      }, function () {
        toast('复制失败，请手动选择文本', true);
      });
      return;
    }
    toast('当前环境不支持自动复制，请手动选择文本', true);
  }

  function findCopyVipTarget(node, root) {
    var current = node;
    while (current && current !== root) {
      if (current.getAttribute) {
        var value = current.getAttribute('data-copy-vip');
        if (value) { return value; }
      }
      if (current.dataset && current.dataset.copyVip) { return current.dataset.copyVip; }
      current = current.parentNode || current.parentElement;
    }
    return '';
  }

  function pendingRequestsCount() {
    var roster = state.status && state.status.roster;
    return roster && Array.isArray(roster.pending_requests)
      ? roster.pending_requests.length : 0;
  }

  function formatRequestTime(value) {
    if (value === null || value === undefined || value === '') { return ''; }
    if (typeof value === 'number' && isFinite(value)) {
      var ms = value < 1e12 ? value * 1000 : value;
      var date = new Date(ms);
      if (!isNaN(date.getTime())) { return date.toLocaleString(); }
    }
    return String(value);
  }

  function pendingEndpointText(endpoints) {
    if (!Array.isArray(endpoints)) { return ''; }
    var list = [];
    endpoints.forEach(function (endpoint) {
      var text = '';
      if (Array.isArray(endpoint) && endpoint.length >= 2) {
        text = String(endpoint[0]) + ':' + String(endpoint[1]);
      } else if (endpoint && typeof endpoint === 'object') {
        if (endpoint.endpoint) {
          text = String(endpoint.endpoint);
        } else if (endpoint.address && endpoint.port) {
          text = String(endpoint.address) + ':' + String(endpoint.port);
        } else if (endpoint.host && endpoint.port) {
          text = String(endpoint.host) + ':' + String(endpoint.port);
        }
      } else if (endpoint) {
        text = String(endpoint);
      }
      if (text && list.indexOf(text) < 0) { list.push(text); }
    });
    return list.join('，');
  }

  function pendingRequestsHtml(roster) {
    var list = roster && Array.isArray(roster.pending_requests)
      ? roster.pending_requests : [];
    if (!list.length) { return ''; }
    var items = list.map(function (item) {
      item = item || {};
      var deviceId = String(item.device_id || '');
      var name = String(item.name || '未命名设备');
      var metaParts = [];
      var timeText = formatRequestTime(item.requested_at);
      if (timeText) { metaParts.push('申请时间：' + escapeHtml(timeText)); }
      var endpointText = pendingEndpointText(item.endpoints);
      if (endpointText) { metaParts.push('端点：' + escapeHtml(endpointText)); }
      var metaHtml = metaParts.length
        ? '<div class="gm-pending-meta">' + metaParts.join(' · ') + '</div>'
        : '';
      return '<div class="gm-pending-item">' +
        '<div class="gm-pending-info">' +
        '<div class="gm-pending-name">' + escapeHtml(name) +
        ' <code>' + escapeHtml(deviceId) + '</code></div>' +
        metaHtml +
        '</div>' +
        '<div class="gm-pending-actions">' +
        '<button type="button" class="btn btn-sm btn-primary" data-approve-device="' +
        escapeHtml(deviceId) + '">同意</button>' +
        '<button type="button" class="btn btn-sm" data-reject-device="' +
        escapeHtml(deviceId) + '">拒绝</button>' +
        '</div>' +
        '</div>';
    }).join('');
    return '<div class="gm-pending-box">' +
      '<div class="gm-pending-title">待审批入团申请（' +
      escapeHtml(String(list.length)) + '）</div>' +
      '<div class="gm-pending-list">' + items + '</div>' +
      '</div>';
  }

  function findJoinRequestAction(node, root) {
    var current = node;
    while (current && current !== root) {
      if (current.getAttribute) {
        var approve = current.getAttribute('data-approve-device');
        if (approve) { return { action: 'approve', deviceId: approve }; }
        var reject = current.getAttribute('data-reject-device');
        if (reject) { return { action: 'reject', deviceId: reject }; }
      }
      if (current.dataset) {
        if (current.dataset.approveDevice) {
          return { action: 'approve', deviceId: current.dataset.approveDevice };
        }
        if (current.dataset.rejectDevice) {
          return { action: 'reject', deviceId: current.dataset.rejectDevice };
        }
      }
      current = current.parentNode || current.parentElement;
    }
    return null;
  }

  function handleJoinRequest(action, deviceId) {
    if (!deviceId) { return Promise.resolve(null); }
    var reject = action === 'reject';
    var method = reject ? 'reject_join_request' : 'approve_join_request';
    return call(method, { device_id: deviceId }).then(function (res) {
      if (!res || res.success === false) {
        toast((res && res.error) || (reject ? '拒绝失败' : '同意失败'), true);
        return res;
      }
      toast(reject ? '已拒绝该申请' : '已同意入团，正在自动同步名单');
      refresh();
      return res;
    }).catch(showError);
  }

  /**
   * 报告里是否真有变化。
   *
   * `new_dirs` / `vanished_dirs` 非空也算变化：本插件声明 `track_entries: False`，
   * 引擎不产出条目事件，目录集合变化（新建空目录、整个目录被移走）是同步能给出的
   * 唯一新增信号。校验完成（`action === 'verify'`）无论计数如何都要重载：校验是
   * "现在读到什么就是什么"的权威结论，共享根用量就是靠它重算的。`skip` 不是变化。
   */
  function freshnessChanged(report) {
    if (!report || report.action === 'skip') { return false; }
    if (report.action === 'verify') { return true; }
    if (report.added || report.changed || report.removed || report.invalidated) {
      return true;
    }
    return !!(report.new_dirs && report.new_dirs.length)
      || !!(report.vanished_dirs && report.vanished_dirs.length)
      || !!(report.new_dirs_truncated) || !!(report.vanished_dirs_truncated);
  }

  /** 按全部共享根同步一次；有变化且 `reload` 为真时重读状态。 */
  function syncFreshness(reload) {
    if (!window.Freshness || typeof window.Freshness.sync !== 'function') {
      return Promise.resolve(null);
    }
    return window.Freshness.sync('group-mesh', '')
      .then(function (report) {
        if (reload && freshnessChanged(report)) { return refresh(); }
        return report;
      })
      .catch(function () {
        // 被动同步失败不打扰用户：下一次切回前台会再试一次
        return null;
      });
  }

  /** 给刚渲染出来的条目编交错延迟（配合 effects.css 的 `.obx-stagger` 与
      行的 `--obx-i`）。Motion 由壳注入；脱离壳直接打开时安静跳过。 */
  function stagger(container, selector) {
    if (container && window.Motion && typeof window.Motion.stagger === 'function') {
      window.Motion.stagger(container, selector);
    }
  }

  /** 按状态给卡片换顶边色（.gm-card-ok/warn/error/muted）。状态只写在有意义的
      div 上，卡片本身由调用方拿 id 的直接父节点，避免再加一层包装。 */
  function cardOf(id, modifier) {
    var body = el(id);
    var card = body && body.closest ? body.closest('.gm-card') : null;
    if (!card) { return; }
    card.classList.remove('gm-card-ok', 'gm-card-warn', 'gm-card-error', 'gm-card-muted');
    if (modifier) { card.classList.add(modifier); }
  }

  // 弹窗用壳的 `.modal` + `.modal.active`（base.css）。
  // 不再自绘 `.gm-modal[data-open]`：壳的默认态没有任何 display 声明，因此不存在
  // "作者样式的 display:flex 盖掉浏览器给 [hidden] 的 display:none"那个级联陷阱
  // （事故记录见本插件 CSS 顶部注释）。
  function openModal(id) {
    var node = el(id);
    if (node) { node.classList.add('active'); }
  }

  function closeModal(id) {
    var node = el(id);
    if (node) { node.classList.remove('active'); }
  }

  function roleBadge(role) {
    if (!role) { return '<span class="gm-badge gm-badge-warn">不在名单</span>'; }
    var label = { owner: '群主', admin: '管理员', member: '成员' }[role] || role;
    return '<span class="gm-badge gm-badge-' + escapeHtml(role) + '">' + escapeHtml(label) + '</span>';
  }

  function shortKey(hex) {
    if (!hex) { return '-'; }
    return hex.slice(0, 16) + '…';
  }

  function button(label, handler, secondary) {
    var node = document.createElement('button');
    node.type = 'button';
    // 壳的 .btn 系列（shared.css）：主操作用默认态，次要操作用 .btn-sm。
    node.className = secondary ? 'btn btn-sm' : 'btn';
    node.textContent = label;
    node.addEventListener('click', handler);
    return node;
  }

  function fillActions(container, buttons) {
    container.innerHTML = '';
    buttons.forEach(function (b) { container.appendChild(b); });
  }

  // ── 面板切换 ────────────────────────────────────────────────────────────

  function setPanel(name) {
    var sections = document.querySelectorAll('#gm-panels > .gm-panel');
    var found = false;
    Array.prototype.forEach.call(sections, function (section) {
      found = found || section.getAttribute('data-panel') === name;
    });
    if (!found) { return; }
    state.panel = name;
    Array.prototype.forEach.call(sections, function (section) {
      section.setAttribute('data-active',
        section.getAttribute('data-panel') === name ? 'true' : 'false');
    });
    var content = el('gm-content');
    if (content) { content.scrollTop = 0; }
    pushChrome();
  }

  // ── 渲染 ────────────────────────────────────────────────────────────────

  function render() {
    var status = state.status;
    if (!status) { return; }

    el('kernel-missing').hidden = status.kernel.available;

    renderIdentity(status);
    renderRoster(status);
    // 名单里带 devices_detail / virtual_ips：刷新虚拟局域网分片，Hub 下拉与对端名
    // 都按后端真实字段对齐。
    if (window.GroupMeshTun && typeof window.GroupMeshTun.refresh === 'function') {
      window.GroupMeshTun.refresh(
        (state.status && state.status.roster && state.status.roster.members) || []
      );
    }
    renderShares(status);
    renderNode(status);
    renderUnsupported(status);
    renderSideSummary(status);
  }

  function protectionBadge(info) {
    var labels = {
      dpapi: 'Windows DPAPI',
      keyring: '系统 keyring',
      passphrase: '口令派生密钥',
      plain: '明文（未保护）'
    };
    var name = labels[(info && info.active) || ''] || (info && info.active) || '未知';
    if (info && info.protected) {
      return '<span class="gm-badge gm-badge-ok">已加密 · ' + escapeHtml(name) + '</span>';
    }
    return '<span class="gm-badge gm-badge-warn">未加密 · ' + escapeHtml(name) + '</span>';
  }

  function copyIdentityCard() {
    call('get_device_keys').then(function (res) {
      if (!res || !res.success) {
        toast((res && res.error) || '读取失败', true);
        return;
      }
      var card = String(res.card || '').trim();
      if (!card) {
        toast('设备名片不可用，请确认协议内核已更新', true);
        return;
      }
      if (typeof navigator !== 'undefined' && navigator.clipboard &&
          typeof navigator.clipboard.writeText === 'function') {
        navigator.clipboard.writeText(card).then(function () {
          toast('已复制设备名片，发给群主即可加入团体');
        }, function () {
          showInvite('设备名片（请复制发给群主）', card);
          toast('复制失败，已打开设备名片文本', true);
        });
      } else {
        showInvite('设备名片（请复制发给群主）', card);
        toast('当前环境不支持自动复制，已打开设备名片文本', true);
      }
    }).catch(showError);
  }

  function leaveGroup() {
    function proceed() {
      return call('leave_group').then(function (res) {
        if (!res || res.success === false) {
          toast((res && res.error) || '退出团体失败', true);
          return res;
        }
        toast('已退出团体');
        refresh();
        return res;
      }).catch(showError);
    }
    if (typeof window.confirmDialog === 'function') {
      return Promise.resolve(window.confirmDialog(
        '退出当前团体将清除本机名单、连接缓存与本团共享挂载（保留本机身份），确认退出？'
      )).then(function (ok) {
        if (!ok) { return null; }
        return proceed();
      }).catch(function () {
        return null;
      });
    }
    return proceed();
  }

  function renderIdentity(status) {
    var body = el('identity-body');
    var actions = el('identity-actions');
    var identity = status.identity;

    if (!identity) {
      cardOf('identity-body', 'gm-card-muted');
      body.innerHTML = '<p class="gm-empty">本机还没有身份。创建后会生成主体密钥与首台设备密钥，' +
        '私钥保存在本机（<code>' + escapeHtml(status.identity_dir) + '</code>），不会经文件服务对外提供。</p>';
      fillActions(actions, [
        button('创建身份', function () {
          call('init_identity', { name: status.settings.principal_name || '' })
            .then(afterAction('身份已创建')).catch(showError);
        })
      ]);
      return;
    }

    var protection = identity.secret_protection || {};
    cardOf('identity-body', protection.protected ? 'gm-card-ok' : 'gm-card-warn');
    body.innerHTML = '<dl class="gm-kv">' +
      '<dt>主体</dt><dd>' + escapeHtml(identity.principal_name) + '</dd>' +
      '<dt>主体 ID</dt><dd>' + escapeHtml(identity.principal_id) + '</dd>' +
      '<dt>设备</dt><dd>' + escapeHtml(identity.device_name) + '（' + escapeHtml(identity.device_id) + '）</dd>' +
      '<dt>主体公钥</dt><dd>' + escapeHtml(shortKey(identity.principal_key)) + '</dd>' +
      '<dt>私钥保护</dt><dd>' + protectionBadge(identity.secret_protection) + '</dd>' +
      '</dl>';
    fillActions(actions, [
      button('复制设备名片', copyIdentityCard),
      button('显示公钥（发给群主登记）', function () {
        call('get_device_keys').then(function (res) {
          if (!res || !res.success) { toast((res && res.error) || '读取失败', true); return; }
          showInvite('本机公钥（主体 / 设备）',
            '主体: ' + res.principal + '\n设备: ' + res.device + '\n名称: ' + res.name);
        }).catch(showError);
      }, true),
      button('刷新', refresh, true)
    ]);
  }

  function renderRoster(status) {
    var body = el('roster-body');
    var actions = el('roster-actions');
    var roster = status.roster;

    if (!roster) {
      cardOf('roster-body', 'gm-card-muted');
      body.innerHTML = '<p class="gm-empty">本机还没有团体名单。可以创建一个新团体（你是群主），' +
        '或用群主给的邀请串加入已有团体。</p>';
      fillActions(actions, [
        button('创建团体', function () {
          // 走弹窗让用户**看到并确认**团体名，而不是用 window.confirm：
          // 内嵌 WebView 里原生对话框可能被宿主禁用，点了会毫无反馈。
          var nameInput = el('create-group-name');
          nameInput.value = (status.settings && status.settings.group_name) || 'cubby-group';
          openModal('create-box');
          nameInput.focus();
          nameInput.select();
        }),
        button('加入 / 更新团体', function () { openModal('join-box'); }, true)
      ]);
      return;
    }

    var inRoster = !!roster.role;
    var rows = roster.members.map(function (m, index) {
      return '<tr style="--obx-i:' + index + '"><td>' + escapeHtml(m.name) +
        '</td><td><code>' + escapeHtml(m.principal_id) +
        '</code></td><td>' + escapeHtml(m.device_count) +
        '</td><td>' + rosterVipChips(m) + '</td></tr>';
    }).join('');

    var stale = roster.stale || {};
    var staleNote = '';
    if (stale.expired) {
      staleNote = '<p class="gm-hint"><span class="gm-badge gm-badge-warn">名单已过期 ' +
        escapeHtml(stale.expired_days) + ' 天</span> 仅提示，不阻断通信</p>';
    }

    // 名单过期只是提示（软件不做版本强制），因此顶边用 warn 而不是 error；
    // 本机尚未被群主登记时也不能显示绿色成功态。
    cardOf('roster-body', (!inRoster || stale.expired) ? 'gm-card-warn' : 'gm-card-ok');
    var rosterWarn = inRoster ? '' :
      '<div class="gm-banner gm-banner-warn" style="margin-bottom: 12px;">' +
      '<strong>等待群主同意</strong>' +
      '<p>已向群主发送入团申请，正在等待群主同意（同意后本页会自动刷新进入团体）。' +
      '若群主暂不在线，也可以把本机设备名片发给对方手动添加，或点下方导入新版邀请码。</p></div>';
    var pendingHtml = pendingRequestsHtml(roster);
    body.innerHTML = rosterWarn +
      '<dl class="gm-kv">' +
      '<dt>团体</dt><dd>' + escapeHtml(roster.group) + '</dd>' +
      '<dt>名单版本</dt><dd>v' + escapeHtml(roster.version) + '</dd>' +
      '<dt>你的角色</dt><dd>' + roleBadge(roster.role) + '</dd>' +
      '<dt>成员</dt><dd>' + escapeHtml(roster.member_count) + ' 人（管理员 ' +
      escapeHtml(roster.admin_count) + '）</dd>' +
      '</dl>' + staleNote + pendingHtml +
      '<table class="gm-table"><thead><tr><th>成员</th><th>主体 ID</th><th>设备</th>' +
      '<th>虚拟 IP</th></tr></thead>' +
      '<tbody>' + rows + '</tbody></table>';

    var buttons = [];
    if (inRoster) {
      buttons.push(button('显示邀请串', function () {
        call('get_invite').then(function (res) {
          if (!res || !res.success) { toast((res && res.error) || '读取失败', true); return; }
          showInvite('邀请串（名单 v' + res.version + '）', res.invite);
        }).catch(showError);
      }));
      buttons.push(button('更新邀请串', function () { openModal('join-box'); }, true));
    } else {
      buttons.push(button('导入新版邀请串', function () { openModal('join-box'); }));
    }
    buttons.push(button('刷新', refresh, true));
    if (inRoster && (roster.role === 'owner' || roster.role === 'admin')) {
      buttons.push(button('添加成员', function () { openModal('member-box'); }, true));
    }
    var leaveButton = button('退出团体', leaveGroup, true);
    leaveButton.classList.add('btn-danger');
    buttons.push(leaveButton);
    fillActions(actions, buttons);
  }

  function renderShares(status) {
    var body = el('shares-body');
    state.sharesCount = status.shares.length;

    if (!status.shares.length) {
      cardOf('shares-body', 'gm-card-muted');
      body.innerHTML = '<p class="gm-empty"><strong>本机还没有共享项。</strong>' +
        '共享根建议放在专门目录，不要指向程序目录、配置目录或身份目录。</p>';
      return;
    }
    cardOf('shares-body', 'gm-card-ok');
    // 用量与条目数由统一刷新的钩子算进后端缓存：`shares` 行可能带，也可能只在
    // `share_roots` 里（两者都按 share_id 对齐）。没有这两份数据时留空，不显示 0。
    var usageById = {};
    (status.share_roots || []).forEach(function (root) {
      if (root && root.share_id) { usageById[root.share_id] = root; }
    });
    var rows = status.shares.map(function (share, index) {
      var acl = share.acl || {};
      var limit = share.max_bytes === null ? '不限制' : Math.round(share.max_bytes / 1048576) + ' MiB';
      // 共享根是**有状态的位置**：目录所在磁盘未接入时必须显示出来，
      // 否则对端看到的是空目录，而本机界面显示一切正常。
      var stateBadge = share.available === false
        ? '<span class="gm-badge gm-badge-warn">' + escapeHtml(share.reason || '不可用') + '</span>'
        : '<span class="gm-badge gm-badge-ok">可用</span>';
      var shareError = share.last_error || share.error || '';
      if (shareError) {
        stateBadge += ' <span class="gm-badge gm-badge-warn" title="' +
          escapeHtml(shareError) + '">' + escapeHtml(shareError) + '</span>';
      }
      var usage = share.used_bytes === undefined || share.used_bytes === null
        ? (usageById[share.share_id] || {})
        : share;
      var used = usage.used_bytes;
      var entries = usage.entries;
      // 用量可能是上次统计的数字：`usage_stale` 表示"不是按当前目录指纹算的"（根目录
      // 换过位置或 mtime 变过）。数字仍显示，但明确标成待更新，不当成现状。
      var usageStale = usage.usage_stale === true && used !== undefined && used !== null;
      var usageText = used === undefined || used === null
        ? ''
        : escapeHtml(formatSize(used)) + (usage.truncated ? '+' : '')
          + (usageStale ? '（待更新）' : '');
      var entriesText = entries === undefined || entries === null
        ? '' : escapeHtml(String(entries));
      return '<tr style="--obx-i:' + index + '">' +
        '<td><code>' + escapeHtml(share.share_id) + '</code></td>' +
        '<td><code>' + escapeHtml(share.path) + '</code></td>' +
        '<td>' + stateBadge + '</td>' +
        '<td>' + usageText + '</td>' +
        '<td>' + entriesText + '</td>' +
        '<td>读 ' + escapeHtml(acl.read) + ' / 写 ' + escapeHtml(acl.write) + '</td>' +
        '<td>' + escapeHtml(limit) + '</td>' +
        '<td><button type="button" class="btn btn-sm btn-danger" data-remove="' +
        escapeHtml(share.share_id) + '">移除</button></td>' +
        '</tr>';
    }).join('');
    body.innerHTML = '<table class="gm-table"><thead><tr><th>标识</th><th>本机目录</th>' +
      '<th>状态</th><th>用量</th><th>条目</th><th>ACL</th><th>容量上限</th><th></th>' +
      '</tr></thead><tbody>' + rows + '</tbody></table>';

    Array.prototype.forEach.call(body.querySelectorAll('[data-remove]'), function (node) {
      node.addEventListener('click', function () {
        var shareId = node.getAttribute('data-remove');
        // 用壳的 confirmDialog（base.js）。原生 window.confirm 在内嵌 WebView 里
        // 可能被宿主禁用，点了毫无反馈 —— 本插件就踩过这个坑（见本文件"创建团体"
        // 的注释）。脱离壳打开时回退到原生 confirm。
        if (typeof window.confirmDialog !== 'function') {
          if (window.confirm('移除共享项「' + shareId + '」？只会取消共享，不会删除目录里的文件。')) {
            call('remove_share', { share_id: shareId }).then(afterAction('已移除 ' + shareId)).catch(showError);
          }
          return;
        }
        window.confirmDialog('移除共享项「' + shareId + '」？只会取消共享，不会删除目录里的文件。',
          { danger: true, okText: '移除' }).then(function (ok) {
          if (!ok) { return; }
          call('remove_share', { share_id: shareId }).then(afterAction('已移除 ' + shareId)).catch(showError);
        });
      });
    });
  }

  function renderNode(status) {
    var body = el('node-body');
    var actions = el('node-actions');
    var node = status.node;

    // 自动启动节点（有身份与团体时后端会自己起）：失败原因必须显示出来，
    // 否则用户看到的是"节点未运行"而不知道为什么。
    var autoNote = '';
    if (node.auto_start_error) {
      autoNote = '<p class="gm-hint"><span class="gm-badge gm-badge-warn">自动启动失败：' +
        escapeHtml(node.auto_start_error) + '</span></p>';
    }
    // 发布状态：节点在跑但没发布注册记录 = 本机对别人不可见（别人发现不了我）。
    var published = '';
    if (node.running) {
      published = node.published
        ? '<span class="gm-badge gm-badge-ok">已发布（别人可发现）</span>'
        : '<span class="gm-badge gm-badge-warn">未发布注册记录 —— 别人发现不了本机</span>';
    }

    if (node.running && node.published && !node.error) {
      cardOf('node-body', 'gm-card-ok');
    } else if (node.error || node.auto_start_error) {
      cardOf('node-body', 'gm-card-error');
    } else {
      cardOf('node-body', 'gm-card-warn');
    }

    // 后台同步的最近失败：没有这个位置时，同步一直失败只会表现为"名单/共享项
    // 停在旧状态"，用户查不到原因。三份来源各自独立，缺哪个就不显示哪一段：
    // `last_error` 是后台同步本身的失败，`errors` 是共享根读取失败，
    // `unreachable` 是最近一轮探测连不上的对端。
    var sync = status.sync || {};
    var syncNotes = [];
    if (sync.last_error) { syncNotes.push('最近同步失败：' + String(sync.last_error)); }
    var readErrors = Array.isArray(sync.errors) ? sync.errors : [];
    if (readErrors.length) {
      syncNotes.push('共享根读取失败 ' + readErrors.length + ' 项：'
        + readErrors.slice(0, 2).join('；'));
    }
    var offline = Array.isArray(sync.unreachable) ? sync.unreachable : [];
    if (offline.length) {
      syncNotes.push('连不上的对端 ' + offline.length + ' 个：'
        + offline.slice(0, 2).map(function (item) {
          var endpoint = (item && item.endpoint) || '';
          var reason = (item && item.error) ? '（' + item.error + '）' : '';
          return endpoint + reason;
        }).join('；'));
    }
    var syncNote = syncNotes.length
      ? '<p class="gm-hint">' + syncNotes.map(function (text) {
        return '<span class="gm-badge gm-badge-warn">' + escapeHtml(text) + '</span>';
      }).join(' ') + '</p>'
      : '';

    body.innerHTML = '<dl class="gm-kv">' +
      '<dt>状态</dt><dd>' + (node.running ? '运行中' : '未运行') + ' ' + published + '</dd>' +
      '<dt>监听</dt><dd>' + escapeHtml(node.listening || '-') + '</dd>' +
      '<dt>监听设置</dt><dd>' + escapeHtml(status.settings.bind) + ':' +
      escapeHtml(status.settings.port) + '</dd>' +
      '<dt>下载目录</dt><dd>' + escapeHtml((status.locations || {}).downloads || '-') +
      ((status.locations || {}).downloads_custom ? '' : '（默认）') + '</dd>' +
      '</dl>' + autoNote + syncNote +
      (node.error ? '<p class="gm-hint"><span class="gm-badge gm-badge-warn">' +
        escapeHtml(node.error) + '</span></p>' : '');

    if (node.running) {
      fillActions(actions, [button('停止节点', function () {
        call('stop_node').then(afterAction('节点已停止')).catch(showError);
      }, true)]);
    } else {
      fillActions(actions, [
        button('启动节点', function () {
          call('start_node').then(function (res) {
            if (!res || !res.success) { toast((res && res.error) || '启动失败', true); }
            else { toast('节点已启动'); }
            refresh();
          }).catch(showError);
        })
      ]);
    }
  }

  function renderUnsupported(status) {
    var items = status.unsupported || [];
    el('unsupported-list').innerHTML = items.map(function (item, index) {
      return '<li style="--obx-i:' + index + '">' + escapeHtml(item) + '</li>';
    }).join('');
  }

  /** 状态栏摘要：节点在不在跑、本机在哪个团体、名单第几版。
      这几条是"我到底能不能被别人连上"的最小集合；壳渲染状态栏，这里只上报。 */
  function renderSideSummary(status) {
    status = status || state.status;
    if (!status) { return; }
    var node = status.node || {};
    var roster = status.roster;
    var identity = status.identity;
    var parts = [];

    var level = 'idle';
    if (node.running && node.published) {
      level = 'ok';
      parts.push('节点运行中');
    } else if (node.running) {
      level = 'warn';
      parts.push('已运行 · 未发布');
    } else if (node.auto_start_error || node.error) {
      level = 'error';
      parts.push('节点启动失败');
    } else {
      parts.push(identity ? '节点未运行' : '尚未创建身份');
    }

    if (roster) {
      parts.push(roster.group + ' · v' + roster.version);
      if ((roster.stale || {}).expired) { level = level === 'ok' ? 'warn' : level; }
    }
    if (window.GroupMeshTun && typeof window.GroupMeshTun.summary === 'function') {
      var tunSummary = '';
      try { tunSummary = window.GroupMeshTun.summary() || ''; } catch (e) { tunSummary = ''; }
      if (tunSummary) { parts.push(String(tunSummary)); }
    }
    var pendingCount = pendingRequestsCount();
    if (pendingCount > 0) { parts.push(pendingCount + ' 条待审批'); }
    state.statusText = parts.join(' · ');
    state.statusState = level;
    pushChrome();
  }

  /** 首屏：get_status 还没回来时给骨架，而不是几张空卡片。 */
  function renderLoading() {
    ['identity-body', 'roster-body', 'node-body', 'shares-body'].forEach(function (id) {
      var body = el(id);
      if (!body || body.childNodes.length) { return; }
      body.innerHTML = '<span class="gm-skeleton-line obx-skeleton"></span>' +
        '<span class="gm-skeleton-line obx-skeleton" style="width:80%"></span>';
    });
    state.statusText = '正在读取状态…';
    state.statusState = 'idle';
    pushChrome();
  }

  // ── 动作 ────────────────────────────────────────────────────────────────

  function showError(err) {
    toast((err && err.message) || String(err), true);
  }

  function afterAction(message) {
    return function (res) {
      if (res && res.success === false) { toast(res.error || '操作失败', true); return; }
      toast(message);
      refresh();
    };
  }

  // ── 设置 ────────────────────────────────────────────────────────────────
  // 设置弹窗由壳渲染（页面级弹窗要盖住宿主侧栏），保存后壳发 `settings-saved`，
  // 这里重读状态 —— 端口/绑定/下载目录变了，停在旧画面会让人以为没生效。

  function refresh() {
    return call('get_status').then(function (status) {
      state.status = status;
      render();
      // 交错入场：每次状态刷新后重新编号，列表才有"更新了"的观感
      stagger(el('gm-panels'), '.gm-card');
      // 设备列表是独立的一次后端往返（要连对端），不阻塞首屏渲染
      if (window.GroupMeshRemote && typeof window.GroupMeshRemote.refreshPeers === 'function') {
        window.GroupMeshRemote.refreshPeers();
      }
      if (window.GroupMeshRemote && typeof window.GroupMeshRemote.refreshMyEndpoint === 'function') {
        window.GroupMeshRemote.refreshMyEndpoint();
      }
      return status;
    }).catch(function (err) {
      state.statusText = '读取状态失败';
      state.statusState = 'error';
      pushChrome();
      showError(err);
    });
  }

  function hasActiveModal() {
    if (!document) { return false; }
    if (typeof document.querySelector === 'function') {
      try {
        if (document.querySelector('.modal.active')) { return true; }
      } catch (e) {
        // 忽略选择器兼容性异常，继续用下面的遍历兜底
      }
    }
    if (typeof document.querySelectorAll === 'function') {
      var modals = document.querySelectorAll('.modal');
      for (var i = 0; i < modals.length; i += 1) {
        if (modals[i] && modals[i].classList &&
            modals[i].classList.contains('active')) {
          return true;
        }
      }
    }
    return false;
  }

  function statusPollAllowed() {
    return lifecycleVisible && !(document && document.hidden);
  }

  function stopStatusPolling() {
    if (statusPollTimer) {
      clearInterval(statusPollTimer);
      statusPollTimer = null;
    }
  }

  /** 静默刷新：不触发 renderLoading()，失败也不弹 Toast。 */
  function silentRefresh() {
    if (silentRefreshing) { return Promise.resolve(null); }
    silentRefreshing = true;
    return call('get_status').then(function (status) {
      silentRefreshing = false;
      state.status = status;
      render();
      return status;
    }).catch(function () {
      silentRefreshing = false;
      return null;
    });
  }

  function tickStatusPolling() {
    if (!statusPollAllowed()) {
      stopStatusPolling();
      return;
    }
    if (hasActiveModal()) { return; }
    silentRefresh();
  }

  function startStatusPolling() {
    if (statusPollTimer || !statusPollAllowed()) { return; }
    statusPollTimer = setInterval(tickStatusPolling, STATUS_POLL_MS);
    if (statusPollTimer && typeof statusPollTimer.unref === 'function') {
      statusPollTimer.unref();
    }
  }

  function showInvite(title, text) {
    var box = el('invite-box');
    box.querySelector('h3').textContent = title;
    el('invite-text').value = text;
    openModal(box.id);
  }

  // ── 绑定 ────────────────────────────────────────────────────────────────

  function bind() {
    // 顶栏动作由壳渲染，点击后经 cubby:action 回到这里；这两个按钮只用于
    // 脱离壳直接打开内容页时的手工调试，不存在时跳过。
    var refreshBtn = el('btn-refresh');
    if (refreshBtn) { refreshBtn.addEventListener('click', refresh); }

    var rosterBody = el('roster-body');
    if (rosterBody) {
      rosterBody.addEventListener('click', function (event) {
        var target = event && event.target;
        var requestAction = findJoinRequestAction(target, rosterBody);
        if (requestAction) {
          handleJoinRequest(requestAction.action, requestAction.deviceId);
          return;
        }
        var ip = findCopyVipTarget(target, rosterBody);
        if (ip) { copyVip(ip); }
      });
    }

    el('btn-add-share').addEventListener('click', function () {
      var shareId = el('share-id').value.trim();
      var path = el('share-path').value.trim();
      if (!shareId || !path) { toast('请填写共享标识与本机目录', true); return; }
      call('add_share', {
        share_id: shareId, path: path, read: 'group',
        write: el('share-write').value
      })
        .then(function (res) {
          if (!res || !res.success) { toast((res && res.error) || '挂载失败', true); return; }
          toast('共享项 ' + shareId + ' 已挂载');
          el('share-id').value = '';
          el('share-path').value = '';
          refresh();
        }).catch(showError);
    });

    el('btn-copy-invite').addEventListener('click', function () {
      var text = el('invite-text').value;
      if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(text).then(function () { toast('已复制'); },
          function () { toast('复制失败，请手动选择文本', true); });
      } else {
        el('invite-text').select();
        toast('已选中文本，请按 Ctrl+C');
      }
    });
    el('btn-close-invite').addEventListener('click', function () { closeModal('invite-box'); });

    el('btn-close-join').addEventListener('click', function () { closeModal('join-box'); });
    el('btn-do-create').addEventListener('click', function () {
      var group = el('create-group-name').value.trim();
      if (!group) { toast('请填写团体名称', true); return; }
      call('create_group', { group: group }).then(function (res) {
        if (!res || !res.success) { toast((res && res.error) || '创建失败', true); return; }
        closeModal('create-box');
        refresh();
        // 创建成功的下一步是把邀请串发出去，因此直接把邀请串弹出来
        showInvite('团体已创建 —— 邀请串', res.invite || '');
      }).catch(showError);
    });
    el('btn-close-create').addEventListener('click', function () { closeModal('create-box'); });
    el('btn-do-join').addEventListener('click', function () {
      var invite = el('join-text').value.trim();
      if (!invite) { toast('请粘贴邀请串', true); return; }
      var replaceBox = el('join-replace');
      var replace = !!(replaceBox && replaceBox.checked);
      call('join_group', { invite: invite, replace: replace }).then(function (res) {
        if (res && res.code === 'already_in_group') {
          var reason = (res.error && String(res.error)) || '当前已在其他团体';
          toast(reason + '：请勾选上方“退出原团体并加入新团体”，或先点「退出团体」', true);
          return;
        }
        if (!res || !res.success) { toast((res && res.error) || '加入失败', true); return; }
        closeModal('join-box');
        el('join-text').value = '';
        if (replaceBox) { replaceBox.checked = false; }
        if (res.in_roster === false) {
          toast('已导入团体名单，等待群主登记本机', true);
        } else if (res.updated) {
          toast('名单已从 v' + res.previous_version + ' 更新到 v' + res.version);
        } else {
          toast('已加入团体 ' + res.group + '（名单 v' + res.version + '）');
        }
        if (res.in_roster !== false && res.warning) {
          toast(res.warning, true);
        }
        refresh();
      }).catch(showError);
    });

    el('btn-close-member').addEventListener('click', function () { closeModal('member-box'); });
    el('btn-do-add-member').addEventListener('click', function () {
      var cardInput = el('member-card');
      var card = (cardInput && cardInput.value ? cardInput.value : '').trim();
      var principal = (el('member-principal').value || '').trim();
      var device = (el('member-device').value || '').trim();
      var name = (el('member-name').value || '').trim();
      var payload;
      if (card) {
        payload = { card: card, name: name };
      } else {
        if (!principal) { toast('请粘贴设备名片，或展开高级填写主体公钥', true); return; }
        payload = { principal: principal, device: device, name: name };
      }
      call('add_member', payload).then(function (res) {
        if (!res || !res.success) { toast((res && res.error) || '添加失败', true); return; }
        closeModal('member-box');
        if (cardInput) { cardInput.value = ''; }
        el('member-principal').value = '';
        el('member-device').value = '';
        el('member-name').value = '';
        var actionLabel = res.action || '已添加成员';
        toast(actionLabel + (res.version !== undefined && res.version !== null
          ? '，名单已更新到 v' + res.version : ''));
        refresh();
        if (res.invite) {
          showInvite('邀请串' + (res.version !== undefined && res.version !== null
            ? '（名单 v' + res.version + '）' : ''), res.invite);
        }
      }).catch(showError);
    });
  }

  /**
   * 顶栏动作分发：`refresh` 可能与统一刷新的富事件同源，按 payload 判重。
   *
   * `payload` 存在 = 壳附带的 `{plugin, scope, report}`，同一次同步的富事件已经处理过
   * （见 `onMessage`），这里不重复重读；无 payload = 用户点顶栏「刷新」或旧壳，正常重载。
   */
  function applyHostAction(action, payload) {
    if (action === 'refresh') {
      if (payload) { return; }
      refresh();
      return;
    }
    if (action === 'settings-saved') { refresh(); }
  }

  // 与壳的页面骨架握手：视图切换、顶栏动作、统一刷新报告都从壳发过来；
  // 标题/徽标/状态反向上报。来源校验、消息分发与 ready 握手都在
  // /shell/chrome-client.js（内容页共用一份）。
  function bindHost() {
    window.ChromeClient.create({
      onView: function (name) {
        // 空视图按"没有要切的页面"处理，与收敛前的 `data.view` 真假判定一致
        if (name) { setPanel(name); }
      },
      onAction: applyHostAction,
      onMessage: function (data) {
        if (!data || data.type !== 'cubby:freshness') { return; }
        if (data.plugin && data.plugin !== 'group-mesh') { return; }
        if (!freshnessChanged(data.report)) { return; }
        refresh();
      }
    }).bind();
  }

  /** 切回前台：按全部共享根同步一次，共享根的用量/条目数在回来时就能更新。 */
  function bindLifecycle() {
    function startPolling() {
      lifecycleVisible = true;
      if (window.GroupMeshTun && typeof window.GroupMeshTun.startPolling === 'function') {
        window.GroupMeshTun.startPolling();
      }
      startStatusPolling();
    }
    function stopPolling() {
      lifecycleVisible = false;
      stopStatusPolling();
      if (window.GroupMeshTun && typeof window.GroupMeshTun.stopPolling === 'function') {
        window.GroupMeshTun.stopPolling();
      }
    }
    function onShow() {
      syncFreshness(true);
      startPolling();
    }
    function onHide() { stopPolling(); }
    function onDispose() { stopPolling(); }
    var lifecycle = window.PluginLifecycle;
    if (lifecycle && typeof lifecycle.onShow === 'function') {
      lifecycle.onShow(onShow);
      if (typeof lifecycle.onHide === 'function') { lifecycle.onHide(onHide); }
      if (typeof lifecycle.onDispose === 'function') { lifecycle.onDispose(onDispose); }
    } else if (typeof window.onShow === 'function' && typeof window.onHide === 'function') {
      window.onShow(onShow);
      window.onHide(onHide);
      if (typeof window.onDispose === 'function') { window.onDispose(onDispose); }
    }
    if (document && typeof document.addEventListener === 'function') {
      document.addEventListener('visibilitychange', function () {
        if (document.hidden) {
          stopStatusPolling();
        } else if (lifecycleVisible) {
          startStatusPolling();
        }
      });
    }
  }

  function init() {
    bind();
    bindHost();
    bindLifecycle();
    setPanel(state.panel);
    renderLoading();
    // 虚拟局域网分片（js/tun.js）：与远端分片一样只注入回调，装载期不碰 DOM。
    if (window.GroupMeshTun && typeof window.GroupMeshTun.init === 'function') {
      window.GroupMeshTun.init({
        call: call,
        toast: toast,
        escapeHtml: escapeHtml,
        formatSize: formatSize,
        onStatusChange: function () { renderSideSummary(); },
        onAfterAction: function () { refresh(); }
      });
    }
    // 远端分片（js/remote.js）：把本文件的能力注入进去，它自己不碰后端与提示。
    // 注入而非全局互引：装载期两者都不触碰 DOM（资源契约要求），运行时也只依赖
    // 这几个回调，因此分片可以独立测试。
    if (window.GroupMeshRemote && typeof window.GroupMeshRemote.init === 'function') {
      window.GroupMeshRemote.init({
        call: call,
        toast: toast,
        escapeHtml: escapeHtml,
        openModal: openModal,
        closeModal: closeModal,
        // 设备数由远端分片拿到后回报；壳读这个值渲染侧栏徽标
        onPeersLoaded: function (peers) {
          state.peersCount = peers && peers.length ? peers.length : 0;
          pushChrome();
        }
      });
    }
    refresh();
    startStatusPolling();
  }

  // 装载期绝不触碰 DOM：tests/js/plugin_asset_contract.mjs 用空 DOM 替身按声明顺序
  // 装载全部脚本，装载期取元素（getElementById(...).addEventListener）会直接抛错。
  // 本脚本由 index.html 末尾的 <script src> 同步装载，DOMContentLoaded 必在其后触发。
  document.addEventListener('DOMContentLoaded', init);
})();
