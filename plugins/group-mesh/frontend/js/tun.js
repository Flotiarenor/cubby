/**
 * group-mesh 插件的「虚拟局域网（TUN）」独立前端模块。
 *
 * 与 js/remote.js 一样采用纯净 IIFE：装载期不触碰 DOM，只暴露 window.GroupMeshTun。
 * 由 app.js 在 DOMContentLoaded 之后调用 init(deps) 注入 call / toast / escapeHtml /
 * formatSize / onStatusChange，再通过 refresh(rosterMembers) 读取 get_tun_status 并渲染。
 *
 * 四种界面状态：
 *   1. 运行中：daemon.available && daemon.running；
 *   2. 服务就绪未开启：daemon.available && !daemon.running；
 *   3. 守护进程未运行：!daemon.available；
 *   4. 错误态：调用失败或状态响应非法，就地横幅展示原因并给出重试入口。
 *
 * 页面可见且处于运行中时每 5 秒刷新一次状态，隐藏（壳生命周期或 document.hidden）
 * 时停止轮询；summary() 返回可并入壳状态栏的简短文本。
 */
window.GroupMeshTun = (function () {
  'use strict';

  var POLL_MS = 5000;
  var PEER_ONLINE_SECONDS = 180;

  /**
   * 取壳图标的标记；脱离壳单独打开调试时返回空串。
   * 图标名到标记的转换只走壳的 Icons.html()，插件不自己拼 SVG。
   */
  function gmIcon(name) {
    return window.Icons && window.Icons.html ? window.Icons.html(name) : '';
  }

  var state = {
    // init() 注入的依赖
    call: null,
    toast: null,
    escapeHtml: null,
    formatSize: null,
    onStatusChange: null,
    onAfterAction: null,
    // 后端状态与渲染阶段
    status: null,
    phase: 'loading',          // loading | ready | running | unavailable | error
    errorMessage: '',
    actionError: '',
    // 名单与下拉候选
    rosterMembers: [],
    rosterDevices: [],
    peerNames: {},
    // 本机网络角色（后端返回前使用兜底值）
    role: 'dynamic',
    busy: false,
    // 轮询
    pollEnabled: true,
    pollTimer: null,
    lifecycleVisible: true,
    documentHidden: false,
    requestSeq: 0,
    eventsBound: false,
    lifecycleBound: false
  };

  function el(id) { return document.getElementById(id); }

  function esc(text) {
    if (typeof state.escapeHtml === 'function') {
      return state.escapeHtml(text);
    }
    return String(text === null || text === undefined ? '' : text)
      .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
  }

  function toast(message, isError) {
    if (typeof state.toast === 'function') {
      state.toast(message, isError);
    }
  }

  function humanSize(bytes) {
    if (typeof state.formatSize === 'function') {
      return state.formatSize(bytes);
    }
    var value = Number(bytes || 0);
    if (!isFinite(value) || value <= 0) { return '0 B'; }
    var units = ['B', 'KiB', 'MiB', 'GiB', 'TiB'];
    var index = 0;
    while (value >= 1024 && index < units.length - 1) {
      value /= 1024;
      index += 1;
    }
    return (index === 0 ? String(Math.round(value)) : value.toFixed(1)) + ' ' + units[index];
  }

  function errorText(err) {
    if (!err) { return '未知错误'; }
    if (typeof err === 'string') { return err; }
    if (typeof err.message === 'string' && err.message) { return err.message; }
    if (typeof err.error === 'string' && err.error) { return err.error; }
    return String(err);
  }

  // ── 名单设备归一化（用于对端显示名） ───────────────────────────────────

  function deviceIdFromKey(key) {
    var text = typeof key === 'string' ? key.trim() : '';
    if (/^[0-9a-fA-F]{64}$/.test(text)) {
      return text.slice(0, 16).toLowerCase();
    }
    if (/^[A-Za-z0-9+/]{43}=?$/.test(text) && typeof window.atob === 'function') {
      try {
        var padded = text;
        while (padded.length % 4) { padded += '='; }
        var binary = window.atob(padded);
        var out = '';
        for (var i = 0; i < 8 && i < binary.length; i += 1) {
          var hex = binary.charCodeAt(i).toString(16);
          out += hex.length < 2 ? '0' + hex : hex;
        }
        return out;
      } catch (e) {
        return '';
      }
    }
    return '';
  }

  /**
   * 从 rosterMembers 里收集设备信息（用于对端显示名）。
   *
   * 优先读取后端 status.py 给出的 devices_detail（字段：pubkey / id / virtual_ip），
   * 兼容几种旧形状：成员带 device_keys / devices 列表、成员本身就是设备对象，
   * 以及带 device_vips / virtual_ips 映射的名单条目。
   */
  function collectDevices(members) {
    var devices = [];
    var seen = {};
    function add(key, name, virtualIp, explicitId) {
      var text = key === null || key === undefined ? '' : String(key).trim();
      if (!text || seen[text]) { return; }
      seen[text] = true;
      devices.push({
        key: text,
        id: explicitId ? String(explicitId) : deviceIdFromKey(text),
        name: name ? String(name) : '',
        virtual_ip: virtualIp ? String(virtualIp) : ''
      });
    }
    (Array.isArray(members) ? members : []).forEach(function (member) {
      if (!member || typeof member !== 'object') { return; }
      var before = devices.length;
      var memberName = member.name || member.device_name || member.principal_name || '';
      var vipMap = member.device_vips && typeof member.device_vips === 'object'
        ? member.device_vips : null;
      var detail = Array.isArray(member.devices_detail) ? member.devices_detail : null;
      var handled = 0;
      if (detail) {
        detail.forEach(function (item) {
          if (!item || typeof item !== 'object') { return; }
          var itemKey = item.pubkey || item.device_key || item.public_key ||
            item.device_pub || item.key || item.id || '';
          var itemId = item.id || item.device_id || '';
          var itemIp = item.virtual_ip ||
            (itemId && vipMap ? vipMap[itemId] : '') ||
            (itemKey && vipMap ? vipMap[itemKey] : '');
          if (!itemKey) { return; }
          add(itemKey, memberName || item.name || item.device_name || '', itemIp, itemId);
          handled += 1;
        });
      }
      var list = member.device_keys || member.devices || member.device_list;
      if (!handled && Array.isArray(list)) {
        list.forEach(function (item) {
          if (typeof item === 'string') {
            add(item, memberName, vipMap && vipMap[item]);
            return;
          }
          if (!item || typeof item !== 'object') { return; }
          var itemKey = item.device_key || item.public_key || item.device_pub ||
            item.key || item.device_id || '';
          var itemIp = item.virtual_ip || item.vip || item.allowed_ip ||
            (vipMap && itemKey ? vipMap[itemKey] : '');
          add(itemKey, item.name || item.device_name || memberName, itemIp,
            item.id || item.device_id || '');
        });
      }
      var directKey = member.device_key || member.public_key || member.device_pub || member.key;
      if (!handled && directKey) {
        add(directKey, memberName,
          member.virtual_ip || (vipMap && vipMap[directKey]) || '',
          member.id || member.device_id || '');
      } else if (!handled && member.device_id && !member.device_count) {
        add(member.device_id, memberName, member.virtual_ip || '', member.device_id);
      }
      // 名单条目没有暴露设备公钥时，退回主体标识让下拉至少能展示成员名；
      // 真正下发配置仍需要后端名单里的设备公钥。
      if (devices.length === before) {
        var fallbackKey = member.principal_id || member.pubkey || '';
        if (fallbackKey) {
          add(fallbackKey, memberName, member.virtual_ip || '');
        }
      }
    });
    return devices;
  }

  function buildPeerNames(devices) {
    var names = {};
    (devices || []).forEach(function (device) {
      if (device.id && device.name && !names[device.id]) {
        names[device.id] = device.name;
      }
    });
    return names;
  }

  // ── 时间与状态辅助 ──────────────────────────────────────────────────────

  function currentRole(status) {
    var local = (status && status.local) || {};
    if (local.role === 'hub' || local.role === 'dynamic') {
      return local.role;
    }
    return state.role === 'hub' ? 'hub' : 'dynamic';
  }

  function relativeTime(unixSeconds, nowSeconds) {
    var ts = Number(unixSeconds || 0);
    if (!isFinite(ts) || ts <= 0) { return '尚未握手'; }
    var now = typeof nowSeconds === 'number' ? nowSeconds : Math.floor(Date.now() / 1000);
    var diff = Math.max(0, Math.floor(now - ts));
    if (diff < 5) { return '刚刚'; }
    if (diff < 60) { return diff + ' 秒前'; }
    if (diff < 3600) { return Math.floor(diff / 60) + ' 分钟前'; }
    if (diff < 86400) { return Math.floor(diff / 3600) + ' 小时前'; }
    return Math.floor(diff / 86400) + ' 天前';
  }

  function isPeerOnline(peer) {
    var ts = Number((peer && peer.last_handshake_unix) || 0);
    if (!isFinite(ts) || ts <= 0) { return false; }
    return Math.floor(Date.now() / 1000) - ts <= PEER_ONLINE_SECONDS;
  }

  function statusErrorText(status) {
    if (!status || typeof status !== 'object') { return '读取虚拟局域网状态失败'; }
    if (status.error) { return String(status.error); }
    if (status.daemon && status.daemon.error) { return String(status.daemon.error); }
    if (!status.daemon) { return '虚拟局域网状态响应格式非法'; }
    return '读取虚拟局域网状态失败';
  }

  function phaseOf(status) {
    if (!status || typeof status !== 'object') { return 'error'; }
    if (status.success === false && status.error && !status.daemon) { return 'error'; }
    var daemon = status.daemon;
    if (!daemon || typeof daemon !== 'object') { return 'error'; }
    if (!daemon.available) { return 'unavailable'; }
    if (daemon.running) { return 'running'; }
    if (daemon.error) { return 'error'; }
    return 'ready';
  }

  function currentVirtualIp() {
    var status = state.status;
    if (!status) { return ''; }
    var daemon = status.daemon || {};
    var local = status.local || {};
    return String(daemon.virtual_ip || local.virtual_ip || '').trim();
  }

  function resolvePeerName(peer) {
    if (peer && peer.name) { return String(peer.name); }
    if (peer && peer.device_name) { return String(peer.device_name); }
    var id = String((peer && peer.device_id) || '').trim();
    if (id && state.peerNames[id]) { return state.peerNames[id]; }
    if (id) { return '设备 ' + id.slice(0, 12); }
    return '未知设备';
  }

  // ── 渲染基础 ────────────────────────────────────────────────────────────

  function setBadge(text, modifier) {
    var badge = el('tun-badge');
    if (!badge) { return; }
    badge.className = 'gm-badge ' + modifier;
    badge.textContent = text;
  }

  function setCardState(modifier) {
    var card = el('tun-card');
    if (!card) { return; }
    card.classList.remove('gm-card-ok', 'gm-card-warn', 'gm-card-error', 'gm-card-muted');
    if (modifier) { card.classList.add(modifier); }
  }

  function renderBanner(tone, html) {
    var banner = el('tun-banner');
    if (!banner) { return; }
    if (!html) {
      banner.hidden = true;
      banner.textContent = '';
      banner.className = 'gm-banner gm-banner-warn';
      return;
    }
    banner.hidden = false;
    banner.className = 'gm-banner gm-banner-' + tone;
    banner.innerHTML = html;
  }

  function renderActions(html) {
    var actions = el('tun-actions');
    if (actions) { actions.innerHTML = html || ''; }
  }

  function hidePeers() {
    var wrap = el('tun-peers-wrap');
    var body = el('tun-peers');
    if (wrap) { wrap.hidden = true; }
    if (body) { body.innerHTML = ''; }
  }

  function setActionsDisabled(disabled) {
    var actions = el('tun-actions');
    if (!actions || typeof actions.querySelectorAll !== 'function') { return; }
    Array.prototype.forEach.call(actions.querySelectorAll('button'), function (button) {
      button.disabled = !!disabled;
    });
  }

  function notifyStatus() {
    if (typeof state.onStatusChange !== 'function') { return; }
    try {
      state.onStatusChange(summary(), {
        phase: state.phase,
        running: state.phase === 'running',
        available: !!(state.status && state.status.daemon && state.status.daemon.available)
      });
    } catch (e) {
      // 状态上报是装饰，不拖累主流程
    }
  }

  // ── 各状态渲染 ──────────────────────────────────────────────────────────

  function renderLoading() {
    state.phase = 'loading';
    setBadge('检查中', 'gm-badge-muted');
    setCardState('');
    renderBanner('', '');
    var body = el('tun-body');
    if (body) {
      body.innerHTML = '<span class="gm-skeleton-line obx-skeleton"></span>' +
        '<span class="gm-skeleton-line obx-skeleton" style="width:72%"></span>';
    }
    renderActions('');
    hidePeers();
    syncPolling();
    notifyStatus();
  }

  function renderError(message) {
    state.phase = 'error';
    state.errorMessage = message || '读取虚拟局域网状态失败';
    setBadge('读取失败', 'gm-badge-danger');
    setCardState('gm-card-error');
    renderBanner('error',
      '<strong>无法读取虚拟局域网状态</strong>' +
      '<p>' + esc(state.errorMessage) + '</p>');
    var body = el('tun-body');
    if (body) {
      body.innerHTML = '<p class="gm-empty">读取状态失败，请检查协议内核与虚拟网卡服务后重试。</p>';
    }
    renderActions('<button type="button" class="btn btn-sm" data-tun-action="refresh">' +
      gmIcon('icon:refresh-cw') + '重试</button>');
    hidePeers();
    syncPolling();
    notifyStatus();
  }

  function renderUnavailable(status) {
    var service = (status && status.service) || {};
    var canInstall = !!(service && service.can_install);
    state.phase = 'unavailable';
    setBadge('服务未运行', 'gm-badge-warn');
    setCardState('gm-card-warn');
    if (state.actionError) {
      renderBanner('error',
        '<strong>未能完成服务配置</strong>' +
        '<p>' + esc(state.actionError) + '</p>');
    } else if (canInstall) {
      renderBanner('warn',
        '<strong>虚拟局域网服务未就绪</strong>' +
        '<p>虚拟局域网需要本机网络服务支持。点击右上角「一键安装并启动服务」即可自动配置' +
        '（仅需一次管理员授权）；不开启时原有文件共享照常可用。</p>');
    } else {
      renderBanner('warn',
        '<strong>虚拟局域网服务未就绪</strong>' +
        '<p>虚拟局域网需要本机网络服务支持，当前环境暂不支持一键安装；' +
        '不开启时原有文件共享照常可用。</p>');
    }
    var body = el('tun-body');
    if (body) {
      body.innerHTML = '<div class="gm-tun-idle">' +
        '<span class="gm-dot gm-dot-warn" aria-hidden="true"></span>' +
        '<span>虚拟局域网服务尚未就绪；原有文件共享照常可用。</span>' +
        '</div>';
    }
    var refreshButton = '<button type="button" class="btn btn-sm" data-tun-action="refresh"' +
      (state.busy ? ' disabled' : '') + '>' +
      gmIcon('icon:refresh-cw') + '重新检测</button>';
    if (canInstall) {
      renderActions(
        '<button type="button" class="btn btn-primary" data-tun-action="install"' +
        (state.busy ? ' disabled' : '') + '>' +
        gmIcon('icon:download') +
        (state.busy ? '正在安装并启动…' : '一键安装并启动服务') + '</button>' +
        refreshButton
      );
    } else {
      renderActions(refreshButton);
    }
    hidePeers();
    syncPolling();
    notifyStatus();
  }

  function renderRunning(status) {
    var daemon = status.daemon || {};
    var local = status.local || {};
    var ip = String(daemon.virtual_ip || local.virtual_ip || '').trim();
    var port = Number(daemon.listen_port || 0);
    var interfaceName = daemon.interface_name || '';
    var prefixLen = Number(daemon.prefix_len || 0);
    var peers = Array.isArray(daemon.peers) ? daemon.peers : [];

    state.phase = 'running';
    setBadge('运行中', 'gm-badge-ok');
    setCardState('gm-card-ok');
    if (state.actionError) {
      renderBanner('error', '<strong>操作失败</strong><p>' + esc(state.actionError) + '</p>');
    } else {
      renderBanner('', '');
    }

    var body = el('tun-body');
    if (body) {
      var ipRow = '<div class="gm-tun-ip-row">' +
        '<span class="gm-dot gm-dot-ok" aria-hidden="true"></span>' +
        '<div class="gm-tun-ip-block">' +
        '<span class="gm-tun-ip-label">本机虚拟 IP</span>' +
        (ip
          ? '<span class="gm-tun-ip">' + esc(ip) + '</span>'
          : '<span class="gm-tun-ip gm-tun-ip-empty">未分配虚拟 IP</span>') +
        '</div>' +
        (ip ? '<button type="button" class="btn btn-sm gm-tun-copy" data-tun-copy="' +
          esc(ip) + '" title="复制虚拟 IP" aria-label="复制虚拟 IP">复制</button>' : '') +
        '</div>';
      var meta = '<div class="gm-tun-meta">' +
        (interfaceName ? '<span class="gm-tun-meta-item"><span class="gm-tun-meta-label">接口</span>' +
          '<code>' + esc(interfaceName) + '</code></span>' : '') +
        '<span class="gm-tun-meta-item"><span class="gm-tun-meta-label">监听端口</span><code>' +
        esc(port > 0 ? String(port) : '未监听') + '</code></span>' +
        (prefixLen > 0 ? '<span class="gm-tun-meta-item"><span class="gm-tun-meta-label">前缀</span>' +
          '<code>/' + esc(String(prefixLen)) + '</code></span>' : '') +
        '<span class="gm-tun-meta-item"><span class="gm-tun-meta-label">对端</span>' +
        '<span>' + esc(String(peers.length)) + ' 个</span></span>' +
        '</div>';
      body.innerHTML = ipRow + meta + renderRoleControls(status) + renderRelayStatus(status);
    }

    renderActions('<button type="button" class="btn btn-sm btn-danger" data-tun-action="stop">' +
      gmIcon('icon:square') + '停止虚拟网</button>');
    renderPeers(peers);
    syncPolling();
    notifyStatus();
  }

  function renderPeers(peers) {
    var wrap = el('tun-peers-wrap');
    var body = el('tun-peers');
    if (!wrap || !body) { return; }
    wrap.hidden = false;
    if (!peers || !peers.length) {
      body.innerHTML = '<p class="gm-tun-peers-empty">还没有配置隧道对端：' +
        '等待团体名单中的其它设备加入虚拟局域网。</p>';
      return;
    }
    var now = Math.floor(Date.now() / 1000);
    body.innerHTML = peers.map(function (peer, index) {
      var peerId = String((peer && peer.device_id) || '').trim();
      var allowed = peer && Array.isArray(peer.allowed_ips) ? peer.allowed_ips : [];
      var ipsHtml = allowed.length
        ? allowed.map(function (raw) {
          var value = String(raw || '').trim();
          if (!value) { return ''; }
          var display = value.replace(/\/32$/, '').replace(/\/128$/, '');
          return '<button type="button" class="gm-tun-ip-pill" data-tun-copy="' +
            esc(display) + '" title="复制虚拟 IP" aria-label="复制虚拟 IP">' +
            esc(display) + '</button>';
        }).join('')
        : '<span class="gm-hint">未配置路由</span>';
      var psk = peer && peer.has_preshared_key
        ? '<span class="gm-badge gm-badge-psk" title="已配置预共享密钥">PSK</span>'
        : '';
      var online = isPeerOnline(peer);
      var handshake = relativeTime(peer && peer.last_handshake_unix, now);
      var rx = humanSize(peer && peer.rx_bytes);
      var tx = humanSize(peer && peer.tx_bytes);
      return '<div class="gm-tun-peer" style="--obx-i:' + String(index) + '">' +
        '<div class="gm-tun-peer-main">' +
        '<span class="gm-dot ' + (online ? 'gm-dot-ok' : 'gm-dot-idle') + '" aria-hidden="true"></span>' +
        '<div class="gm-tun-peer-ident">' +
        '<span class="gm-tun-peer-name">' + esc(resolvePeerName(peer)) + '</span>' +
        '<span class="gm-tun-peer-id" title="' + esc(peerId || '-') + '">' +
        esc(peerId || '-') + '</span>' +
        '</div>' +
        '</div>' +
        '<div class="gm-tun-peer-ips">' + ipsHtml + psk + '</div>' +
        '<div class="gm-tun-peer-stats">' +
        '<span class="gm-tun-peer-stat"><span class="gm-tun-stat-label">握手</span>' +
        esc(handshake) + '</span>' +
        '<span class="gm-tun-peer-stat"><span class="gm-tun-stat-label">RX</span>' +
        esc(rx) + '</span>' +
        '<span class="gm-tun-peer-stat"><span class="gm-tun-stat-label">TX</span>' +
        esc(tx) + '</span>' +
        '</div>' +
        '</div>';
    }).join('');
  }

  function renderRoleControls(status) {
    var role = currentRole(status);
    function option(value, name, desc) {
      var active = role === value;
      return '<button type="button" class="gm-tun-role' +
        (active ? ' gm-tun-role-active' : '') + '" data-tun-role="' + value +
        '" aria-pressed="' + (active ? 'true' : 'false') + '"' +
        (state.busy ? ' disabled' : '') + '>' +
        '<span class="gm-tun-role-name">' + esc(name) + '</span>' +
        '<span class="gm-tun-role-desc">' + esc(desc) + '</span>' +
        '</button>';
    }
    return '<div class="gm-tun-roles" role="group" aria-label="本机网络角色">' +
      '<span class="gm-tun-roles-title">本机网络角色</span>' +
      '<div class="gm-tun-role-options">' +
      option('dynamic', '普通节点（动态地址）', '自动经团内中继互通，无中继时尝试直连') +
      option('hub', '中继节点（Hub）', '本机有公网/稳定地址，开启后为团内其他成员转发流量') +
      '</div>' +
      '</div>';
  }

  function renderRelayStatus(status) {
    var role = currentRole(status);
    if (role === 'hub') {
      return '<div class="gm-tun-relay-status">' +
        '<span class="gm-dot gm-dot-ok" aria-hidden="true"></span>' +
        '<span>本机将作为团内中继节点，为其他成员转发流量</span>' +
        '</div>';
    }
    var hubs = status && Array.isArray(status.discovered_hubs)
      ? status.discovered_hubs : [];
    if (hubs.length) {
      var items = hubs.map(function (hub) {
        var name = (hub && (hub.name || hub.device_id)) || '未知中继';
        var ip = hub && hub.virtual_ip ? ' (' + String(hub.virtual_ip) + ')' : '';
        return esc(name) + esc(ip);
      });
      return '<div class="gm-tun-relay-status">' +
        '<span class="gm-dot gm-dot-ok" aria-hidden="true"></span>' +
        '<span>已自动发现团内中继：' + items.join('、') + '</span>' +
        '</div>';
    }
    return '<div class="gm-tun-relay-status gm-tun-relay-muted">' +
      '<span class="gm-dot gm-dot-idle" aria-hidden="true"></span>' +
      '<span>当前团内尚未设置中继节点，将尝试直连可达成员</span>' +
      '</div>';
  }

  function renderReady(status) {
    var local = (status && status.local) || {};
    var vip = String(local.virtual_ip || '').trim();
    var guidance = '';
    var guidanceShort = '请先加入团体并分配虚拟 IP';
    var guidanceTitle = '尚不能开启虚拟局域网';
    var canAssignVip = local.can_assign_vip === true;
    state.phase = 'ready';
    setBadge('未开启', 'gm-badge-muted');
    setCardState('gm-card-muted');

    if (state.actionError) {
      renderBanner('error', '<strong>操作失败</strong><p>' + esc(state.actionError) + '</p>');
    } else if (!vip) {
      if (local.in_roster && canAssignVip) {
        guidanceTitle = '尚未分配虚拟 IP';
        guidance = '首次开启将自动为团内设备分配虚拟 IP';
        guidanceShort = '首次开启将自动为团内设备分配虚拟 IP';
      } else if (local.in_roster) {
        guidanceTitle = '尚未分配虚拟 IP';
        guidance = '等待群主更新名单分配虚拟 IP';
        guidanceShort = '等待群主更新名单分配虚拟 IP';
      } else if (!local.device_id) {
        guidance = '本机还没有身份：请先在「本机身份」中创建身份并加入团体，' +
          '之后才能开启虚拟局域网。';
        guidanceShort = '请先创建身份并加入团体';
      } else {
        guidance = '本机设备不在当前团体名单中：请先加入或更新团体名单后再开启虚拟局域网。';
        guidanceShort = '请先加入或更新团体名单';
      }
      renderBanner('info', '<strong>' + esc(guidanceTitle) + '</strong>' +
        '<p>' + esc(guidance) + '</p>');
    } else {
      renderBanner('', '');
    }

    var body = el('tun-body');
    if (body) {
      var ipRow = '<div class="gm-tun-ip-row">' +
        '<span class="gm-dot gm-dot-idle" aria-hidden="true"></span>' +
        '<div class="gm-tun-ip-block">' +
        '<span class="gm-tun-ip-label">' + (vip ? '已分配虚拟 IP' : '虚拟 IP') + '</span>' +
        (vip
          ? '<span class="gm-tun-ip">' + esc(vip) + '</span>'
          : '<span class="gm-tun-ip gm-tun-ip-empty">尚未分配</span>') +
        '</div>' +
        (vip ? '<button type="button" class="btn btn-sm gm-tun-copy" data-tun-copy="' +
          esc(vip) + '" title="复制虚拟 IP" aria-label="复制虚拟 IP">复制</button>' : '') +
        '</div>';
      if (!vip) {
        ipRow += '<p class="gm-tun-guidance">尚未分配虚拟 IP：' + esc(guidanceShort) + '。</p>';
      }
      body.innerHTML = ipRow + renderRoleControls(status) + renderRelayStatus(status);
    }

    renderActions(
      '<button type="button" class="btn btn-primary" data-tun-action="start"' +
      (state.busy ? ' disabled' : '') + '>' +
      gmIcon('icon:play') + '开启虚拟局域网</button>' +
      '<button type="button" class="btn btn-sm" data-tun-action="uninstall"' +
      (state.busy ? ' disabled' : '') + '>卸载服务</button>'
    );
    hidePeers();
    syncPolling();
    notifyStatus();
  }

  function renderForStatus() {
    var status = state.status;
    if (!status) {
      if (state.phase === 'loading') {
        renderLoading();
        return;
      }
      renderError(state.actionError || state.errorMessage || '读取虚拟局域网状态失败');
      return;
    }
    var phase = phaseOf(status);
    if (phase === 'running') {
      renderRunning(status);
      return;
    }
    if (phase === 'ready') {
      renderReady(status);
      return;
    }
    if (phase === 'unavailable') {
      renderUnavailable(status);
      return;
    }
    renderError(state.actionError || statusErrorText(status));
  }

  // ── 轮询 ────────────────────────────────────────────────────────────────

  function shouldPoll() {
    return state.pollEnabled && state.lifecycleVisible && !state.documentHidden &&
      state.phase === 'running';
  }

  function stopTimer() {
    if (state.pollTimer) {
      clearInterval(state.pollTimer);
      state.pollTimer = null;
    }
  }

  function syncPolling() {
    if (!shouldPoll()) {
      stopTimer();
      return;
    }
    if (state.pollTimer) { return; }
    state.pollTimer = setInterval(function () {
      if (!shouldPoll()) {
        stopTimer();
        return;
      }
      refresh();
    }, POLL_MS);
  }

  function startPolling() {
    state.pollEnabled = true;
    syncPolling();
  }

  function stopPolling() {
    state.pollEnabled = false;
    stopTimer();
  }

  function summary() {
    if (state.phase === 'running') {
      var ip = currentVirtualIp();
      return ip ? '虚拟网 ' + ip : '虚拟网运行中';
    }
    if (state.phase === 'ready') { return '虚拟网未开启'; }
    if (state.phase === 'unavailable') { return '虚拟网服务未运行'; }
    if (state.phase === 'error') { return '虚拟网状态读取失败'; }
    return '虚拟网检查中';
  }

  // ── 动作 ────────────────────────────────────────────────────────────────

  function copyIp(text) {
    var value = String(text === null || text === undefined ? '' : text).trim();
    if (!value) {
      toast('没有可复制的虚拟 IP', true);
      return;
    }
    if (typeof navigator !== 'undefined' && navigator.clipboard &&
        typeof navigator.clipboard.writeText === 'function') {
      navigator.clipboard.writeText(value).then(function () {
        toast('已复制虚拟 IP');
      }, function () {
        toast('复制失败，请手动选择文本', true);
      });
      return;
    }
    toast('当前环境不支持自动复制，请手动选择文本', true);
  }

  function runAction(action, opts, successMessage) {
    if (state.busy) { return Promise.resolve(null); }
    state.busy = true;
    state.actionError = '';
    setActionsDisabled(true);
    var request;
    try {
      request = opts === undefined ? state.call(action) : state.call(action, opts);
    } catch (err) {
      request = Promise.reject(err);
    }
    return Promise.resolve(request).then(function (result) {
      state.busy = false;
      if (!result || result.success === false) {
        state.actionError = (result && result.error) || '虚拟局域网操作失败';
        renderForStatus();
        return result;
      }
      if (successMessage) { toast(successMessage); }
      return refresh().then(function (st) {
        if (typeof state.onAfterAction === 'function') { state.onAfterAction(); }
        return st;
      });
    }).catch(function (err) {
      state.busy = false;
      state.actionError = errorText(err);
      renderForStatus();
      return null;
    });
  }

  function startTunnel() {
    if (state.busy) { return Promise.resolve(null); }
    var role = currentRole(state.status);
    return runAction('start_tun', { local_role: role }, '虚拟局域网已开启');
  }

  function stopTunnel() {
    if (state.busy) { return Promise.resolve(null); }
    return runAction('stop_tun', undefined, '虚拟网已停止');
  }

  function setTunRole(role) {
    if (state.busy) { return Promise.resolve(null); }
    var nextRole = role === 'hub' ? 'hub' : 'dynamic';
    var status = state.status;
    var previous = currentRole(status);
    if (nextRole === previous &&
        status && status.local && status.local.role === nextRole) {
      return Promise.resolve(null);
    }
    state.busy = true;
    state.actionError = '';
    state.role = nextRole;
    if (status && status.local && typeof status.local === 'object') {
      status.local.role = nextRole;
    }
    renderForStatus();
    function complete() {
      state.busy = false;
      renderForStatus();
      if (typeof state.onAfterAction === 'function') {
        try { state.onAfterAction(); } catch (e) { /* 回调异常不拖累主流程 */ }
      }
    }
    var request;
    try {
      request = state.call('set_tun_role', { role: nextRole });
    } catch (err) {
      request = Promise.reject(err);
    }
    return Promise.resolve(request).then(function (result) {
      if (!result || result.success === false) {
        state.role = previous;
        if (status && status.local && typeof status.local === 'object') {
          status.local.role = previous;
        }
        state.actionError = (result && result.error) || '设置网络角色失败';
        complete();
        return result;
      }
      if (result.status && typeof result.status === 'object') {
        state.status = result.status;
        state.errorMessage = '';
      }
      if (result.sync && result.sync.success === false) {
        state.actionError = result.sync.error || '同步虚拟网络角色失败';
      } else {
        state.actionError = '';
      }
      complete();
      return result;
    }).catch(function (err) {
      state.role = previous;
      if (status && status.local && typeof status.local === 'object') {
        status.local.role = previous;
      }
      state.actionError = errorText(err);
      complete();
      return null;
    });
  }

  function installService() {
    if (state.busy) { return Promise.resolve(null); }
    state.busy = true;
    state.actionError = '';
    renderUnavailable(state.status);
    var request;
    try {
      request = state.call('install_tun_service');
    } catch (err) {
      request = Promise.reject(err);
    }
    return Promise.resolve(request).then(function (result) {
      state.busy = false;
      if (!result || result.success === false) {
        state.actionError = (result && result.error) || '安装虚拟网络服务失败';
        renderForStatus();
        return result;
      }
      toast('虚拟网络服务已就绪');
      var nextStatus = result && result.status;
      if (nextStatus && typeof nextStatus === 'object' &&
          (nextStatus.daemon || nextStatus.local || nextStatus.service)) {
        state.status = nextStatus;
        state.errorMessage = '';
        state.actionError = '';
        renderForStatus();
        if (typeof state.onAfterAction === 'function') { state.onAfterAction(); }
        return result;
      }
      return refresh().then(function (st) {
        if (typeof state.onAfterAction === 'function') { state.onAfterAction(); }
        return st;
      });
    }).catch(function (err) {
      state.busy = false;
      state.actionError = errorText(err);
      renderForStatus();
      return null;
    });
  }

  function uninstallService() {
    if (state.busy) { return Promise.resolve(null); }
    function proceed() {
      return runAction('uninstall_tun_service', undefined, '虚拟网络服务已卸载');
    }
    if (typeof window.confirmDialog === 'function') {
      return Promise.resolve(window.confirmDialog(
        '卸载虚拟网络服务后，虚拟局域网将不可用；原有文件共享不受影响。确定卸载？',
        { danger: true, okText: '卸载' }
      )).then(function (ok) {
        if (!ok) { return null; }
        return proceed();
      }).catch(function () {
        return null;
      });
    }
    return proceed();
  }

  // ── 取数 ────────────────────────────────────────────────────────────────

  function updateRoster(rosterMembers) {
    if (Array.isArray(rosterMembers)) {
      state.rosterMembers = rosterMembers;
    } else if (rosterMembers && typeof rosterMembers === 'object' &&
               Array.isArray(rosterMembers.members)) {
      state.rosterMembers = rosterMembers.members;
    }
    state.rosterDevices = collectDevices(state.rosterMembers);
    state.peerNames = buildPeerNames(state.rosterDevices);
  }

  function refresh(rosterMembers) {
    if (rosterMembers !== undefined) {
      updateRoster(rosterMembers);
    }
    if (typeof state.call !== 'function') {
      renderError('Bridge 不可用：请从格子铺壳内打开本页面');
      return Promise.resolve(null);
    }
    var seq = state.requestSeq + 1;
    state.requestSeq = seq;
    var request;
    try {
      request = state.call('get_tun_status');
    } catch (err) {
      request = Promise.reject(err);
    }
    return Promise.resolve(request).then(function (status) {
      if (seq !== state.requestSeq) { return status; }
      state.status = status && typeof status === 'object' ? status : null;
      state.errorMessage = '';
      state.actionError = '';
      renderForStatus();
      return status;
    }).catch(function (err) {
      if (seq !== state.requestSeq) { return null; }
      state.status = null;
      state.actionError = '';
      renderError(errorText(err));
      return null;
    });
  }

  // ── 事件与生命周期 ──────────────────────────────────────────────────────

  function findActionTarget(node, card) {
    var current = node;
    while (current && current !== card) {
      var action = '';
      var copy = null;
      var role = '';
      if (typeof current.getAttribute === 'function') {
        action = current.getAttribute('data-tun-action');
        copy = current.getAttribute('data-tun-copy');
        role = current.getAttribute('data-tun-role');
      }
      if (!action && current.dataset) {
        action = current.dataset.tunAction || '';
        if (copy === null || copy === undefined) {
          copy = current.dataset.tunCopy;
        }
        if (!role) { role = current.dataset.tunRole || ''; }
      }
      if (action) { return { action: action }; }
      if (role === 'dynamic' || role === 'hub') { return { role: role }; }
      if (copy !== null && copy !== undefined) {
        return { copy: copy };
      }
      current = current.parentNode || current.parentElement;
    }
    return null;
  }

  function bindEvents() {
    if (state.eventsBound) { return; }
    var card = el('tun-card');
    if (!card || typeof card.addEventListener !== 'function') { return; }
    state.eventsBound = true;
    card.addEventListener('click', function (event) {
      var found = findActionTarget(event && event.target, card);
      if (!found) { return; }
      if (typeof found.copy === 'string') {
        if (event && typeof event.preventDefault === 'function') { event.preventDefault(); }
        copyIp(found.copy);
        return;
      }
      if (found.role === 'dynamic' || found.role === 'hub') {
        setTunRole(found.role);
        return;
      }
      if (found.action === 'start') {
        startTunnel();
      } else if (found.action === 'stop') {
        stopTunnel();
      } else if (found.action === 'install') {
        installService();
      } else if (found.action === 'uninstall') {
        uninstallService();
      } else if (found.action === 'refresh') {
        refresh();
      }
    });
  }

  function bindLifecycle() {
    if (state.lifecycleBound) { return; }
    state.lifecycleBound = true;
    state.documentHidden = !!(document && document.hidden);
    function setVisible(visible) {
      state.lifecycleVisible = visible;
      syncPolling();
    }
    if (window.PluginLifecycle && typeof window.PluginLifecycle.onShow === 'function') {
      window.PluginLifecycle.onShow(function () { setVisible(true); });
      if (typeof window.PluginLifecycle.onHide === 'function') {
        window.PluginLifecycle.onHide(function () { setVisible(false); });
      }
      if (typeof window.PluginLifecycle.onDispose === 'function') {
        window.PluginLifecycle.onDispose(function () {
          state.lifecycleVisible = false;
          stopTimer();
        });
      }
    } else if (typeof window.onShow === 'function' && typeof window.onHide === 'function') {
      window.onShow(function () { setVisible(true); });
      window.onHide(function () { setVisible(false); });
      if (typeof window.onDispose === 'function') {
        window.onDispose(function () {
          state.lifecycleVisible = false;
          stopTimer();
        });
      }
    }
    if (document && typeof document.addEventListener === 'function') {
      document.addEventListener('visibilitychange', function () {
        state.documentHidden = !!document.hidden;
        syncPolling();
      });
    }
  }

  function init(deps) {
    deps = deps || {};
    if (typeof deps.call === 'function') { state.call = deps.call; }
    if (typeof deps.toast === 'function') { state.toast = deps.toast; }
    if (typeof deps.escapeHtml === 'function') { state.escapeHtml = deps.escapeHtml; }
    if (typeof deps.formatSize === 'function') { state.formatSize = deps.formatSize; }
    state.onStatusChange = typeof deps.onStatusChange === 'function'
      ? deps.onStatusChange : null;
    state.onAfterAction = typeof deps.onAfterAction === 'function'
      ? deps.onAfterAction : null;
    if (deps.rosterMembers !== undefined) {
      updateRoster(deps.rosterMembers);
    }
    state.pollEnabled = true;
    state.documentHidden = !!(document && document.hidden);
    state.lifecycleVisible = true;
    bindEvents();
    bindLifecycle();
    renderLoading();
    return Promise.resolve(null);
  }

  return {
    init: init,
    refresh: refresh,
    startPolling: startPolling,
    stopPolling: stopPolling,
    summary: summary
  };
})();
