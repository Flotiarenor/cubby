/**
 * group-mesh v2 三侧栏内容页主控制器。
 *
 * 与壳 PluginChrome 的职责分工：
 *   - 壳渲染空间图标轨（Sidebar 2）、可折叠频道导航（Sidebar 3）、顶栏动作与底部多行动作状态栏；
 *   - 本页通过 ChromeClient 上报 rail、brand、nav 徽标、actions 与 statusItems，
 *     并响应频道切换、图标轨空间切换、状态栏快捷按钮及顶栏动作；
 *   - 状态同步采用 wait_changed 单调版本号长轮询，页面隐藏时暂停长轮询。
 */
(function () {
  'use strict';

  function isWideViewport() {
    return typeof window !== 'undefined' && Number(window.innerWidth || 0) >= 780;
  }

  var state = {
    status: null,
    activeSpaceId: '',
    panel: 'overview',
    membersOpen: isWideViewport(),
    spaceHubTab: 'create',
    activePairOfferId: '',
    legacyDismissed: false,
    peersCount: 0,
    revision: null,
    epoch: null,
    visible: true,
    disposed: false,
    watchGeneration: 0,
    historyItems: []
  };

  var chromeClient = null;

  function el(id) {
    return document.getElementById(id);
  }

  function escapeHtml(text) {
    return String(text === null || text === undefined ? '' : text)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  function iconHtml(name) {
    if (window.Icons && typeof window.Icons.html === 'function') {
      var full = name.indexOf('icon:') === 0 ? name : ('icon:' + name);
      return window.Icons.html(full);
    }
    return '';
  }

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

  function pad2(n) {
    return n < 10 ? ('0' + n) : String(n);
  }

  function formatTime(unixSec) {
    if (!unixSec) { return '-'; }
    try {
      var d = new Date(Number(unixSec) * 1000);
      if (isNaN(d.getTime())) { return String(unixSec); }
      var now = new Date();
      var hhmm = pad2(d.getHours()) + ':' + pad2(d.getMinutes());
      if (d.getFullYear() === now.getFullYear()
          && d.getMonth() === now.getMonth()
          && d.getDate() === now.getDate()) {
        return '今天 ' + hhmm;
      }
      var mmdd = pad2(d.getMonth() + 1) + '-' + pad2(d.getDate());
      if (d.getFullYear() === now.getFullYear()) {
        return mmdd + ' ' + hhmm;
      }
      return d.getFullYear() + '-' + mmdd + ' ' + hhmm;
    } catch (_e) {
      return String(unixSec);
    }
  }

  function formatChannelName(channelId, rawName) {
    var cid = String(channelId || '');
    var name = String(rawName || '');
    if (cid === 'general' && (!name || name === 'general')) {
      return '综合';
    }
    return name || cid || '文字频道';
  }

  function shortKey(key) {
    var s = String(key || '');
    if (s.length <= 16) { return s; }
    return s.slice(0, 10) + '…' + s.slice(-6);
  }

  function avatarInitial(name) {
    var chars = Array.from(String(name || '').trim());
    return chars.length ? chars[0].toUpperCase() : '?';
  }

  function avatarHue(seed) {
    var text = String(seed || 'cubby');
    var hash = 0;
    for (var i = 0; i < text.length; i += 1) {
      hash = ((hash << 5) - hash + text.charCodeAt(i)) | 0;
    }
    return Math.abs(hash) % 360;
  }

  function toast(message) {
    if (window.Toast && typeof window.Toast.success === 'function') {
      window.Toast.success(message);
    }
  }

  function showError(message) {
    var banner = el('error-banner');
    var textNode = el('error-banner-text');
    if (!banner || !textNode) { return; }
    if (!message) {
      banner.hidden = true;
      textNode.textContent = '';
      return;
    }
    textNode.textContent = String(message);
    banner.hidden = false;
  }

  function confirmAction(message, isDanger) {
    if (typeof window.confirmDialog === 'function') {
      return window.confirmDialog(message, { danger: Boolean(isDanger) });
    }
    return Promise.resolve(true);
  }

  var lastModalOpen = false;

  function currentModalOpen() {
    return Boolean(document.querySelector('.modal.active'));
  }

  function syncModalOpen() {
    var open = currentModalOpen();
    if (open === lastModalOpen) { return; }
    lastModalOpen = open;
    if (chromeClient && typeof chromeClient.chrome === 'function') {
      chromeClient.chrome({ modalOpen: open });
    } else if (window.ChromeClient && typeof window.ChromeClient.post === 'function') {
      window.ChromeClient.post({ type: 'cubby:chrome', modalOpen: open });
    }
  }

  function closeAllModals() {
    var activeModals = document.querySelectorAll('.modal.active');
    for (var i = 0; i < activeModals.length; i += 1) {
      var node = activeModals[i];
      if (node.id) {
        closeModal(node.id);
      } else if (window.Shell && window.Shell.dialog && typeof window.Shell.dialog.close === 'function') {
        window.Shell.dialog.close(node);
        node.classList.remove('active');
      } else {
        node.classList.remove('active');
      }
    }
    syncModalOpen();
  }

  function openModal(id) {
    var node = el(id);
    if (!node) { return; }
    node.classList.add('active');
    if (window.Shell && window.Shell.dialog && typeof window.Shell.dialog.open === 'function') {
      window.Shell.dialog.open(node);
    }
    syncModalOpen();
  }

  function closeModal(id) {
    var node = el(id);
    if (!node) { return; }
    if (window.Shell && window.Shell.dialog && typeof window.Shell.dialog.close === 'function') {
      window.Shell.dialog.close(node);
    } else {
      node.classList.remove('active');
    }
    syncModalOpen();
  }

  function copyText(value, okLabel) {
    if (!value) { return; }
    if (navigator.clipboard && typeof navigator.clipboard.writeText === 'function') {
      navigator.clipboard.writeText(String(value)).then(function () {
        toast(okLabel || '已复制到剪贴板');
      }).catch(function () {
        toast(okLabel || '已复制');
      });
      return;
    }
    toast(okLabel || '已复制');
  }

  function call(method, args) {
    if (!window.Bridge || typeof window.Bridge.call !== 'function') {
      return Promise.reject(new Error('Bridge 不可用：请在格子铺主窗口中打开插件'));
    }
    return window.Bridge.call(method, args || {});
  }

  function localVirtualIp(st) {
    if (!st || !st.account || !st.roster || !Array.isArray(st.roster.members)) {
      return '';
    }
    var myDevKey = st.account.device_key || '';
    for (var i = 0; i < st.roster.members.length; i += 1) {
      var devs = st.roster.members[i].devices || [];
      for (var j = 0; j < devs.length; j += 1) {
        if (devs[j].device_key === myDevKey && devs[j].vip) {
          return String(devs[j].vip);
        }
      }
    }
    return '';
  }

  // ── 与壳 PluginChrome 同步三侧栏骨架 ──────────────────────────────────

  function sectionOf(panelName) {
    return document.querySelector('#gm-panels > .gm-panel[data-panel="' + panelName + '"]');
  }

  function currentViewId() {
    if (state.panel !== 'chat') { return state.panel; }
    var chatMod = window.GroupMeshChat;
    var activeId = chatMod && typeof chatMod.getActiveChannelId === 'function'
      ? chatMod.getActiveChannelId()
      : '';
    return 'chat:' + (activeId || 'general');
  }

  function baseHeadId() {
    var st = state.status;
    if (!st) { return ''; }
    if (st.space && Array.isArray(st.space.heads)) {
      if (st.space.heads.length === 1) { return String(st.space.heads[0] || ''); }
      return '';
    }
    if (st.roster && st.roster.head_id) { return String(st.roster.head_id); }
    return '';
  }

  function chatPanelMeta() {
    var chatMod = window.GroupMeshChat;
    var channel = chatMod && typeof chatMod.currentChannel === 'function'
      ? chatMod.currentChannel()
      : null;
    if (channel) {
      return {
        title: '# ' + formatChannelName(channel.channel_id, channel.name),
        sub: channel.topic || '成员私密签名频道'
      };
    }
    return { title: '# 文字频道', sub: '成员私密签名频道' };
  }

  function pushChrome() {
    if (!chromeClient) { return; }
    var st = state.status;
    var panelKey = state.panel === 'chat' ? 'chat' : state.panel;
    var section = sectionOf(panelKey);
    var title = section ? (section.getAttribute('data-title') || '团体组网') : '团体组网';
    var subtitle = section ? (section.getAttribute('data-sub') || '') : '';
    if (state.panel === 'chat') {
      var chatMeta = chatPanelMeta();
      title = chatMeta.title;
      subtitle = chatMeta.sub;
    }

    var spaces = (st && Array.isArray(st.spaces)) ? st.spaces : [];
    var activeSpace = (st && st.space) ? st.space : null;
    var acct = (st && st.account) ? st.account : { initialized: false };

    var badges = {};
    var navPatch = {};
    var servicesCount = (st && Array.isArray(st.services)) ? st.services.length : 0;
    var sharesCount = (st && Array.isArray(st.local_shares)) ? st.local_shares.length : 0;
    var pendingCount = (st && Array.isArray(st.pending_requests)) ? st.pending_requests.length : 0;
    var pairPending = (st && Array.isArray(st.pair_requests))
      ? st.pair_requests.filter(function (r) { return r.state === 'pending'; }).length
      : 0;
    var diagAttention = pairPending + (activeSpace && activeSpace.conflicted ? 1 : 0);

    if (servicesCount > 0) {
      badges.overview = String(servicesCount);
    }
    if (sharesCount + state.peersCount > 0) {
      badges.files = String(sharesCount + state.peersCount);
    }
    if (diagAttention > 0) {
      badges.diagnostics = String(diagAttention);
      navPatch.diagnostics = { badge: String(diagAttention), badgeVariant: 'danger' };
    }

    var chatMod = window.GroupMeshChat;
    if (chatMod && typeof chatMod.hasLoadedChannels === 'function' && chatMod.hasLoadedChannels()) {
      var channels = typeof chatMod.getChannels === 'function' ? chatMod.getChannels() : [];
      var visibleChannels = channels.filter(function (channel) {
        return channel && !channel.archived;
      });
      if (!visibleChannels.length) {
        visibleChannels = [{ channel_id: 'general', name: '综合', unread_count: 0 }];
      }
      var chatItems = visibleChannels.map(function (channel) {
        var item = {
          id: 'chat:' + channel.channel_id,
          label: formatChannelName(channel.channel_id, channel.name),
          icon: 'icon:file-text'
        };
        var unread = Number(channel.unread_count || 0);
        if (unread > 0) {
          item.badge = unread > 99 ? '99+' : String(unread);
          item.badgeVariant = 'danger';
        }
        return item;
      });
      var groupPatch = { items: chatItems };
      if (typeof chatMod.canManageChannels === 'function' && chatMod.canManageChannels()) {
        groupPatch.headerAction = { id: 'new-channel', icon: 'icon:plus', title: '新建频道' };
      }
      navPatch.text_channels = groupPatch;
    }

    var railItems = spaces.map(function (sp) {
      var dotState = 'idle';
      if (sp.conflicted) {
        dotState = 'error';
      } else if (sp.pending_count && sp.pending_count > 0) {
        dotState = 'warn';
      } else if (sp.tun_effective === true) {
        dotState = 'ok';
      } else if (sp.tun_effective === 'degraded') {
        dotState = 'warn';
      }
      var badgeVariant = 'default';
      var rBadge = '';
      if (sp.conflicted) {
        badgeVariant = 'danger';
        rBadge = '!';
      } else if (sp.pending_count && sp.pending_count > 0) {
        badgeVariant = 'danger';
        rBadge = String(sp.pending_count);
      } else if (Number(sp.unread_count || 0) > 0) {
        var unreadTotal = Number(sp.unread_count);
        rBadge = unreadTotal > 99 ? '99+' : String(unreadTotal);
        badgeVariant = 'default';
      }
      var cleanName = String(sp.name || '空间').trim();
      var item = {
        id: sp.id,
        label: cleanName + (sp.subnet ? (' · ' + sp.subnet) : ''),
        short: cleanName.slice(0, 2),
        statusDot: dotState,
        badgeVariant: badgeVariant
      };
      if (sp.icon) {
        item.icon = sp.icon.indexOf('icon:') === 0 ? sp.icon : ('icon:' + sp.icon);
      }
      if (rBadge) {
        item.badge = rBadge;
      }
      return item;
    });

    var brandTitle = activeSpace ? activeSpace.name : '团体组网';
    var brandSub = activeSpace
      ? (activeSpace.disbanded ? '已解散空间' : (activeSpace.subnet || '等待审批入册'))
      : (acct.initialized ? (acct.name || '选择或创建空间') : '未初始化账号');

    var myVip = localVirtualIp(st);
    var statusItems = [];
    var singleStatusText = '尚未初始化账号';
    var singleStatusState = 'idle';

    if (acct.initialized) {
      if (activeSpace) {
        var tunActions = [];
        var tunState = 'idle';
        var tunLine = '虚拟网未开启';
        var tunSub = myVip || activeSpace.subnet || activeSpace.name;
        if (activeSpace.tun_effective === 'conflict') {
          tunState = 'error';
          tunLine = '子网分叉冲突';
          tunSub = '虚拟网已停用';
        } else if (activeSpace.tun_effective === true) {
          tunState = 'ok';
          tunLine = '虚拟局域网已连接';
        } else if (activeSpace.tun_desired) {
          tunState = 'warn';
          tunLine = '等待虚拟网卡服务';
        } else if (myVip) {
          tunLine = '虚拟网未开启';
        }
        if (myVip) {
          tunActions.push({ id: 'copy-vip', label: '复制' });
        }
        if (st && st.capabilities && st.capabilities.can_toggle_tun) {
          tunActions.push({
            id: 'toggle-tun',
            label: activeSpace.tun_desired ? '断开' : '开启',
            variant: activeSpace.tun_desired ? 'default' : 'primary'
          });
        }
        statusItems.push({
          id: 'space-tun',
          text: tunLine,
          subtext: tunSub,
          state: tunState,
          actions: tunActions
        });
        singleStatusText = tunLine + (myVip ? (' · ' + myVip) : '') + (pendingCount ? (' · ' + pendingCount + ' 条待审批') : '');
        singleStatusState = tunState;
      } else {
        singleStatusText = acct.name + ' · 暂无空间';
      }

      statusItems.push({
        id: 'account-pq',
        text: (acct.name || '账号') + ' · ' + (acct.primary ? '主设备' : '从属设备'),
        subtext: '后量子控制面在线',
        state: (st && st.node && st.node.running) ? 'ok' : 'idle'
      });
    }

    var canInvite = Boolean(
      activeSpace && !activeSpace.disbanded && activeSpace.role !== 'pending'
    );

    window.ChromeClient.post({
      type: 'cubby:chrome',
      title: title,
      subtitle: subtitle,
      brand: { title: brandTitle, subtitle: brandSub },
      rail: acct.initialized ? {
        activeId: activeSpace ? activeSpace.id : '',
        items: railItems,
        footerAction: { id: 'add-space', label: '创建或加入空间', icon: 'icon:plus' }
      } : { activeId: '', items: [] },
      badges: badges,
      nav: navPatch,
      actions: {
        invite: { visible: Boolean(activeSpace), disabled: !canInvite },
        members: { visible: Boolean(activeSpace), active: state.membersOpen }
      },
      status: { text: singleStatusText, state: singleStatusState },
      statusItems: statusItems,
      modalOpen: currentModalOpen(),
      view: currentViewId(),
      freshness_scope: ''
    });
  }

  function applyPanelDom(panelName) {
    var content = el('gm-content');
    if (content) {
      content.classList.toggle('gm-content--chat-active', panelName === 'chat');
      content.setAttribute('data-active-panel', panelName);
    }
    var panels = document.querySelectorAll('#gm-panels > .gm-panel');
    for (var i = 0; i < panels.length; i += 1) {
      var isTarget = panels[i].getAttribute('data-panel') === panelName;
      if (isTarget) {
        panels[i].setAttribute('data-active', 'true');
      } else {
        panels[i].removeAttribute('data-active');
      }
    }
  }

  function resolveViewTarget(requestedView) {
    var raw = typeof requestedView === 'string' && requestedView ? requestedView : 'overview';
    var chatMod = window.GroupMeshChat;
    if (raw === 'chat') { raw = 'chat:general'; }
    if (raw.indexOf('chat:') === 0) {
      var cid = raw.slice(5) || 'general';
      if (!chatMod) { return 'overview'; }
      var loaded = typeof chatMod.hasLoadedChannels === 'function' && chatMod.hasLoadedChannels();
      if (!loaded) { return 'chat:' + cid; }
      if (typeof chatMod.isUsableChannel === 'function' && chatMod.isUsableChannel(cid)) {
        return 'chat:' + cid;
      }
      if (typeof chatMod.isUsableChannel === 'function' && chatMod.isUsableChannel('general')) {
        return 'chat:general';
      }
      return 'overview';
    }
    if (raw === 'overview' || raw === 'files' || raw === 'diagnostics') { return raw; }
    return 'overview';
  }

  function applyViewTarget(viewTarget) {
    if (viewTarget.indexOf('chat:') === 0) {
      var cid = viewTarget.slice(5) || 'general';
      state.panel = 'chat';
      applyPanelDom('chat');
      var chatMod = window.GroupMeshChat;
      if (chatMod && typeof chatMod.setActiveChannel === 'function') {
        var promise = chatMod.setActiveChannel(cid);
        if (promise && typeof promise.then === 'function') {
          promise.then(function () { pushChrome(); });
        }
      }
      return;
    }
    state.panel = viewTarget;
    applyPanelDom(viewTarget);
    if (viewTarget === 'diagnostics' && state.activeSpaceId) {
      loadSpaceHistory(state.activeSpaceId);
    }
  }

  function setPanel(panelName) {
    var requested = typeof panelName === 'string' && panelName ? panelName : 'overview';
    if (requested === 'chat') { requested = 'chat:general'; }
    if (requested.indexOf('chat:') !== 0 && requested !== 'overview'
        && requested !== 'files' && requested !== 'diagnostics') {
      requested = 'overview';
    }
    var target = resolveViewTarget(requested);
    applyViewTarget(target);
    pushChrome();
  }

  function onChatChannelsChanged() {
    if (state.panel === 'chat') {
      var chatMod = window.GroupMeshChat;
      var activeId = chatMod && typeof chatMod.getActiveChannelId === 'function'
        ? chatMod.getActiveChannelId()
        : '';
      var usable = Boolean(activeId && chatMod && typeof chatMod.isUsableChannel === 'function'
        && chatMod.isUsableChannel(activeId));
      if (!usable) {
        var fallback = (chatMod && typeof chatMod.isUsableChannel === 'function'
          && chatMod.isUsableChannel('general')) ? 'chat:general' : 'overview';
        applyViewTarget(fallback);
        pushChrome();
        return;
      }
      if (chatMod && typeof chatMod.setActiveChannel === 'function') {
        var promise = chatMod.setActiveChannel(activeId);
        if (promise && typeof promise.then === 'function') {
          promise.then(function () { pushChrome(); });
        }
      }
    }
    pushChrome();
  }

  // ── 渲染：顶部横幅、首屏引导、三频道与右侧成员侧栏 ────────────────────

  function renderBanners(st) {
    var legacyNode = el('legacy-banner');
    if (legacyNode) {
      legacyNode.hidden = !(st && st.legacy_unused && !state.legacyDismissed);
    }

    var pairBanner = el('pair-requests-banner');
    if (pairBanner) {
      var pairReqs = ((st && st.pair_requests) || []).filter(function (r) {
        return r.state === 'pending';
      });
      if (!pairReqs.length) {
        pairBanner.hidden = true;
        pairBanner.innerHTML = '';
      } else {
        pairBanner.hidden = false;
        pairBanner.innerHTML = '<div class="gm-banner-list">' + pairReqs.map(function (req) {
          return (
            '<div class="gm-banner-row">' +
              '<div>' +
                '<strong>新设备请求绑定到你的账号：' + escapeHtml(req.device_name) + '</strong>' +
                '<div class="gm-hint-inline gm-mono">设备指纹：' + escapeHtml(shortKey(req.device_key_fp)) +
                  ' · TLS：' + escapeHtml(shortKey(req.tls_fp)) + '</div>' +
              '</div>' +
              '<div class="gm-actions">' +
                '<button type="button" class="btn btn-sm btn-primary" data-confirm-pair="' + escapeHtml(req.offer_id) + '">确认绑定并入册</button>' +
                '<button type="button" class="btn btn-sm btn-danger" data-reject-pair="' + escapeHtml(req.offer_id) + '">拒绝</button>' +
              '</div>' +
            '</div>'
          );
        }).join('') + '</div>';
      }
    }

    var conflictBanner = el('conflict-banner');
    if (conflictBanner) {
      var conflict = st && st.conflicts;
      if (!conflict || !Array.isArray(conflict.heads) || conflict.heads.length < 2) {
        conflictBanner.hidden = true;
        conflictBanner.innerHTML = '';
      } else {
        var canResolve = Boolean(st.capabilities && st.capabilities.can_resolve_conflict);
        var headIdsJson = escapeHtml(JSON.stringify(conflict.heads.map(function (h) { return h.roster_id; })));
        conflictBanner.hidden = false;
        conflictBanner.innerHTML =
          '<div class="gm-banner-list">' +
            '<div><strong>空间名单出现并发分叉（' + conflict.heads.length + ' 个分支）</strong>' +
              '<div class="gm-hint-inline">分叉解决前，文件共享与网络准入已自动锁定至最近共同祖先（' +
              escapeHtml(String(conflict.lca_member_count)) + ' 名已确认成员），普通名单变更暂停。</div>' +
            '</div>' +
            conflict.heads.map(function (h) {
              var diffNotes = [];
              if (h.added_members && h.added_members.length) {
                diffNotes.push('新增：' + h.added_members.join('、'));
              }
              if (h.removed_members && h.removed_members.length) {
                diffNotes.push('移除：' + h.removed_members.join('、'));
              }
              if (h.announcement_changed) {
                diffNotes.push('修改了公告');
              }
              return (
                '<div class="gm-banner-row">' +
                  '<div>' +
                    '<span class="gm-mono">v' + escapeHtml(String(h.version)) + ' (' + escapeHtml(h.roster_id.slice(0, 10)) + ')</span>' +
                    ' · 由 <strong>' + escapeHtml(h.writer_name) + '</strong> 签发' +
                    (diffNotes.length ? (' · ' + escapeHtml(diffNotes.join('，'))) : '') +
                  '</div>' +
                  (canResolve
                    ? '<button type="button" class="btn btn-sm btn-primary"' +
                        ' data-resolve-head="' + escapeHtml(h.roster_id) + '"' +
                        ' data-expected-heads="' + headIdsJson + '">保留此分支并合并</button>'
                    : '<span class="gm-badge gm-badge-warn">等待群主合并</span>') +
                '</div>'
              );
            }).join('') +
          '</div>';
      }
    }

    var pendingBanner = el('pending-join-banner');
    if (pendingBanner) {
      var reqs = (st && st.pending_requests) || [];
      var canAct = Boolean(st && st.capabilities && (st.capabilities.can_approve || st.capabilities.can_reject));
      if (!reqs.length || !canAct) {
        pendingBanner.hidden = true;
        pendingBanner.innerHTML = '';
      } else {
        pendingBanner.hidden = false;
        pendingBanner.innerHTML = '<div class="gm-banner-list">' + reqs.map(function (item) {
          return (
            '<div class="gm-banner-row">' +
              '<div><strong>' + escapeHtml(item.name || item.device_name) + '</strong>' +
                '（设备：' + escapeHtml(item.device_name) + '）申请加入当前空间</div>' +
              '<div class="gm-actions">' +
                (st.capabilities.can_approve
                  ? '<button type="button" class="btn btn-sm btn-primary" data-approve-join="' + escapeHtml(item.device_key) + '">批准入团</button>'
                  : '') +
                (st.capabilities.can_reject
                  ? '<button type="button" class="btn btn-sm" data-reject-join="' + escapeHtml(item.device_key) + '">拒绝</button>'
                  : '') +
              '</div>' +
            '</div>'
          );
        }).join('') + '</div>';
      }
    }

    var joinBanner = el('join-wait-banner');
    if (joinBanner) {
      var j = st && st.join;
      var sp = st && st.space;
      if (!j || j.state === 'in_roster' || !sp) {
        joinBanner.hidden = true;
        joinBanner.innerHTML = '';
      } else {
        joinBanner.hidden = false;
        joinBanner.innerHTML =
          '<div class="gm-banner-row" style="width:100%">' +
            '<div><strong>正在等待「' + escapeHtml(sp.name) + '」审批入册</strong>' +
              '<div class="gm-hint-inline">状态：' + escapeHtml(j.state) +
                ' · 已尝试 ' + escapeHtml(String(j.attempts || 0)) + ' 次' +
                (j.last_error ? (' · ' + escapeHtml(j.last_error)) : '') +
              '</div>' +
            '</div>' +
            '<div class="gm-actions">' +
              '<button type="button" class="btn btn-sm btn-primary" id="btn-resend-join">重新发送申请</button>' +
              '<button type="button" class="btn btn-sm btn-danger" id="btn-cancel-pending-space">退出等待</button>' +
            '</div>' +
          '</div>';
      }
    }
  }

  function renderOnboarding(st) {
    var onboard = el('onboarding-stage');
    var workspace = el('workspace-stage');
    var body = el('onboarding-body');
    if (!onboard || !workspace || !body) { return false; }

    var acct = (st && st.account) || { initialized: false };
    var spaces = (st && st.spaces) || [];

    if (!acct.initialized) {
      onboard.hidden = false;
      workspace.hidden = true;
      body.innerHTML =
        '<div class="gm-hero-intro">' +
          '<h1>欢迎使用团体组网</h1>' +
          '<p>创建个人后量子账号后，系统会自动为你建立「我的设备」私人空间；你也可以通过配对码绑定已有账号，或从加密恢复包恢复主设备身份。</p>' +
        '</div>' +
        '<div class="gm-onboard-grid">' +
          '<section class="gm-card">' +
            '<div class="gm-card-title"><h2>创建新个人账号</h2></div>' +
            '<label class="gm-field"><span>你的昵称</span>' +
              '<input type="text" id="onboard-account-name" maxlength="60" placeholder="例如：阿泽">' +
            '</label>' +
            '<label class="gm-field"><span>本机设备名称（可选）</span>' +
              '<input type="text" id="onboard-device-name" maxlength="60" placeholder="例如：书房台式机">' +
            '</label>' +
            '<div class="gm-actions">' +
              '<button type="button" class="btn btn-primary" id="btn-create-account">创建账号并初始化</button>' +
            '</div>' +
          '</section>' +
          '<section class="gm-card">' +
            '<div class="gm-card-title"><h2>绑定已有账号或恢复身份</h2></div>' +
            '<label class="gm-field"><span>使用主设备生成的 5 分钟配对码（cubby-pair:...）</span>' +
              '<textarea id="onboard-pair-code" rows="2" placeholder="粘贴主设备显示的 cubby-pair: 配对码"></textarea>' +
            '</label>' +
            '<label class="gm-field"><span>本机设备名称（可选）</span>' +
              '<input type="text" id="onboard-pair-devname" maxlength="60" placeholder="例如：随身笔记本">' +
            '</label>' +
            '<div class="gm-actions">' +
              '<button type="button" class="btn" id="btn-submit-pair-device">请求配对绑定</button>' +
            '</div>' +
            '<hr style="border:none;border-top:1px solid var(--border);width:100%">' +
            '<label class="gm-field"><span>或粘贴加密恢复包 JSON / 恢复码</span>' +
              '<textarea id="onboard-recovery-payload" rows="2" placeholder="粘贴加密恢复包 JSON 或 cubby-rec1: 恢复码"></textarea>' +
            '</label>' +
            '<label class="gm-field"><span>恢复包解密口令（恢复码留空）</span>' +
              '<input type="password" id="onboard-recovery-pass" placeholder="输入导出恢复包时设置的口令">' +
            '</label>' +
            '<div class="gm-actions">' +
              '<button type="button" class="btn" id="btn-submit-recovery">恢复账号主设备</button>' +
            '</div>' +
          '</section>' +
        '</div>';
      return true;
    }

    if (!spaces.length) {
      onboard.hidden = false;
      workspace.hidden = true;
      body.innerHTML =
        '<div class="gm-hero-intro">' +
          '<h1>你好，' + escapeHtml(acct.name || '已就绪') + '</h1>' +
          '<p>你还没有加入任何空间。可以立即创建一个新空间，或粘贴好友发来的 <code>cubby:</code> 邀请码加入对方空间。</p>' +
        '</div>' +
        '<div class="gm-actions">' +
          '<button type="button" class="btn btn-primary" id="btn-onboard-open-create">创建新空间</button>' +
          '<button type="button" class="btn" id="btn-onboard-open-join">通过邀请码加入</button>' +
        '</div>';
      return true;
    }

    onboard.hidden = true;
    workspace.hidden = false;
    return false;
  }

  function roleBadgeInfo(role, disbanded) {
    if (disbanded) {
      return { cls: 'gm-badge gm-badge-danger', text: '已解散' };
    }
    if (role === 'owner') {
      return { cls: 'gm-badge gm-badge-owner', text: '群主' };
    }
    if (role === 'admin') {
      return { cls: 'gm-badge gm-badge-admin', text: '管理员' };
    }
    if (role === 'pending') {
      return { cls: 'gm-badge gm-badge-warn', text: '待审批' };
    }
    return { cls: 'gm-badge', text: '成员' };
  }

  function renderOverviewPanel(st) {
    var sp = st.space;
    if (!sp) { return; }
    var caps = st.capabilities || {};
    var nameEl = el('overview-space-name');
    if (nameEl) { nameEl.textContent = sp.name || '空间概览'; }

    var rBadge = el('overview-role-badge');
    if (rBadge) {
      var info = roleBadgeInfo(sp.role, sp.disbanded);
      rBadge.className = info.cls;
      rBadge.textContent = info.text;
    }

    var heroActions = el('overview-hero-actions');
    if (heroActions) {
      var btns = [];
      if (caps.can_edit_announcement) {
        btns.push('<button type="button" class="btn btn-sm" id="btn-edit-announcement">' + iconHtml('pencil') + ' 编辑公告</button>');
      }
      heroActions.innerHTML = btns.join('');
    }

    var tunStrip = el('overview-tun-strip');
    if (tunStrip) {
      var myVip = localVirtualIp(st);
      var tun = st.tun || { daemon: {}, service: {} };
      var statusBadge = '<span class="gm-badge gm-badge-muted">未开启</span>';
      if (sp.tun_effective === 'conflict') {
        statusBadge = '<span class="gm-badge gm-badge-danger">子网分叉停用</span>';
      } else if (sp.tun_effective === true) {
        statusBadge = '<span class="gm-badge gm-badge-ok">已连入虚拟网</span>';
      } else if (sp.tun_desired) {
        statusBadge = '<span class="gm-badge gm-badge-warn">等待守护进程</span>';
      }

      var tunRight = [];
      if (tun.service && tun.service.supported && !tun.daemon.available) {
        tunRight.push('<button type="button" class="btn btn-sm" data-install-tun="1">安装虚拟网卡服务</button>');
      }
      if (caps.can_toggle_tun) {
        tunRight.push(
          '<button type="button" class="btn ' + (sp.tun_desired ? 'btn-danger' : 'btn-primary') + ' gm-hero-toggle-btn" data-toggle-space-tun="1">' +
            (sp.tun_desired ? '停止虚拟局域网' : '开启虚拟局域网') +
          '</button>'
        );
      }

      tunStrip.innerHTML =
        '<div class="gm-hero-vip-block">' +
          '<div class="gm-hero-kicker">本机虚拟 IP（点击即复制）</div>' +
          (myVip
            ? '<button type="button" class="gm-hero-vip-btn" data-copy-text="' + escapeHtml(myVip) + '" title="点击复制虚拟 IP">' +
                '<span class="gm-mono">' + escapeHtml(myVip) + '</span>' +
                '<span class="gm-hero-copy-cue">复制</span>' +
              '</button>'
            : '<div class="gm-hero-vip-empty gm-mono">' + escapeHtml(sp.subnet || '尚未分配虚拟 IP') + '</div>') +
          '<div class="gm-tun-meta">' +
            statusBadge +
            (sp.subnet ? '<span class="gm-subnet-pill gm-mono">' + escapeHtml(sp.subnet) + '</span>' : '') +
            '<span class="gm-hint-inline">' + escapeHtml(String(sp.member_count || 0)) + ' 人 · ' +
              escapeHtml(String(sp.device_count || 0)) + ' 台已登记设备</span>' +
          '</div>' +
        '</div>' +
        '<div class="gm-hero-tun-actions">' + tunRight.join('') + '</div>';
    }

    var annEl = el('overview-announcement');
    if (annEl) {
      if (sp.announcement && sp.announcement.trim()) {
        annEl.className = 'gm-announcement';
        annEl.textContent = sp.announcement;
      } else {
        annEl.className = 'gm-announcement gm-announcement-empty';
        annEl.textContent = '暂无空间公告。群主或获授权的管理员可在此发布联机房间号、端口说明或团队通知。';
      }
    }

    var pubBtn = el('btn-open-publish-service');
    if (pubBtn) {
      pubBtn.disabled = !caps.can_publish_service;
    }
    var services = Array.isArray(st.services) ? st.services : [];
    var cntBadge = el('services-count-badge');
    if (cntBadge) {
      cntBadge.textContent = services.length + ' 项';
    }
    var svcBody = el('services-body');
    if (svcBody) {
      if (!services.length) {
        svcBody.innerHTML =
          '<div class="empty-state empty-state--inline">' +
            '<div class="empty-state-text">当前空间暂无已发布的在线服务</div>' +
            '<div class="empty-state-hint">成员可将本机开启的游戏联机服、HTTP 页面或 TCP 端口发布到这里，其他人点击即可复制虚拟网直连地址。</div>' +
          '</div>';
      } else {
        var kindLabels = { game: '游戏联机', http: '网页服务', tcp: 'TCP 服务', other: '其他' };
        svcBody.innerHTML = '<div class="gm-service-grid">' + services.map(function (svc) {
          var addr = (svc.vip || svc.host || '') + ':' + String(svc.port || '');
          return (
            '<div class="gm-service-item">' +
              '<div class="gm-service-top">' +
                '<span class="gm-service-name">' + escapeHtml(svc.name) + '</span>' +
                '<span class="gm-badge gm-badge-accent">' + escapeHtml(kindLabels[svc.kind] || svc.kind) + '</span>' +
              '</div>' +
              '<div class="gm-service-sub">' +
                '<span>设备：' + escapeHtml(svc.device_name) + '</span>' +
                '<button type="button" class="gm-vip-pill" data-copy-text="' + escapeHtml(addr) + '">' + escapeHtml(addr) + '</button>' +
              '</div>' +
              (svc.published
                ? '<div class="gm-actions"><button type="button" class="btn btn-sm btn-danger" data-withdraw-service="' + escapeHtml(svc.id) + '">撤回服务</button></div>'
                : '') +
            '</div>'
          );
        }).join('') + '</div>';
      }
    }
  }

  function protectorBadgeHtml(prot) {
    if (!prot) { return '<span class="gm-badge">未知</span>'; }
    var tier = typeof prot === 'string' ? prot : (prot.tier || prot.mode || '');
    if (tier === 'dpapi') {
      return '<span class="gm-badge gm-badge-ok">Windows DPAPI 用户级硬件加密</span>';
    }
    if (tier === 'passphrase') {
      return '<span class="gm-badge gm-badge-ok">Argon2id 环境变量口令加密</span>';
    }
    if (tier === 'keyring') {
      return '<span class="gm-badge gm-badge-ok">系统密钥环 (Keyring) 加密</span>';
    }
    if (tier === 'local_file') {
      return '<span class="gm-badge gm-badge-warn">无头模式本地权限文件 (0600) · 建议配置 CUBBY_SECRET_KEY</span>';
    }
    return '<span class="gm-badge">' + escapeHtml(String(tier)) + '</span>';
  }

  function renderDiagnosticsPanel(st) {
    var acct = st.account || {};
    var tun = st.tun || { daemon: {}, service: {}, local: {} };
    var node = st.node || {};
    var sp = st.space;
    var caps = st.capabilities || {};

    var acctActions = el('account-diag-actions');
    if (acctActions) {
      var abtns = [];
      if (caps.can_pair_devices) {
        abtns.push('<button type="button" class="btn btn-sm btn-primary" id="btn-open-pair-modal">绑定新设备</button>');
        abtns.push('<button type="button" class="btn btn-sm" id="btn-open-recovery-modal">导出恢复包</button>');
      }
      acctActions.innerHTML = abtns.join('');
    }

    var acctBody = el('account-diag-body');
    if (acctBody) {
      acctBody.innerHTML =
        '<div class="gm-kv">' +
          '<div class="gm-kv-key">账号昵称</div><div class="gm-kv-val">' + escapeHtml(acct.name || '-') + '</div>' +
          '<div class="gm-kv-key">本机角色</div><div class="gm-kv-val">' +
            (acct.primary ? '<span class="gm-badge gm-badge-owner">主设备 (Primary)</span>' : '<span class="gm-badge">从属设备 (Subordinate)</span>') +
            ' · ' + escapeHtml(acct.device_name || '-') + '</div>' +
          '<div class="gm-kv-key">本地密钥保护</div><div class="gm-kv-val">' + protectorBadgeHtml(acct.protector) + '</div>' +
          '<div class="gm-kv-key">控制面握手</div><div class="gm-kv-val"><span class="gm-badge gm-badge-ok">TLS 1.3 X25519MLKEM768 + ML-DSA-65</span></div>' +
          '<div class="gm-kv-key">监听端点</div><div class="gm-kv-val gm-mono">' + escapeHtml(node.listening || '未监听') + '</div>' +
          '<div class="gm-kv-key">设备标识</div><div class="gm-kv-val gm-mono">' + escapeHtml(acct.device_id || '-') + '</div>' +
        '</div>';
    }

    var tunActions = el('tun-diag-actions');
    if (tunActions) {
      var tbtns = [];
      if (tun.service && tun.service.supported) {
        if (!tun.service.installed && !tun.daemon.available) {
          tbtns.push('<button type="button" class="btn btn-sm btn-primary" data-install-tun="1">安装系统服务</button>');
        } else if (tun.service.installed) {
          tbtns.push('<button type="button" class="btn btn-sm btn-danger" id="btn-uninstall-tun">卸载系统服务</button>');
        }
      }
      tunActions.innerHTML = tbtns.join('');
    }

    var tunBody = el('tun-diag-body');
    if (tunBody) {
      var d = tun.daemon || {};
      var pqBadge = d.available
        ? (d.data_plane_pq
          ? '<span class="gm-badge gm-badge-ok">WireGuard + 后量子导出 PQ-PSK</span>'
          : '<span class="gm-badge gm-badge-muted">未建立活跃对端 PSK（待对端连入后注入）</span>')
        : '<span class="gm-badge gm-badge-muted">守护进程未运行</span>';
      tunBody.innerHTML =
        '<div class="gm-kv">' +
          '<div class="gm-kv-key">服务状态</div><div class="gm-kv-val">' + escapeHtml((tun.service && tun.service.status_text) || '-') + '</div>' +
          '<div class="gm-kv-key">虚拟网卡</div><div class="gm-kv-val gm-mono">' +
            escapeHtml(d.interface_name || 'cubby0') + ' · 已启用空间 ' + escapeHtml(String((tun.local && tun.local.active_spaces) || 0)) + ' 个</div>' +
          '<div class="gm-kv-key">数据面保护</div><div class="gm-kv-val">' + pqBadge + '</div>' +
          '<div class="gm-kv-key">节点转发角色</div><div class="gm-kv-val">' +
            escapeHtml((tun.local && tun.local.tun_role === 'hub') ? '中继节点 (Hub)' : '普通直连节点 (Dynamic)') + '</div>' +
        '</div>';
    }

    renderGovernanceCard(st, sp, caps);
  }

  function renderGovernanceCard(st, sp, caps) {
    var govActions = el('governance-actions');
    var govBody = el('governance-body');
    if (!govActions || !govBody) { return; }

    if (!sp) {
      govActions.innerHTML = '';
      govBody.innerHTML = '<div class="empty-state empty-state--inline"><div class="empty-state-text">未选择空间</div></div>';
      return;
    }

    var gbtns = [];
    if (st.account && st.account.primary && sp.role === 'owner' && !sp.disbanded) {
      gbtns.push('<button type="button" class="btn btn-sm btn-danger" id="btn-disband-space">解散空间</button>');
    } else {
      gbtns.push('<button type="button" class="btn btn-sm btn-danger" id="btn-leave-space">退出此空间</button>');
    }
    govActions.innerHTML = gbtns.join('');

    var blocks = [];

    if (caps.can_rotate_subnet) {
      blocks.push(
        '<div class="gm-gov-block">' +
          '<h3>虚拟子网轮换（当前：<code>' + escapeHtml(sp.subnet) + '</code> · 代次 #' + escapeHtml(String(sp.subnet_epoch || 0)) + '）</h3>' +
          '<div class="gm-hint">当成员本机物理网段与当前虚拟网段冲突时，可自动从三级私网池（100.64/10、10/8、172.16/12）切换空闲 /24 并重新分配全员虚拟 IP。</div>' +
          '<div class="gm-actions">' +
            '<input type="text" id="rotate-subnet-input" placeholder="留空自动挑选无冲突 /24，或手动指定合法 /24" style="min-width:260px;padding:5px 8px;border-radius:6px;border:1px solid var(--border);background:var(--bg-surface);color:var(--text-primary)">' +
            '<button type="button" class="btn btn-sm btn-primary" id="btn-rotate-subnet">轮换子网</button>' +
          '</div>' +
        '</div>'
      );
    }

    if (caps.can_set_admins && st.roster && st.policy) {
      var ownerAcct = st.policy.owner_account || '';
      var adminMap = {};
      (st.policy.admins || []).forEach(function (a) {
        adminMap[a.account_pub] = a.permissions || [];
      });
      var candidates = (st.roster.members || []).filter(function (m) {
        return m.account_pub && m.account_pub !== ownerAcct;
      });
      var permDefs = [
        ['announcement', '修改公告'],
        ['approve_join', '批准入团'],
        ['reject_join', '拒绝申请'],
        ['remove_member', '移除普通成员'],
        ['issue_auto_invite', '签发免审口令']
      ];
      if (candidates.length) {
        blocks.push(
          '<div class="gm-gov-block">' +
            '<h3>管理员权限委派（策略版本 v' + escapeHtml(String(st.policy.version || 1)) + '）</h3>' +
            candidates.map(function (m) {
              var curPerms = adminMap[m.account_pub] || [];
              return (
                '<div class="gm-row-item" data-admin-acct="' + escapeHtml(m.account_pub) + '">' +
                  '<div><strong>' + escapeHtml(m.name) + '</strong></div>' +
                  '<div class="gm-perm-checks">' +
                    permDefs.map(function (pd) {
                      var checked = curPerms.indexOf(pd[0]) >= 0 ? ' checked' : '';
                      return (
                        '<label class="gm-check">' +
                          '<input type="checkbox" data-perm-key="' + pd[0] + '"' + checked + '>' +
                          '<span>' + pd[1] + '</span>' +
                        '</label>'
                      );
                    }).join('') +
                  '</div>' +
                '</div>'
              );
            }).join('') +
            '<div class="gm-actions" style="margin-top:8px">' +
              '<button type="button" class="btn btn-sm btn-primary" id="btn-save-admins">保存管理员策略</button>' +
            '</div>' +
          '</div>'
        );
      }
    }

    govBody.innerHTML = blocks.join('');
    renderHistoryList();
  }

  function loadSpaceHistory(spaceId) {
    if (!spaceId) { return; }
    call('get_space_history', { space_id: spaceId }).then(function (res) {
      if (res && res.success !== false && state.activeSpaceId === spaceId) {
        state.historyItems = res.history || [];
        renderHistoryList();
      }
    }).catch(function () {});
  }

  function renderHistoryList() {
    var box = el('history-body');
    if (!box) { return; }
    if (!state.historyItems.length) {
      box.innerHTML = '';
      return;
    }
    box.innerHTML =
      '<div class="gm-hint">空间名单 DAG 签名提交历史（最近 ' + Math.min(12, state.historyItems.length) + ' 条）：</div>' +
      state.historyItems.slice(0, 12).map(function (h) {
        return (
          '<div class="gm-row-item">' +
            '<div>' +
              '<strong class="gm-mono">v' + escapeHtml(String(h.version)) + '</strong> ' +
              '<span class="gm-mono">' + escapeHtml(String(h.roster_id).slice(0, 12)) + '</span> ' +
              (h.is_head ? '<span class="gm-badge gm-badge-accent">当前 Head</span> ' : '') +
              (h.resolution ? '<span class="gm-badge gm-badge-ok">冲突合并节点</span> ' : '') +
              '<span class="gm-hint-inline">网段 ' + escapeHtml(h.subnet) + ' · 策略 v' + escapeHtml(String(h.policy_version)) + '</span>' +
            '</div>' +
            '<span class="gm-hint-inline">' + escapeHtml(formatTime(h.created_at)) + '</span>' +
          '</div>'
        );
      }).join('');
  }

  function renderMemberDrawer(st) {
    var drawer = el('member-drawer');
    var titleEl = el('member-drawer-title');
    var body = el('member-drawer-body');
    if (!drawer || !body) { return; }

    var sp = st && st.space;
    if (!state.membersOpen || !sp || !st.roster) {
      drawer.hidden = true;
      return;
    }
    drawer.hidden = false;
    var members = st.roster.members || [];
    var deviceCount = 0;
    members.forEach(function (member) {
      deviceCount += Array.isArray(member.devices) ? member.devices.length : 0;
    });
    if (titleEl) {
      titleEl.textContent = '成员 · ' + members.length + ' 人 / ' + deviceCount + ' 台';
    }

    var policy = st.policy || {};
    var ownerAcct = policy.owner_account || '';
    var adminSet = {};
    (policy.admins || []).forEach(function (a) { adminSet[a.account_pub] = true; });
    var myAcct = (st.account && st.account.account_pub) || '';
    var myDev = (st.account && st.account.device_key) || '';
    var canRemove = Boolean(st.capabilities && st.capabilities.can_remove_member);

    body.innerHTML =
      '<div class="gm-drawer-note">成员 / 已登记设备 + 虚拟 IP：仅列出空间名单已登记的设备，不表示设备实时可达或已连接。</div>' +
      '<div class="gm-member-list">' +
      members.map(function (m) {
      var mName = String(m.name || '成员');
      var mRole = m.account_pub === ownerAcct ? 'owner' : (adminSet[m.account_pub] ? 'admin' : 'member');
      var bInfo = roleBadgeInfo(mRole, false);
      var hue = avatarHue(m.account_pub || mName);
      var allowRemovePerson = canRemove && (
        sp.role === 'owner'
          ? (m.account_pub !== ownerAcct || (m.devices || []).length > 1)
          : (mRole === 'member')
      );
      return (
        '<div class="gm-person-group">' +
          '<div class="gm-person-head">' +
            '<span class="gm-avatar-sm" aria-hidden="true" style="--gm-hue:' + hue + '">' + escapeHtml(avatarInitial(mName)) + '</span>' +
            '<span class="gm-person-name">' + escapeHtml(mName) + (m.account_pub === myAcct ? '<span class="gm-self-tag">我</span>' : '') + '</span>' +
            '<span class="' + bInfo.cls + ' gm-role-chip">' + bInfo.text + '</span>' +
          '</div>' +
          '<div class="gm-device-list">' +
          (m.devices || []).map(function (d) {
            var isSelfDev = d.device_key === myDev;
            return (
              '<div class="gm-device-item">' +
                '<div class="gm-device-meta">' +
                  '<span class="gm-device-name">' + escapeHtml(d.device_name || '设备') + (isSelfDev ? ' · 本机' : '') + '</span>' +
                  (d.vip
                    ? '<button type="button" class="gm-vip-pill gm-vip-pill--ghost" data-copy-text="' + escapeHtml(d.vip) + '" title="点击复制虚拟 IP">' + escapeHtml(d.vip) + '</button>'
                    : '') +
                '</div>' +
                (allowRemovePerson && !isSelfDev
                  ? '<button type="button" class="btn btn-sm btn-danger gm-device-remove" data-remove-device="' + escapeHtml(d.device_key) + '" aria-label="移除设备">移除</button>'
                  : '') +
              '</div>'
            );
          }).join('') +
          '</div>' +
        '</div>'
      );
    }).join('') + '</div>';
  }

  function renderAll() {
    var st = state.status;
    if (!st) { return; }
    renderBanners(st);
    var inOnboarding = renderOnboarding(st);
    if (!inOnboarding && st.space) {
      renderOverviewPanel(st);
      renderDiagnosticsPanel(st);
      renderMemberDrawer(st);
      if (window.GroupMeshFiles) {
        window.GroupMeshFiles.setSpaceContext(st.space.id, st.local_shares || []);
      }
      if (window.GroupMeshChat) {
        window.GroupMeshChat.setSpaceContext(st.space.id);
      }
      if (window.GroupMeshLan) {
        window.GroupMeshLan.setStatus(st);
      }
    } else {
      renderMemberDrawer(null);
      if (window.GroupMeshChat) {
        window.GroupMeshChat.setSpaceContext('');
      }
      if (window.GroupMeshLan) {
        window.GroupMeshLan.setStatus(st);
      }
    }
    pushChrome();
  }

  // ── 状态刷新与单调版本号 `wait_changed` 长轮询 ─────────────────────────

  function refresh(explicitSpaceId) {
    var targetSid = typeof explicitSpaceId === 'string' ? explicitSpaceId : state.activeSpaceId;
    return call('get_status', targetSid ? { space_id: targetSid } : {}).then(function (res) {
      if (!res || res.success === false) {
        showError((res && res.error) || '读取组网状态失败');
        return;
      }
      state.status = res;
      state.activeSpaceId = (res.space && res.space.id) ? res.space.id : '';
      if (typeof res.revision === 'number') {
        state.revision = res.revision;
      }
      if (typeof res.epoch === 'string') {
        state.epoch = res.epoch;
      }
      renderAll();
      if (state.panel === 'diagnostics' && state.activeSpaceId) {
        loadSpaceHistory(state.activeSpaceId);
      }
    }).catch(function (err) {
      showError(String(err));
    });
  }

  function startWatchLoop() {
    if (!state.visible || state.disposed) { return; }
    state.watchGeneration += 1;
    var gen = state.watchGeneration;

    function step() {
      if (!state.visible || state.disposed || gen !== state.watchGeneration) {
        return;
      }
      call('wait_changed', {
        since_revision: state.revision,
        epoch: state.epoch,
        timeout_s: 15
      }).then(function (res) {
        if (!state.visible || state.disposed || gen !== state.watchGeneration) {
          return;
        }
        if (res && res.closed) {
          return;
        }
        if (res && res.changed) {
          state.revision = res.revision;
          state.epoch = res.epoch;
          return refresh().then(function () {
            setTimeout(step, 80);
          });
        }
        setTimeout(step, 120);
      }).catch(function () {
        if (!state.visible || state.disposed || gen !== state.watchGeneration) {
          return;
        }
        setTimeout(step, 2500);
      });
    }

    setTimeout(step, 200);
  }

  function stopWatchLoop() {
    state.watchGeneration += 1;
  }

  function freshnessChanged(report) {
    if (!report || typeof report !== 'object') { return false; }
    if (report.action === 'skip') { return false; }
    if (report.action === 'verify') { return true; }
    var added = Number(report.added || 0);
    var changed = Number(report.changed || 0);
    var removed = Number(report.removed || 0);
    var newDirs = Array.isArray(report.new_dirs) ? report.new_dirs.length : Number(report.new_dirs || 0);
    var vanishedDirs = Array.isArray(report.vanished_dirs) ? report.vanished_dirs.length : Number(report.vanished_dirs || 0);
    return (added + changed + removed + newDirs + vanishedDirs) > 0;
  }

  // ── 弹窗与交互动作处理 ─────────────────────────────────────────────────

  function openSpaceHub(tab) {
    state.spaceHubTab = tab === 'join' ? 'join' : 'create';
    var isCreate = state.spaceHubTab === 'create';
    if (el('pane-create-space')) { el('pane-create-space').hidden = !isCreate; }
    if (el('pane-join-space')) { el('pane-join-space').hidden = isCreate; }
    if (el('tab-create-space')) {
      el('tab-create-space').className = isCreate ? 'gm-seg-btn is-active' : 'gm-seg-btn';
      el('tab-create-space').setAttribute('aria-selected', isCreate ? 'true' : 'false');
    }
    if (el('tab-join-space')) {
      el('tab-join-space').className = !isCreate ? 'gm-seg-btn is-active' : 'gm-seg-btn';
      el('tab-join-space').setAttribute('aria-selected', !isCreate ? 'true' : 'false');
    }
    openModal('space-hub-modal');
  }

  function openInviteDialog() {
    var st = state.status;
    if (!st || !st.space) { return; }
    var canAuto = Boolean(st.capabilities && st.capabilities.can_issue_auto);
    if (el('invite-auto-wrap')) { el('invite-auto-wrap').hidden = !canAuto; }
    if (el('invite-auto-checkbox')) { el('invite-auto-checkbox').checked = false; }
    if (el('invite-uses-wrap')) { el('invite-uses-wrap').hidden = true; }
    if (el('invite-output-text')) { el('invite-output-text').value = '正在生成…'; }
    openModal('invite-modal');
    generateInviteCode();
  }

  function generateInviteCode() {
    if (!state.activeSpaceId) { return; }
    var autoApprove = Boolean(el('invite-auto-checkbox') && el('invite-auto-checkbox').checked);
    var ttl = Number((el('invite-ttl-input') && el('invite-ttl-input').value) || 60);
    var maxUses = Number((el('invite-max-uses') && el('invite-max-uses').value) || 8);
    call('get_invite', {
      space_id: state.activeSpaceId,
      auto_approve: autoApprove,
      ttl_minutes: ttl,
      max_uses: maxUses
    }).then(function (res) {
      if (!res || res.success === false) {
        showError((res && res.error) || '生成邀请码失败');
        closeModal('invite-modal');
        return;
      }
      if (el('invite-output-text')) {
        el('invite-output-text').value = res.invite || '';
      }
    }).catch(function (err) {
      showError(String(err));
    });
  }

  function toggleCurrentSpaceTun() {
    var st = state.status;
    if (!st || !st.space) { return; }
    var desired = !st.space.tun_desired;
    call('set_space_tun', { space_id: st.space.id, enabled: desired }).then(function (res) {
      if (!res || res.success === false) {
        showError((res && res.error) || '切换虚拟局域网状态失败');
        return;
      }
      toast(desired ? '已开启当前空间虚拟局域网' : '已断开当前空间虚拟局域网');
      refresh();
    }).catch(function (err) { showError(String(err)); });
  }

  function handleHostAction(action, payload) {
    if (action === 'refresh') {
      if (payload && payload.report && !freshnessChanged(payload.report)) {
        return;
      }
      refresh();
      return;
    }
    if (action === 'settings-saved') {
      refresh();
      return;
    }
    if (action === 'invite') {
      openInviteDialog();
      return;
    }
    if (action === 'members') {
      state.membersOpen = !state.membersOpen;
      renderMemberDrawer(state.status);
      pushChrome();
      return;
    }
    if (action === 'chrome:rail-select') {
      var sid = (payload && typeof payload === 'object' && payload.id) ? String(payload.id) : '';
      if (sid && sid !== state.activeSpaceId) {
        state.activeSpaceId = sid;
        refresh(sid);
      }
      return;
    }
    if (action === 'chrome:rail-footer') {
      openSpaceHub('create');
      return;
    }
    if (action === 'chrome:status-action') {
      var aid = (payload && typeof payload === 'object' && payload.actionId) ? String(payload.actionId) : '';
      if (aid === 'toggle-tun') {
        toggleCurrentSpaceTun();
      } else if (aid === 'copy-vip') {
        copyText(localVirtualIp(state.status), '已复制本机虚拟 IP');
      }
      return;
    }
    if (action === 'chrome:nav-action') {
      var navActionId = (payload && typeof payload === 'object' && payload.actionId)
        ? String(payload.actionId)
        : '';
      if (navActionId === 'new-channel' && window.GroupMeshChat
          && typeof window.GroupMeshChat.openCreateChannelDialog === 'function') {
        window.GroupMeshChat.openCreateChannelDialog();
      }
      return;
    }
    if (action === 'chrome:modal-close') {
      closeAllModals();
    }
  }

  function bindDomEvents() {
    var dismissErr = el('btn-dismiss-error');
    if (dismissErr) {
      dismissErr.addEventListener('click', function () { showError(''); });
    }
    var dismissLegacy = el('btn-dismiss-legacy');
    if (dismissLegacy) {
      dismissLegacy.addEventListener('click', function () {
        state.legacyDismissed = true;
        if (el('legacy-banner')) { el('legacy-banner').hidden = true; }
      });
    }

    var closeMembers = el('btn-close-members');
    if (closeMembers) {
      closeMembers.addEventListener('click', function () {
        state.membersOpen = false;
        renderMemberDrawer(state.status);
        pushChrome();
      });
    }

    // 同步对话框自身关闭（Esc / 点击 iframe 内遮罩）回壳遮罩状态
    document.addEventListener('modal:close', function () {
      window.setTimeout(syncModalOpen, 0);
    });
    if (typeof MutationObserver === 'function') {
      var modalNodes = document.querySelectorAll('.modal');
      var modalObserver = new MutationObserver(function () { syncModalOpen(); });
      for (var mi = 0; mi < modalNodes.length; mi += 1) {
        modalObserver.observe(modalNodes[mi], { attributes: true, attributeFilter: ['class'] });
      }
    }

    // 创建/加入空间弹窗
    if (el('tab-create-space')) {
      el('tab-create-space').addEventListener('click', function () { openSpaceHub('create'); });
    }
    if (el('tab-join-space')) {
      el('tab-join-space').addEventListener('click', function () { openSpaceHub('join'); });
    }
    if (el('btn-cancel-space-hub')) {
      el('btn-cancel-space-hub').addEventListener('click', function () { closeModal('space-hub-modal'); });
    }
    if (el('btn-submit-space-hub')) {
      el('btn-submit-space-hub').addEventListener('click', function () {
        if (state.spaceHubTab === 'create') {
          var sname = (el('create-space-name') && el('create-space-name').value || '').trim();
          var ssub = (el('create-space-subnet') && el('create-space-subnet').value || '').trim();
          var payload = { name: sname };
          if (ssub) { payload.subnet = ssub; }
          call('create_space', payload).then(function (res) {
            if (!res || res.success === false) {
              showError((res && res.error) || '创建空间失败');
              return;
            }
            if (el('create-space-name')) { el('create-space-name').value = ''; }
            if (el('create-space-subnet')) { el('create-space-subnet').value = ''; }
            closeModal('space-hub-modal');
            toast('已创建空间：' + sname);
            state.activeSpaceId = res.space_id || '';
            refresh(state.activeSpaceId);
          }).catch(function (err) { showError(String(err)); });
        } else {
          var inv = (el('join-space-invite') && el('join-space-invite').value || '').trim();
          call('join_space', { invite: inv }).then(function (res) {
            if (!res || res.success === false) {
              showError((res && res.error) || '加入空间失败');
              return;
            }
            if (el('join-space-invite')) { el('join-space-invite').value = ''; }
            closeModal('space-hub-modal');
            var jstate = (res.join && res.join.state) || 'pending';
            toast(jstate === 'in_roster' ? '已自动验签加入空间' : '已发送入团申请，等待审批');
            state.activeSpaceId = res.space_id || '';
            refresh(state.activeSpaceId);
          }).catch(function (err) { showError(String(err)); });
        }
      });
    }

    // 邀请码弹窗
    if (el('invite-auto-checkbox')) {
      el('invite-auto-checkbox').addEventListener('change', function () {
        if (el('invite-uses-wrap')) {
          el('invite-uses-wrap').hidden = !el('invite-auto-checkbox').checked;
        }
        generateInviteCode();
      });
    }
    if (el('btn-generate-invite')) {
      el('btn-generate-invite').addEventListener('click', generateInviteCode);
    }
    if (el('btn-close-invite')) {
      el('btn-close-invite').addEventListener('click', function () { closeModal('invite-modal'); });
    }
    if (el('btn-copy-invite')) {
      el('btn-copy-invite').addEventListener('click', function () {
        copyText(el('invite-output-text') && el('invite-output-text').value, '已复制空间邀请码');
      });
    }

    // 空间公告弹窗
    if (el('btn-close-announcement')) {
      el('btn-close-announcement').addEventListener('click', function () { closeModal('announcement-modal'); });
    }
    if (el('btn-save-announcement')) {
      el('btn-save-announcement').addEventListener('click', function () {
        var st = state.status;
        if (!st || !st.space) { return; }
        var patch = {
          space_id: st.space.id,
          announcement: (el('edit-announcement-input') && el('edit-announcement-input').value) || ''
        };
        if (st.space.role === 'owner' && el('edit-space-name-input')) {
          var newName = el('edit-space-name-input').value.trim();
          if (newName && newName !== st.space.name) {
            patch.name = newName;
          }
        }
        call('update_space_meta', patch).then(function (res) {
          if (!res || res.success === false) {
            showError((res && res.error) || '更新空间公告失败');
            return;
          }
          closeModal('announcement-modal');
          toast('已签名发布空间资料');
          refresh();
        }).catch(function (err) { showError(String(err)); });
      });
    }

    // 在线服务弹窗
    if (el('btn-open-publish-service')) {
      el('btn-open-publish-service').addEventListener('click', function () { openModal('service-modal'); });
    }
    if (el('btn-close-service')) {
      el('btn-close-service').addEventListener('click', function () { closeModal('service-modal'); });
    }
    if (el('btn-submit-service')) {
      el('btn-submit-service').addEventListener('click', function () {
        if (!state.activeSpaceId) { return; }
        var sname = (el('service-name-input') && el('service-name-input').value || '').trim();
        var sport = Number((el('service-port-input') && el('service-port-input').value) || 0);
        var skind = (el('service-kind-select') && el('service-kind-select').value) || 'other';
        call('publish_service', {
          space_id: state.activeSpaceId,
          name: sname,
          port: sport,
          kind: skind
        }).then(function (res) {
          if (!res || res.success === false) {
            showError((res && res.error) || '发布在线服务失败');
            return;
          }
          if (el('service-name-input')) { el('service-name-input').value = ''; }
          if (el('service-port-input')) { el('service-port-input').value = ''; }
          closeModal('service-modal');
          toast('已发布在线服务：' + sname);
          refresh();
        }).catch(function (err) { showError(String(err)); });
      });
    }

    // 配对与恢复包弹窗
    if (el('btn-close-pair')) {
      el('btn-close-pair').addEventListener('click', function () { closeModal('pair-modal'); });
    }
    if (el('btn-copy-pair')) {
      el('btn-copy-pair').addEventListener('click', function () {
        copyText(el('pair-code-output') && el('pair-code-output').value, '已复制一次性配对码');
      });
    }
    if (el('btn-cancel-pair-offer')) {
      el('btn-cancel-pair-offer').addEventListener('click', function () {
        if (!state.activePairOfferId) {
          closeModal('pair-modal');
          return;
        }
        call('cancel_pair_code', { pair_id: state.activePairOfferId }).then(function () {
          state.activePairOfferId = '';
          closeModal('pair-modal');
          toast('已作废该配对码');
        }).catch(function (err) { showError(String(err)); });
      });
    }

    if (el('btn-close-recovery')) {
      el('btn-close-recovery').addEventListener('click', function () { closeModal('recovery-modal'); });
    }
    if (el('btn-generate-recovery-kit')) {
      el('btn-generate-recovery-kit').addEventListener('click', function () {
        var pw = (el('recovery-passphrase-input') && el('recovery-passphrase-input').value) || '';
        call('export_recovery_kit', { confirm: true, passphrase: pw }).then(function (res) {
          if (!res || res.success === false) {
            showError((res && res.error) || '导出加密恢复包失败');
            return;
          }
          var jsonStr = JSON.stringify(res.kit, null, 2);
          if (el('recovery-kit-output')) { el('recovery-kit-output').value = jsonStr; }
          if (el('recovery-output-wrap')) { el('recovery-output-wrap').hidden = false; }
          if (el('btn-copy-recovery')) { el('btn-copy-recovery').hidden = false; }
          toast('已生成加密恢复包');
        }).catch(function (err) { showError(String(err)); });
      });
    }
    if (el('btn-copy-recovery')) {
      el('btn-copy-recovery').addEventListener('click', function () {
        copyText(el('recovery-kit-output') && el('recovery-kit-output').value, '已复制加密恢复包 JSON');
      });
    }

    // 全局事件委托（横幅动作、引导页、大厅、诊断、成员抽屉）
    var appRoot = el('app');
    if (appRoot) {
      appRoot.addEventListener('click', handleDelegatedClick);
    }
  }

  function handleDelegatedClick(ev) {
    var target = ev.target;
    if (!target || typeof target.closest !== 'function') { return; }

    var closeModalBtn = target.closest('[data-close-modal]');
    if (closeModalBtn) {
      closeModal(closeModalBtn.getAttribute('data-close-modal'));
      return;
    }

    var copyBtn = target.closest('[data-copy-text]');
    if (copyBtn) {
      copyText(copyBtn.getAttribute('data-copy-text'), '已复制地址');
      return;
    }

    // 首屏引导动作
    if (target.closest('#btn-create-account')) {
      var aname = (el('onboard-account-name') && el('onboard-account-name').value || '').trim();
      var dname = (el('onboard-device-name') && el('onboard-device-name').value || '').trim();
      call('create_account', { name: aname, device_name: dname }).then(function (res) {
        if (!res || res.success === false) {
          showError((res && res.error) || '创建个人账号失败');
          return;
        }
        showError('');
        toast('已创建账号并初始化「我的设备」空间');
        state.activeSpaceId = res.personal_space_id || '';
        refresh(state.activeSpaceId);
      }).catch(function (err) { showError(String(err)); });
      return;
    }

    if (target.closest('#btn-submit-pair-device')) {
      var pcode = (el('onboard-pair-code') && el('onboard-pair-code').value || '').trim();
      var pdev = (el('onboard-pair-devname') && el('onboard-pair-devname').value || '').trim();
      var pairBtn = el('btn-submit-pair-device');
      if (pairBtn) {
        pairBtn.disabled = true;
        pairBtn.textContent = '正在等待主设备确认…';
      }
      call('pair_device', { pair_code: pcode, device_name: pdev }).then(function (res) {
        if (pairBtn) {
          pairBtn.disabled = false;
          pairBtn.textContent = '请求配对绑定';
        }
        if (!res || res.success === false) {
          showError((res && res.error) || '设备配对失败');
          return;
        }
        showError('');
        toast('设备配对成功，已同步个人空间');
        refresh();
      }).catch(function (err) {
        if (pairBtn) {
          pairBtn.disabled = false;
          pairBtn.textContent = '请求配对绑定';
        }
        showError(String(err));
      });
      return;
    }

    if (target.closest('#btn-submit-recovery')) {
      var rawPayload = (el('onboard-recovery-payload') && el('onboard-recovery-payload').value || '').trim();
      var rpass = (el('onboard-recovery-pass') && el('onboard-recovery-pass').value) || '';
      var promise;
      if (rawPayload.indexOf('cubby-rec1:') === 0) {
        promise = call('import_recovery_code', { recovery_code: rawPayload });
      } else {
        var parsedKit = null;
        try {
          parsedKit = JSON.parse(rawPayload);
        } catch (_e) {
          showError('恢复包内容既不是 cubby-rec1: 恢复码，也不是有效的 JSON 对象');
          return;
        }
        promise = call('import_recovery_kit', { kit: parsedKit, passphrase: rpass });
      }
      promise.then(function (res) {
        if (!res || res.success === false) {
          showError((res && res.error) || '恢复账号失败');
          return;
        }
        showError('');
        toast('已恢复账号主设备身份');
        refresh();
      }).catch(function (err) { showError(String(err)); });
      return;
    }

    if (target.closest('#btn-onboard-open-create')) {
      openSpaceHub('create');
      return;
    }
    if (target.closest('#btn-onboard-open-join')) {
      openSpaceHub('join');
      return;
    }

    // 主设备配对确认横幅
    var confirmPairBtn = target.closest('[data-confirm-pair]');
    if (confirmPairBtn) {
      var oid = confirmPairBtn.getAttribute('data-confirm-pair') || '';
      call('confirm_pair_request', { offer_id: oid, accept: true }).then(function (res) {
        if (!res || res.success === false) {
          showError((res && res.error) || '确认设备配对失败');
          return;
        }
        toast('已签发从属设备证书并加入「我的设备」');
        refresh();
      }).catch(function (err) { showError(String(err)); });
      return;
    }

    var rejectPairBtn = target.closest('[data-reject-pair]');
    if (rejectPairBtn) {
      var roid = rejectPairBtn.getAttribute('data-reject-pair') || '';
      call('reject_pair_request', { offer_id: roid }).then(function () {
        toast('已拒绝该配对请求');
        refresh();
      }).catch(function (err) { showError(String(err)); });
      return;
    }

    // 分叉合并横幅
    var resolveBtn = target.closest('[data-resolve-head]');
    if (resolveBtn && state.activeSpaceId) {
      var keepHead = resolveBtn.getAttribute('data-resolve-head') || '';
      var expHeads = [];
      try {
        expHeads = JSON.parse(resolveBtn.getAttribute('data-expected-heads') || '[]');
      } catch (_e) { expHeads = []; }
      call('resolve_space_conflict', {
        space_id: state.activeSpaceId,
        keep_head_id: keepHead,
        expected_head_ids: expHeads
      }).then(function (res) {
        if (!res || res.success === false) {
          showError((res && res.error) || '合并分叉失败');
          return;
        }
        toast('已合并空间名单分叉并恢复正常写入');
        refresh();
      }).catch(function (err) { showError(String(err)); });
      return;
    }

    // 入团审批横幅
    var approveBtn = target.closest('[data-approve-join]');
    if (approveBtn && state.activeSpaceId) {
      var dkey = approveBtn.getAttribute('data-approve-join') || '';
      call('approve_join_request', { space_id: state.activeSpaceId, device_key: dkey }).then(function (res) {
        if (!res || res.success === false) {
          showError((res && res.error) || '批准入团失败');
          return;
        }
        toast('已批准成员入团并分配虚拟 IP');
        refresh();
      }).catch(function (err) { showError(String(err)); });
      return;
    }

    var rejectBtn = target.closest('[data-reject-join]');
    if (rejectBtn && state.activeSpaceId) {
      var rdkey = rejectBtn.getAttribute('data-reject-join') || '';
      call('reject_join_request', { space_id: state.activeSpaceId, device_key: rdkey }).then(function (res) {
        if (!res || res.success === false) {
          showError((res && res.error) || '拒绝申请失败');
          return;
        }
        toast('已移除入团申请');
        refresh();
      }).catch(function (err) { showError(String(err)); });
      return;
    }

    if (target.closest('#btn-resend-join') && state.activeSpaceId) {
      call('resend_join_request', { space_id: state.activeSpaceId }).then(function (res) {
        if (!res || res.success === false) {
          showError((res && res.error) || '重发入团申请失败');
          return;
        }
        toast('已重新发送入团申请');
        refresh();
      }).catch(function (err) { showError(String(err)); });
      return;
    }

    if (target.closest('#btn-cancel-pending-space') && state.activeSpaceId) {
      call('leave_space', { space_id: state.activeSpaceId }).then(function () {
        state.activeSpaceId = '';
        toast('已退出待审批空间');
        refresh('');
      }).catch(function (err) { showError(String(err)); });
      return;
    }

    // 空间大厅与诊断动作
    if (target.closest('#btn-hero-invite')) {
      openInviteDialog();
      return;
    }

    if (target.closest('#btn-edit-announcement') && state.status && state.status.space) {
      var sp = state.status.space;
      if (el('edit-space-name-wrap')) {
        el('edit-space-name-wrap').hidden = sp.role !== 'owner';
      }
      if (el('edit-space-name-input')) { el('edit-space-name-input').value = sp.name || ''; }
      if (el('edit-announcement-input')) { el('edit-announcement-input').value = sp.announcement || ''; }
      openModal('announcement-modal');
      return;
    }

    if (target.closest('[data-toggle-space-tun]')) {
      toggleCurrentSpaceTun();
      return;
    }

    if (target.closest('[data-install-tun]')) {
      call('install_tun_service', {}).then(function (res) {
        if (!res || res.success === false) {
          showError((res && res.error) || '安装虚拟网卡服务失败');
          return;
        }
        toast('虚拟网卡系统服务已安装并启动');
        refresh();
      }).catch(function (err) { showError(String(err)); });
      return;
    }

    if (target.closest('#btn-uninstall-tun')) {
      confirmAction('确定卸载 Windows 虚拟网卡系统服务？卸载后仍可正常使用空间文件共享与控制面功能。', true).then(function (ok) {
        if (!ok) { return; }
        call('uninstall_tun_service', {}).then(function (res) {
          if (!res || res.success === false) {
            showError((res && res.error) || '卸载服务失败');
            return;
          }
          toast('已卸载虚拟网卡系统服务');
          refresh();
        }).catch(function (err) { showError(String(err)); });
      });
      return;
    }

    var withdrawBtn = target.closest('[data-withdraw-service]');
    if (withdrawBtn && state.activeSpaceId) {
      var svcid = withdrawBtn.getAttribute('data-withdraw-service') || '';
      call('withdraw_service', { space_id: state.activeSpaceId, service_id: svcid }).then(function (res) {
        if (!res || res.success === false) {
          showError((res && res.error) || '撤回服务失败');
          return;
        }
        toast('已撤回在线服务');
        refresh();
      }).catch(function (err) { showError(String(err)); });
      return;
    }

    if (target.closest('#btn-open-pair-modal')) {
      call('create_pair_code', {}).then(function (res) {
        if (!res || res.success === false) {
          showError((res && res.error) || '生成配对码失败');
          return;
        }
        state.activePairOfferId = res.pair_id || res.offer_id || '';
        if (el('pair-code-output')) { el('pair-code-output').value = res.pair_code || ''; }
        openModal('pair-modal');
      }).catch(function (err) { showError(String(err)); });
      return;
    }

    if (target.closest('#btn-open-recovery-modal')) {
      if (el('recovery-passphrase-input')) { el('recovery-passphrase-input').value = ''; }
      if (el('recovery-output-wrap')) { el('recovery-output-wrap').hidden = true; }
      if (el('btn-copy-recovery')) { el('btn-copy-recovery').hidden = true; }
      openModal('recovery-modal');
      return;
    }

    if (target.closest('#btn-rotate-subnet') && state.activeSpaceId) {
      var explicitSub = (el('rotate-subnet-input') && el('rotate-subnet-input').value || '').trim();
      var rargs = { space_id: state.activeSpaceId };
      if (explicitSub) { rargs.subnet = explicitSub; }
      call('rotate_space_subnet', rargs).then(function (res) {
        if (!res || res.success === false) {
          showError((res && res.error) || '轮换空间子网失败');
          return;
        }
        if (el('rotate-subnet-input')) { el('rotate-subnet-input').value = ''; }
        toast('已轮换虚拟网段至 ' + res.subnet);
        refresh();
      }).catch(function (err) { showError(String(err)); });
      return;
    }

    if (target.closest('#btn-save-admins') && state.activeSpaceId) {
      var rows = document.querySelectorAll('[data-admin-acct]');
      var admins = [];
      for (var i = 0; i < rows.length; i += 1) {
        var acctPub = rows[i].getAttribute('data-admin-acct') || '';
        var checks = rows[i].querySelectorAll('[data-perm-key]:checked');
        var perms = [];
        for (var j = 0; j < checks.length; j += 1) {
          perms.push(checks[j].getAttribute('data-perm-key'));
        }
        if (acctPub && perms.length) {
          admins.push({ account_pub: acctPub, permissions: perms });
        }
      }
      call('set_space_admins', { space_id: state.activeSpaceId, admins: admins }).then(function (res) {
        if (!res || res.success === false) {
          showError((res && res.error) || '保存管理员权限策略失败');
          return;
        }
        toast('已签发新版空间管理员策略');
        refresh();
      }).catch(function (err) { showError(String(err)); });
      return;
    }

    var removeDevBtn = target.closest('[data-remove-device]');
    if (removeDevBtn && state.activeSpaceId) {
      var targetDev = removeDevBtn.getAttribute('data-remove-device') || '';
      confirmAction('确定将该设备移出当前空间名单？移出后该设备将立即失去文件访问与虚拟网转发权限。', true).then(function (ok) {
        if (!ok) { return; }
        call('remove_device', { space_id: state.activeSpaceId, device_key: targetDev }).then(function (res) {
          if (!res || res.success === false) {
            showError((res && res.error) || '移除设备失败');
            return;
          }
          toast('已将设备移出空间名单');
          refresh();
        }).catch(function (err) { showError(String(err)); });
      });
      return;
    }

    if (target.closest('#btn-leave-space') && state.activeSpaceId) {
      confirmAction('确定退出当前空间并清除本机该空间缓存？', true).then(function (ok) {
        if (!ok) { return; }
        var leavingId = state.activeSpaceId;
        call('leave_space', { space_id: leavingId }).then(function (res) {
          if (!res || res.success === false) {
            showError((res && res.error) || '退出空间失败');
            return;
          }
          state.activeSpaceId = '';
          toast('已退出空间');
          refresh('');
        }).catch(function (err) { showError(String(err)); });
      });
      return;
    }

    if (target.closest('#btn-disband-space') && state.activeSpaceId) {
      confirmAction('确定永久解散该空间？解散后将签发不可逆终态策略并停止所有成员虚拟网与共享。', true).then(function (ok) {
        if (!ok) { return; }
        var heads = (state.status && state.status.space && state.status.space.heads) || [];
        var dargs = { space_id: state.activeSpaceId };
        if (heads.length >= 1) {
          dargs.expected_head_ids = heads;
          dargs.selected_head_id = heads[0];
        }
        call('disband_space', dargs).then(function (res) {
          if (!res || res.success === false) {
            showError((res && res.error) || '解散空间失败');
            return;
          }
          toast('空间已解散');
          refresh();
        }).catch(function (err) { showError(String(err)); });
      });
    }
  }

  function bindLifecycle() {
    if (!window.PluginLifecycle) { return; }
    if (typeof window.PluginLifecycle.onShow === 'function') {
      window.PluginLifecycle.onShow(function () {
        state.visible = true;
        if (window.GroupMeshChat) { window.GroupMeshChat.setVisible(true); }
        if (window.Freshness && typeof window.Freshness.sync === 'function') {
          window.Freshness.sync('group-mesh', '').then(function (rep) {
            if (freshnessChanged(rep)) {
              refresh();
            }
          }).catch(function () {});
        }
        startWatchLoop();
      });
    }
    if (typeof window.PluginLifecycle.onHide === 'function') {
      window.PluginLifecycle.onHide(function () {
        state.visible = false;
        if (window.GroupMeshChat) { window.GroupMeshChat.setVisible(false); }
        stopWatchLoop();
        if (window.GroupMeshFiles) { window.GroupMeshFiles.stopPolling(); }
      });
    }
    if (typeof window.PluginLifecycle.onDispose === 'function') {
      window.PluginLifecycle.onDispose(function () {
        state.disposed = true;
        state.visible = false;
        stopWatchLoop();
        if (window.GroupMeshFiles) { window.GroupMeshFiles.stopPolling(); }
        if (window.GroupMeshChat) { window.GroupMeshChat.stopPolling(); }
        if (window.GroupMeshLan) { window.GroupMeshLan.stopPolling(); }
      });
    }
  }

  function init() {
    if (window.ChromeClient && typeof window.ChromeClient.create === 'function') {
      chromeClient = window.ChromeClient.create({
        onView: function (view) { setPanel(view); },
        onAction: handleHostAction,
        onMessage: function (data) {
          if (data && data.type === 'cubby:freshness' && freshnessChanged(data.report)) {
            refresh();
          }
        }
      }, { dedupeFreshness: true });
      chromeClient.bind();
    }

    if (window.GroupMeshFiles) {
      window.GroupMeshFiles.init({
        call: call,
        toast: toast,
        showError: showError,
        escapeHtml: escapeHtml,
        iconHtml: iconHtml,
        formatSize: formatSize,
        confirmAction: confirmAction,
        openModal: openModal,
        closeModal: closeModal,
        refresh: refresh,
        onPeersCount: function (count) {
          state.peersCount = count;
          pushChrome();
        }
      });
    }

    if (window.GroupMeshChat) {
      window.GroupMeshChat.init({
        call: call,
        toast: toast,
        showError: showError,
        escapeHtml: escapeHtml,
        iconHtml: iconHtml,
        formatSize: formatSize,
        formatTime: formatTime,
        confirmAction: confirmAction,
        openModal: openModal,
        closeModal: closeModal,
        refresh: refresh,
        getStatus: function () { return state.status; },
        getBaseHeadId: baseHeadId,
        isChatActive: function () {
          return Boolean(state.visible && state.panel === 'chat' && state.status && state.status.space);
        },
        onChannelsChanged: onChatChannelsChanged,
        onRequestView: function (view) { setPanel(view); }
      });
    }

    if (window.GroupMeshLan) {
      window.GroupMeshLan.init({
        call: call,
        toast: toast,
        showError: showError,
        escapeHtml: escapeHtml,
        formatSize: formatSize,
        formatTime: formatTime,
        confirmAction: confirmAction,
        refresh: refresh,
        getStatus: function () { return state.status; },
        getBaseHeadId: baseHeadId
      });
    }

    bindDomEvents();
    bindLifecycle();
    setPanel('overview');
    refresh().then(function () {
      startWatchLoop();
    });
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }
})();
