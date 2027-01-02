/** group-mesh 与壳 PluginChrome 的三侧栏、视图和面板切换同步。 */

(function () {
  'use strict';

  var App = window.GroupMeshApp;
  var state = App.state;
  var el = App.el;
  var currentModalOpen = App.currentModalOpen;
  var formatChannelName = App.formatChannelName;
  var localVirtualIp = App.localVirtualIp;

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
        sub: channel.topic || '私密频道'
      };
    }
    return { title: '# 文字频道', sub: '私密频道' };
  }

  function pushChrome() {
    if (!App.chromeClient) { return; }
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
    var govVisible = typeof App.hasGovernanceAccess === 'function' ? App.hasGovernanceAccess() : false;
    var hasConflict = Boolean(activeSpace && activeSpace.conflicted);

    if (servicesCount > 0) {
      badges.overview = String(servicesCount);
    }
    if (sharesCount + state.peersCount > 0) {
      badges.files = String(sharesCount + state.peersCount);
    }
    navPatch.governance = { visible: govVisible };
    if (govVisible) {
      if (hasConflict) {
        badges.governance = '!';
        navPatch.governance.badge = '!';
        navPatch.governance.badgeVariant = 'danger';
      } else if (pendingCount > 0) {
        badges.governance = String(pendingCount);
        navPatch.governance.badge = String(pendingCount);
        navPatch.governance.badgeVariant = 'danger';
      }
    }
    if (pairPending > 0) {
      badges.diagnostics = String(pairPending);
      navPatch.diagnostics = { badge: String(pairPending), badgeVariant: 'danger' };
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
        text: (acct.name || '账号') + ' · ' + (acct.primary ? '主设备' : '关联设备'),
        subtext: (st && st.node && st.node.running) ? '服务就绪' : '等待服务启动',
        state: (st && st.node && st.node.running) ? 'ok' : 'idle'
      });
    }

    var canInvite = Boolean(
      activeSpace && !activeSpace.disbanded && activeSpace.role !== 'pending'
    );

    App.postChrome({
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
      content.classList.toggle('gm-content--governance-active', panelName === 'governance');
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
    if (raw === 'governance') {
      var allowGov = typeof App.hasGovernanceAccess === 'function' ? App.hasGovernanceAccess() : true;
      return allowGov ? 'governance' : 'overview';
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
    if (viewTarget === 'governance' && state.status) {
      if (typeof App.renderGovernancePanel === 'function') {
        App.renderGovernancePanel(state.status);
      }
      if (state.govSection === 'advanced' && state.activeSpaceId && typeof App.loadSpaceHistory === 'function') {
        App.loadSpaceHistory(state.activeSpaceId);
      }
    }
  }

  function setPanel(panelName) {
    var requested = typeof panelName === 'string' && panelName ? panelName : 'overview';
    if (requested === 'chat') { requested = 'chat:general'; }
    if (requested.indexOf('chat:') !== 0 && requested !== 'overview'
        && requested !== 'files' && requested !== 'governance' && requested !== 'diagnostics') {
      requested = 'overview';
    }
    var target = resolveViewTarget(requested);
    applyViewTarget(target);
    pushChrome();
    if (state.panel === 'overview' && typeof App.refreshActivityPreview === 'function') {
      App.refreshActivityPreview();
    }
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

  App.sectionOf = sectionOf;
  App.currentViewId = currentViewId;
  App.baseHeadId = baseHeadId;
  App.chatPanelMeta = chatPanelMeta;
  App.pushChrome = pushChrome;
  App.applyPanelDom = applyPanelDom;
  App.resolveViewTarget = resolveViewTarget;
  App.applyViewTarget = applyViewTarget;
  App.setPanel = setPanel;
  App.onChatChannelsChanged = onChatChannelsChanged;
})();
