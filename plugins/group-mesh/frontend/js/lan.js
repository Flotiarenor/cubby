/**
 * group-mesh v3「局域网联机」分片：本机 opt-in、物理网卡选择、公告可见范围
 * （默认仅本机 loopback；切同网段 lan 显式警告）、同网段转发二次警告、
 * 房主手动发布本机房间、加入方一键复制直连地址（虚拟 IP:转发端口）一等退路，
 * 以及可折叠的 6 步零内部术语用户教程。
 *
 * 状态一律来自后端实测（get_lan_gateway_status / list_lan_interfaces），
 * 未接入时诚实显示未接入，不伪造成功或假房间。
 */
(function () {
  'use strict';

  var deps = null;
  var bound = false;
  var state = {
    spaceId: '',
    status: null,
    interfaces: [],
    gateway: null,
    unsupported: false,
    loading: false,
    error: '',
    receiveEnabled: false,
    publishHost: false,
    interfaceIpv4: '',
    announceScope: 'loopback',
    lanShareToSubnet: false,
    manualPort: '',
    manualMotd: '',
    manualLocalAddress: '',
    appliedSpaceId: '',
    configOpen: false,
    tutorialOpen: false,
    disposed: false
  };

  var TUTORIAL_STEPS = [
    '前提条件：所有成员均安装最新版 Cubby 并加入同一空间；已在「空间大厅」连入虚拟局域网，且空间已开启局域网游戏发现。',
    '本机开关：启用「允许此电脑发现/显示局域网游戏」。默认「仅本机」不向物理局域网广播；仅在同一局域网需要自动发现时选择联网网卡并切换为「同网段可见」。',
    '开放与加入：房主在 Minecraft Java 中选择「对局域网开放」并记录端口号；其他成员在「多人游戏」中选择带空间简称的房间即可加入。',
    '直连排查：未自动显示房间时，复制本卡片直连地址到 Minecraft「多人游戏 → 直接连接」；或由房主填写游戏端口手动发布后刷新。同时检查系统防火墙、VPN 路由冲突与双方空间状态。',
    '关闭监听：点击房间上的「撤回房间」或取消勾选「允许本机发布房间」可撤下发布；取消勾选「允许此电脑发现/显示局域网游戏」将停止本机监听与转发。',
    '安全范围：公共网络环境建议保持「仅本机」或使用直连地址，避免开启同网段可见或同网段转发。'
  ];

  function el(id) {
    return document.getElementById(id);
  }

  function esc(text) {
    if (deps && typeof deps.escapeHtml === 'function') {
      return deps.escapeHtml(text);
    }
    return String(text === null || text === undefined ? '' : text)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  function call(method, args) {
    if (!deps || typeof deps.call !== 'function') {
      return Promise.reject(new Error('Bridge 不可用'));
    }
    return deps.call(method, args || {});
  }

  function toast(message) {
    if (deps && typeof deps.toast === 'function') { deps.toast(message); }
  }

  function showError(message) {
    if (deps && typeof deps.showError === 'function') { deps.showError(message); }
  }

  function confirmAction(message, danger) {
    if (deps && typeof deps.confirmAction === 'function') {
      return deps.confirmAction(message, danger);
    }
    return Promise.resolve(true);
  }

  function errorText(result, fallback) {
    var code = result && result.code ? String(result.code) : '';
    var map = {
      unsupported: '当前版本尚未接入局域网发现功能，可继续使用其他功能。',
      tun_unavailable: '虚拟局域网尚未连入，无法发布或接收房间；请先在空间大厅连入虚拟局域网。',
      lan_disabled: '空间或本机尚未开启局域网发现。',
      policy_permission_denied: '当前账号没有管理该空间设置的权限。',
      permission_denied: '当前账号没有管理该空间设置的权限。',
      space_conflicted: '空间名单正在分叉冲突，暂时不能修改局域网设置。',
      port_invalid: '端口无效：请填写游戏聊天栏显示的 1024–65535 端口。',
      port_reserved: '该端口为 Cubby 保留端口，请改用 Minecraft 游戏端口。',
      host_forward_failed: '无法连接本机游戏端口或创建转发端口；请确认游戏已对局域网开放且端口正确。',
      interface_unavailable: '所选物理网卡不可用，请重新选择正在联网的网卡。',
      publish_space_conflict: '本机同一时间只能向一个空间发布房间，请先撤回另一个空间的发布。',
      rate_limited: '操作过于频繁，请稍后再试。',
      room_limit: '房间数量已达上限，请先撤回旧房间。',
      bad_request: '请求参数不正确，请检查输入。'
    };
    if (code && map[code]) { return map[code]; }
    if (result && result.error) { return String(result.error); }
    return fallback || '操作失败';
  }

  function baseHeadId() {
    if (deps && typeof deps.getBaseHeadId === 'function') {
      return String(deps.getBaseHeadId() || '');
    }
    return '';
  }

  function vipForDevice(deviceKey) {
    var st = state.status;
    if (!st || !st.roster || !Array.isArray(st.roster.members)) { return ''; }
    var key = String(deviceKey || '');
    if (!key) { return ''; }
    var localKey = st.account ? String(st.account.device_key || '') : '';
    var localId = st.account ? String(st.account.device_id || '') : '';
    if (localId && localKey && key === localId) { key = localKey; }
    for (var i = 0; i < st.roster.members.length; i += 1) {
      var devices = (st.roster.members[i] && st.roster.members[i].devices) || [];
      for (var j = 0; j < devices.length; j += 1) {
        if (!devices[j] || !devices[j].vip) { continue; }
        var deviceKeyValue = String(devices[j].device_key || '');
        var deviceId = String(devices[j].device_id || '');
        if (deviceKeyValue === key || (deviceId && deviceId === key)) {
          return String(devices[j].vip);
        }
      }
    }
    return '';
  }

  function localSettingsToState(local) {
    if (!local || typeof local !== 'object') { return; }
    if (typeof local.receive_enabled === 'boolean') { state.receiveEnabled = local.receive_enabled; }
    if (typeof local.publish_host === 'boolean') { state.publishHost = local.publish_host; }
    if (typeof local.interface_ipv4 === 'string') { state.interfaceIpv4 = local.interface_ipv4; }
    if (local.announce_scope === 'lan' || local.announce_scope === 'loopback') {
      state.announceScope = local.announce_scope;
    }
    if (typeof local.lan_share_to_subnet === 'boolean') {
      state.lanShareToSubnet = local.lan_share_to_subnet;
    }
    if (state.announceScope !== 'lan') { state.lanShareToSubnet = false; }
  }

  function applyGatewayStatus(res) {
    if (!res || res.success === false) {
      if (res && res.code === 'unsupported') {
        state.unsupported = true;
        state.gateway = null;
        state.error = '';
      } else {
        state.error = errorText(res, '读取局域网状态失败');
      }
      return;
    }
    state.unsupported = false;
    state.error = '';
    state.gateway = res;
    if (res.local_settings && typeof res.local_settings === 'object') {
      var perSpace = state.spaceId && res.local_settings[state.spaceId];
      if (perSpace && typeof perSpace === 'object') {
        localSettingsToState(perSpace);
      } else if (typeof res.local_settings.receive_enabled === 'boolean') {
        localSettingsToState(res.local_settings);
      }
    }
  }

  function loadGatewayStatus() {
    if (!state.spaceId || state.disposed) { return Promise.resolve(); }
    return call('get_lan_gateway_status', { space_id: state.spaceId }).then(function (res) {
      if (state.disposed) { return; }
      applyGatewayStatus(res);
      renderAll();
    }).catch(function (err) {
      if (state.disposed) { return; }
      state.unsupported = true;
      state.error = '读取局域网状态失败：' + String(err && err.message ? err.message : err);
      renderAll();
    });
  }

  function loadInterfaces() {
    if (!state.spaceId || state.disposed) { return Promise.resolve(); }
    return call('list_lan_interfaces', {}).then(function (res) {
      if (state.disposed) { return; }
      if (!res || res.success === false) {
        if (res && res.code === 'unsupported') {
          state.unsupported = true;
          state.interfaces = [];
        } else {
          state.error = errorText(res, '读取本机物理网卡失败');
        }
        renderAll();
        return;
      }
      var interfaces = Array.isArray(res.interfaces) ? res.interfaces : [];
      state.interfaces = interfaces.map(function (item) {
        var raw = item && typeof item === 'object' ? item : {};
        return {
          name: String(raw.name || '网卡'),
          ipv4: String(raw.ipv4 || ''),
          prefix_len: raw.prefix_len,
          subnet_cidr: String(raw.subnet_cidr || ''),
          kind: String(raw.kind || 'lan')
        };
      });
      var stillThere = state.interfaces.some(function (item) {
        return item.ipv4 === state.interfaceIpv4;
      });
      if (!stillThere && !state.interfaceIpv4) {
        var pick = state.interfaces.find(function (item) { return item.kind !== 'loopback'; }) ||
          state.interfaces[0];
        state.interfaceIpv4 = pick ? pick.ipv4 : '';
      }
      renderAll();
    }).catch(function (err) {
      if (state.disposed) { return; }
      state.unsupported = true;
      state.error = '读取本机物理网卡失败：' + String(err && err.message ? err.message : err);
      renderAll();
    });
  }

  function refresh() {
    if (!state.spaceId || state.disposed) { return Promise.resolve(); }
    if (state.loading) {
      state.refreshPending = true;
      return Promise.resolve();
    }
    state.loading = true;
    return Promise.all([
      loadInterfaces(),
      loadGatewayStatus()
    ]).then(function () {
      state.loading = false;
      if (state.refreshPending) {
        state.refreshPending = false;
        return refresh();
      }
    });
  }

  function setLocalLan(overrides) {
    if (!state.spaceId) { return Promise.resolve({ success: false, code: 'bad_request' }); }
    var payload = {
      space_id: state.spaceId,
      receive_enabled: state.receiveEnabled,
      publish_host: state.publishHost,
      announce_scope: state.announceScope,
      lan_share_to_subnet: state.announceScope === 'lan' ? state.lanShareToSubnet : false
    };
    if (state.interfaceIpv4) { payload.interface_ipv4 = state.interfaceIpv4; }
    Object.keys(overrides || {}).forEach(function (key) { payload[key] = overrides[key]; });
    if (payload.announce_scope !== 'lan') { payload.lan_share_to_subnet = false; }
    if (payload.announce_scope === 'lan' && !payload.interface_ipv4) {
      showError('请选择用于同网段可见模式的物理网卡。');
      return Promise.resolve({ success: false, code: 'interface_unavailable' });
    }
    return call('set_local_lan_discovery', payload).then(function (res) {
      state.loading = false;
      if (!res || res.success === false) {
        showError(errorText(res, '保存本机局域网发现设置失败'));
        if (res && res.code === 'unsupported') { state.unsupported = true; }
        loadGatewayStatus();
        return res;
      }
      if (res.local && typeof res.local === 'object') {
        localSettingsToState(res.local);
      }
      if (res.effective && typeof res.effective === 'object') {
        state.gateway = Object.assign({}, state.gateway || {}, {
          effective: res.effective,
          state: res.state || (state.gateway && state.gateway.state)
        });
      }
      toast('已保存本机局域网发现设置');
      renderAll();
      loadGatewayStatus();
      if (deps && typeof deps.refresh === 'function') { deps.refresh(); }
      return res;
    }).catch(function (err) {
      state.loading = false;
      showError('保存本机局域网发现设置失败：' + String(err && err.message ? err.message : err));
      return { success: false, error: String(err) };
    });
  }

  function setSpacePolicy(enabled) {
    if (!state.spaceId) { return Promise.resolve(); }
    var args = { space_id: state.spaceId, lan_discovery_enabled: Boolean(enabled) };
    var head = baseHeadId();
    if (head) { args.base_head_id = head; }
    call('update_space_meta', args).then(function (res) {
      if (!res || res.success === false) {
        showError(errorText(res, '更新空间局域网发现开关失败'));
        loadGatewayStatus();
        if (deps && typeof deps.refresh === 'function') { deps.refresh(); }
        return;
      }
      toast(enabled ? '已允许本空间使用局域网游戏发现' : '已关闭空间局域网游戏发现');
      if (deps && typeof deps.refresh === 'function') { deps.refresh(); }
      loadGatewayStatus();
    }).catch(function (err) {
      showError('更新空间局域网发现开关失败：' + String(err && err.message ? err.message : err));
    });
  }

  function manualPublish() {
    if (!state.spaceId) { return; }
    var port = Number(String(state.manualPort || '').trim());
    if (!isFinite(port) || port < 1024 || port > 65535 || Math.floor(port) !== port) {
      showError('端口无效：请填写游戏聊天栏显示的 1024–65535 端口。');
      return;
    }
    var ensure = state.publishHost
      ? Promise.resolve({ success: true })
      : setLocalLan({ publish_host: true });
    ensure.then(function (localRes) {
      if (localRes && localRes.success === false) { return; }
      var args = { space_id: state.spaceId, game_port: port };
      var motd = String(state.manualMotd || '').trim();
      var localAddress = String(state.manualLocalAddress || '').trim();
      if (motd) { args.motd = motd; }
      if (localAddress) { args.local_address = localAddress; }
      return call('publish_manual_lan_room', args).then(function (res) {
        if (!res || res.success === false) {
          showError(errorText(res, '手动发布本机房间失败'));
          if (res && res.code === 'unsupported') { state.unsupported = true; renderAll(); }
          return;
        }
        var room = res.room || {};
        toast('已手动发布本机房间（转发端口 ' + String(room.forward_port || '-') + '）');
        renderAll();
        loadGatewayStatus();
        if (deps && typeof deps.refresh === 'function') { deps.refresh(); }
      });
    }).catch(function (err) {
      showError('手动发布本机房间失败：' + String(err && err.message ? err.message : err));
    });
  }

  function withdrawRoom(spaceId, roomId) {
    if (!roomId) { return; }
    call('withdraw_lan_room', {
      space_id: spaceId || state.spaceId,
      room_id: roomId
    }).then(function (res) {
      if (!res || res.success === false) {
        showError(errorText(res, '撤回房间失败'));
        return;
      }
      toast('已撤回房间');
      renderAll();
      loadGatewayStatus();
      if (deps && typeof deps.refresh === 'function') { deps.refresh(); }
    }).catch(function (err) {
      showError('撤回房间失败：' + String(err && err.message ? err.message : err));
    });
  }

  function roomDirectAddress(room) {
    if (!room) { return ''; }
    var hostVip = String(room.host_vip || room.vip || '') || vipForDevice(room.host_device);
    var forwardPort = room.forward_port;
    if (!hostVip || forwardPort === undefined || forwardPort === null || forwardPort === '') {
      return '';
    }
    return hostVip + ':' + String(forwardPort);
  }

  function sourceLabel(source) {
    return source === 'manual' ? '手动发布' : '自动发现';
  }

  function roomStateLabel(value) {
    var code = String(value || '');
    var map = {
      active: '可用',
      offering: '可用',
      revoked: '已撤销',
      expired: '已过期',
      pending: '等待中',
      draining: '连接排空中'
    };
    return map[code] || (code || '状态未知');
  }

  function interfaceOptionsHtml() {
    if (!state.interfaces.length) {
      return '<option value="">未发现可用物理网卡</option>';
    }
    return state.interfaces.map(function (item) {
      var label = item.name + ' · ' + item.ipv4;
      if (item.prefix_len !== undefined && item.prefix_len !== null) {
        label += '/' + String(item.prefix_len);
      }
      if (item.subnet_cidr) { label += '（' + item.subnet_cidr + '）'; }
      if (item.kind === 'loopback') { label += ' · 回环'; }
      var selected = item.ipv4 === state.interfaceIpv4 ? ' selected' : '';
      return '<option value="' + esc(item.ipv4) + '"' + selected + '>' + esc(label) + '</option>';
    }).join('');
  }

  function renderRoomsHtml(st) {
    var gateway = state.gateway || {};
    var rooms = Array.isArray(gateway.rooms) ? gateway.rooms : [];
    var myDevice = st && st.account ? String(st.account.device_key || '') : '';
    var myDeviceId = st && st.account ? String(st.account.device_id || '') : '';
    rooms = rooms.filter(function (room) {
      if (!room || typeof room !== 'object') { return false; }
      if (room.space_id && room.space_id !== state.spaceId) { return false; }
      return true;
    });
    if (!rooms.length) {
      return '<div class="empty-state empty-state--inline">' +
        '<div class="empty-state-text">暂无可加入的局域网房间</div>' +
        '<div class="empty-state-hint">未自动发现房间时，可由房主手动发布游戏端口并使用直连地址。</div>' +
        '</div>';
    }
    return '<div class="gm-lan-room-list">' + rooms.map(function (room) {
      var direct = roomDirectAddress(room);
      var motd = String(room.motd || '');
      var proxies = Array.isArray(room.local_proxies) ? room.local_proxies : [];
      var proxyText = proxies.map(function (proxy) {
        if (!proxy) { return ''; }
        var addr = proxy.interface_ip && proxy.port !== undefined && proxy.port !== null
          ? (String(proxy.interface_ip) + ':' + String(proxy.port))
          : '';
        return addr ? (addr + '（' + String(proxy.state || '') + '）') : '';
      }).filter(Boolean).join('、');
      var isMine = room.owner !== undefined && room.owner !== null
        ? Boolean(room.owner)
        : Boolean(
          (myDevice && room.host_device === myDevice) ||
          (myDeviceId && room.host_device === myDeviceId)
        );
      return (
        '<div class="gm-lan-room" data-room-id="' + esc(room.room_id) + '">' +
          '<div class="gm-lan-room-head">' +
            '<strong>' + esc(motd || '未命名房间') + '</strong>' +
            '<span class="gm-badge gm-badge-accent">' + esc(sourceLabel(room.source)) + '</span>' +
            '<span class="gm-badge">' + esc(roomStateLabel(room.state)) + '</span>' +
          '</div>' +
          '<div class="gm-hint-inline">转发端口：<span class="gm-mono">' + esc(String(room.forward_port || '-')) + '</span>' +
            (room.host_device ? (' · 房主设备：<span class="gm-mono">' + esc(String(room.host_device).slice(0, 16)) + '</span>') : '') +
          '</div>' +
          (direct
            ? '<div class="gm-lan-direct">' +
                '<button type="button" class="gm-vip-pill" data-copy-text="' + esc(direct) + '">' +
                  esc(direct) + ' · 复制直连地址' +
                '</button>' +
                '<span class="gm-hint-inline">在 Minecraft「多人游戏 → 直接连接」粘贴</span>' +
              '</div>'
            : '<div class="gm-hint-inline">房主虚拟地址尚未同步到本机，稍后刷新或请房主确认虚拟局域网已连入。</div>') +
          (proxyText ? ('<div class="gm-hint-inline">本机代理：<span class="gm-mono">' + esc(proxyText) + '</span></div>') : '') +
          (isMine
            ? '<div class="gm-actions"><button type="button" class="btn btn-sm btn-danger" data-lan-action="withdraw-room"' +
                ' data-lan-room="' + esc(room.room_id) + '" data-lan-space="' + esc(room.space_id || state.spaceId) + '">撤回房间</button></div>'
            : '') +
        '</div>'
      );
    }).join('') + '</div>';
  }

  function tutorialHtml() {
    return '<details class="gm-lan-tutorial"' + (state.tutorialOpen ? ' open' : '') + '>' +
      '<summary>局域网联机 6 步指引</summary>' +
      '<ol class="gm-lan-steps">' +
        TUTORIAL_STEPS.map(function (step) {
          return '<li>' + esc(step) + '</li>';
        }).join('') +
      '</ol>' +
    '</details>';
  }

  function renderOverview(st) {
    var box = el('lan-overview-body');
    if (!box) { return; }
    if (!st || !st.space) {
      box.innerHTML = '<div class="empty-state empty-state--inline"><div class="empty-state-text">未选择空间</div></div>';
      return;
    }
    if (state.unsupported) {
      box.innerHTML =
        '<div class="gm-banner gm-banner-muted">当前版本尚未接入局域网发现功能；本机开关与手动发布暂不可用，界面不会伪造成功。' +
        '</div>' + tutorialHtml();
      return;
    }
    var caps = st.capabilities || {};
    var canManageNetwork = typeof caps.can_manage_network === 'boolean'
      ? caps.can_manage_network
      : st.space.role === 'owner';
    var policyEnabled = st.space.lan_discovery_enabled === true ||
      st.space.lan_policy_enabled === true;
    var tunEffective = st.space.tun_effective === true;
    var loopbackMode = state.announceScope !== 'lan';
    var interfaceSelectDisabled = !state.interfaces.length ? ' disabled' : '';
    var shareDisabled = loopbackMode ? ' disabled' : '';
    var gateway = state.gateway || {};
    var roomsCount = (Array.isArray(gateway.rooms) ? gateway.rooms : []).filter(function (room) {
      return room && typeof room === 'object' && (!room.space_id || room.space_id === state.spaceId);
    }).length;
    var warningText = loopbackMode
      ? '仅本机模式：不向物理局域网广播房间信息；本机未收到公告时可使用直连地址。'
      : '同网段可见：同一局域网设备可见房间名与端口。';
    var html = '';

    html += '<div class="gm-lan-strip">' +
      '<div class="gm-lan-strip-main">' +
        '<label class="gm-check gm-lan-inline-check">' +
          '<input type="checkbox" data-lan-space-toggle="1"' +
            (policyEnabled ? ' checked' : '') +
            (canManageNetwork ? '' : ' disabled') +
            '>' +
          '<span>允许局域网游戏发现</span>' +
        '</label>' +
        '<span class="gm-badge ' + (policyEnabled ? 'gm-badge-ok' : 'gm-badge-muted') + '">' +
          (policyEnabled ? (loopbackMode ? '仅本机' : '同网段可见') : '空间未开启') +
        '</span>' +
        (roomsCount > 0 ? '<span class="gm-badge gm-badge-accent">' + esc(String(roomsCount)) + ' 个房间</span>' : '') +
        (!tunEffective ? '<span class="gm-badge gm-badge-warn">虚拟网未连入</span>' : '') +
      '</div>' +
      '<div class="gm-actions">' +
        '<button type="button" class="btn btn-sm" data-lan-action="refresh">刷新</button>' +
      '</div>' +
    '</div>';

    if (roomsCount > 0) {
      html += '<div class="gm-lan-rooms-wrap">' + renderRoomsHtml(st) + '</div>';
    } else {
      html += '<div class="gm-lan-rooms-empty">暂无可加入的局域网房间，可展开设置手动发布端口或使用直连地址。</div>';
    }
    if (state.error) {
      html += '<div class="gm-banner gm-banner-warn">' + esc(state.error) + '</div>';
    }

    html += '<details class="gm-lan-config"' + (state.configOpen ? ' open' : '') + '>' +
      '<summary>展开局域网发现设置与手动发布</summary>' +
      '<div class="gm-lan-config-body">' +
        '<div class="gm-lan-block">' +
          '<div class="gm-card-head"><div class="gm-card-title"><h3>空间策略与本机开关</h3></div></div>' +
          (canManageNetwork
            ? '<div class="gm-hint-inline">空间开关控制是否允许发现；监听与发布需在本机单独开启。</div>'
            : '<div class="gm-hint-inline">仅频道主或获授权管理员可修改空间开关。</div>') +
          (policyEnabled
            ? ''
            : '<div class="gm-banner gm-banner-warn">空间尚未启用局域网发现，本机开关暂不生效。</div>') +
          (tunEffective
            ? ''
            : '<div class="gm-banner gm-banner-warn">虚拟局域网未连接，发现与发布功能暂不可用。</div>') +
          '<label class="gm-check">' +
            '<input type="checkbox" data-lan-receive="1"' + (state.receiveEnabled ? ' checked' : '') + '>' +
            '<span>允许此电脑发现/显示局域网游戏</span>' +
          '</label>' +
          '<label class="gm-check">' +
            '<input type="checkbox" data-lan-publish-host="1"' + (state.publishHost ? ' checked' : '') + '>' +
            '<span>允许本机发布房间（同时最多一个空间）</span>' +
          '</label>' +
          '<div class="gm-form-grid">' +
            '<label class="gm-field"><span>联机网卡</span>' +
              '<select data-lan-interface="1"' + interfaceSelectDisabled + '>' +
                interfaceOptionsHtml() +
              '</select>' +
            '</label>' +
            '<label class="gm-field"><span>公告可见范围</span>' +
              '<select data-lan-scope="1">' +
                '<option value="loopback"' + (loopbackMode ? ' selected' : '') + '>仅本机（默认）</option>' +
                '<option value="lan"' + (loopbackMode ? '' : ' selected') + '>同网段可见</option>' +
              '</select>' +
            '</label>' +
          '</div>' +
          '<div class="gm-hint' + (loopbackMode ? '' : ' gm-lan-warning') + '" id="lan-announce-warning">' +
            esc(warningText) +
          '</div>' +
          '<label class="gm-check">' +
            '<input type="checkbox" data-lan-share="1"' +
              (state.lanShareToSubnet && !loopbackMode ? ' checked' : '') +
              shareDisabled +
            '>' +
            '<span>允许同网段设备经本机转发（仅同网段可见模式可用）</span>' +
          '</label>' +
        '</div>' +

        '<div class="gm-lan-block">' +
          '<div class="gm-card-head"><div class="gm-card-title"><h3>手动发布本机房间</h3></div></div>' +
          '<div class="gm-hint">填写本机游戏监听端口，发布后成员可通过直连地址接入。</div>' +
          '<div class="gm-form-grid">' +
            '<label class="gm-field"><span>游戏端口（1024–65535）</span>' +
              '<input type="number" min="1024" max="65535" data-lan-field="manualPort" value="' + esc(state.manualPort) + '" placeholder="例如：54321">' +
            '</label>' +
            '<label class="gm-field"><span>房间名称（可选）</span>' +
              '<input type="text" maxlength="60" data-lan-field="manualMotd" value="' + esc(state.manualMotd) + '" placeholder="例如：周末生存">' +
            '</label>' +
            '<label class="gm-field"><span>本机游戏地址（可选）</span>' +
              '<input type="text" data-lan-field="manualLocalAddress" value="' + esc(state.manualLocalAddress) + '" placeholder="留空自动探测 127.0.0.1:端口">' +
            '</label>' +
          '</div>' +
          '<div class="gm-actions">' +
            '<button type="button" class="btn btn-sm btn-primary" data-lan-action="manual-publish">手动发布本机房间</button>' +
          '</div>' +
        '</div>' +
      '</div>' +
    '</details>';

    html += tutorialHtml();
    box.innerHTML = html;
  }

  function diagRowHtml(key, valHtml) {
    return (
      '<div class="gm-diag-row">' +
        '<div class="gm-diag-key">' + esc(key) + '</div>' +
        '<div class="gm-diag-val">' + valHtml + '</div>' +
      '</div>'
    );
  }

  function renderDiagnostics(st) {
    var box = el('lan-diag-body');
    if (!box) { return; }
    if (!st || !st.space) {
      box.innerHTML = '<div class="empty-state empty-state--inline"><div class="empty-state-text">未选择空间</div></div>';
      return;
    }
    if (state.unsupported) {
      box.innerHTML =
        '<div class="gm-banner gm-banner-muted">局域网网关暂未接入。</div>';
      return;
    }
    var gateway = state.gateway || {};
    var gatewayInterfaces = Array.isArray(gateway.interfaces) ? gateway.interfaces : [];
    var rooms = Array.isArray(gateway.rooms) ? gateway.rooms : [];
    var counters = gateway.counters && typeof gateway.counters === 'object' ? gateway.counters : {};
    var counterKeys = Object.keys(counters);
    var lastError = gateway.last_error ? String(gateway.last_error) : (state.error || '');
    var errorBarHtml = lastError
      ? ('<div class="gm-banner gm-banner-error gm-diag-error-bar" role="status">' +
          '<div class="gm-banner-text"><strong>最近错误：</strong>' + esc(lastError) + '</div>' +
        '</div>')
      : '';

    var ifaceHtml = gatewayInterfaces.length
      ? '<div class="gm-diag-sublist">' + gatewayInterfaces.map(function (item) {
          var raw = item && typeof item === 'object' ? item : {};
          return '<div class="gm-diag-probe-row">' +
            '<div class="gm-diag-probe-main">' +
              '<strong>' + esc(raw.name || raw.ipv4 || '网卡') + '</strong>' +
              (raw.ipv4 ? ('<span class="gm-diag-code gm-mono">' + esc(String(raw.ipv4)) + '</span>') : '') +
            '</div>' +
            '<div class="gm-diag-probe-badges">' +
              '<span class="gm-badge ' + (raw.multicast_joined ? 'gm-badge-ok' : 'gm-badge-muted') + '">' +
                '组播：' + (raw.multicast_joined ? '已加入' : '未加入') +
              '</span>' +
              '<span class="gm-badge ' + (raw.loopback_seen ? 'gm-badge-ok' : 'gm-badge-muted') + '">' +
                '回环公告：' + (raw.loopback_seen ? '已收到' : '未收到') +
              '</span>' +
            '</div>' +
            (raw.last_error ? ('<div class="gm-diag-probe-err">' + esc(String(raw.last_error)) + '</div>') : '') +
          '</div>';
        }).join('') + '</div>'
      : '<div class="gm-hint-inline">暂无网卡探测结果。</div>';

    var roomsHtml = rooms.length
      ? '<div class="gm-diag-sublist">' + rooms.map(function (room) {
          var raw = room && typeof room === 'object' ? room : {};
          return '<div class="gm-diag-probe-row">' +
            '<div class="gm-diag-probe-main">' +
              '<strong>' + esc(raw.motd || '未命名房间') + '</strong>' +
              '<span class="gm-badge gm-badge-accent">' + esc(sourceLabel(raw.source)) + '</span>' +
              '<span class="gm-badge ' + ((raw.state === 'active' || raw.state === 'offering') ? 'gm-badge-ok' : 'gm-badge-muted') + '">' +
                esc(roomStateLabel(raw.state)) +
              '</span>' +
            '</div>' +
            '<div class="gm-diag-probe-badges">' +
              '<span class="gm-diag-code gm-mono">端口 ' + esc(String(raw.forward_port || '-')) + '</span>' +
              (raw.expires_at !== undefined && raw.expires_at !== null
                ? ('<span class="gm-hint-inline">到期 <span class="gm-mono">' + esc(String(raw.expires_at)) + '</span></span>')
                : '') +
            '</div>' +
          '</div>';
        }).join('') + '</div>'
      : '<div class="gm-hint-inline">当前没有可用房间。</div>';

    var debugHtml = counterKeys.length
      ? ('<details class="gm-diag-debug">' +
          '<summary>高级调试信息</summary>' +
          '<div class="gm-diag-debug-grid">' +
            counterKeys.map(function (key) {
              return '<div class="gm-diag-debug-item">' +
                '<span class="gm-diag-debug-key gm-mono">' + esc(key) + '</span>' +
                '<span class="gm-diag-debug-val gm-mono">' + esc(String(counters[key])) + '</span>' +
              '</div>';
            }).join('') +
          '</div>' +
        '</details>')
      : '';

    box.innerHTML =
      errorBarHtml +
      '<div class="gm-kv-list gm-kv-list--2col">' +
        diagRowHtml('本机发现', '<span class="gm-badge ' + (state.receiveEnabled ? 'gm-badge-ok' : 'gm-badge-muted') + '">' +
          (state.receiveEnabled ? '已开启' : '未开启') + '</span>') +
        diagRowHtml('本机发布', '<span class="gm-badge ' + (state.publishHost ? 'gm-badge-ok' : 'gm-badge-muted') + '">' +
          (state.publishHost ? '已允许' : '未允许') + '</span>') +
        diagRowHtml('公告可见范围', '<span class="gm-badge ' + (state.announceScope === 'lan' ? 'gm-badge-warn' : 'gm-badge-ok') + '">' +
          (state.announceScope === 'lan' ? '同网段可见' : '仅本机') + '</span>') +
        diagRowHtml('同网段转发', '<span class="gm-badge ' + (state.lanShareToSubnet ? 'gm-badge-danger' : 'gm-badge-muted') + '">' +
          (state.lanShareToSubnet ? '已开启' : '关闭') + '</span>') +
        diagRowHtml('已发现房间', '<span class="gm-diag-strong">' + esc(String(rooms.length)) + ' 个</span>') +
      '</div>' +
      '<div class="gm-lan-diag-section"><h3>接口探测</h3>' + ifaceHtml + '</div>' +
      '<div class="gm-lan-diag-section"><h3>房间列表</h3>' + roomsHtml + '</div>' +
      debugHtml;
  }

  function renderAll() {
    renderOverview(state.status);
    renderDiagnostics(state.status);
  }

  function setStatus(st) {
    state.status = st || null;
    var sid = st && st.space ? String(st.space.id || '') : '';
    if (!sid) {
      if (state.spaceId) {
        state.spaceId = '';
        state.interfaces = [];
        state.gateway = null;
        state.unsupported = false;
        state.error = '';
      }
      renderAll();
      return;
    }
    if (state.spaceId !== sid) {
      state.spaceId = sid;
      state.interfaces = [];
      state.gateway = null;
      state.unsupported = false;
      state.error = '';
      state.receiveEnabled = false;
      state.publishHost = false;
      state.interfaceIpv4 = '';
      state.announceScope = 'loopback';
      state.lanShareToSubnet = false;
      state.manualPort = '';
      state.manualMotd = '';
      state.manualLocalAddress = '';
      renderAll();
      refresh();
      return;
    }
    renderAll();
    if (!state.gateway && !state.loading && !state.unsupported) {
      refresh();
    }
  }

  function handleChange(ev) {
    var target = ev.target;
    if (!target || typeof target.matches !== 'function') { return; }
    if (target.matches('[data-lan-space-toggle]')) {
      setSpacePolicy(target.checked);
      return;
    }
    if (target.matches('[data-lan-receive]')) {
      state.receiveEnabled = Boolean(target.checked);
      setLocalLan();
      return;
    }
    if (target.matches('[data-lan-publish-host]')) {
      state.publishHost = Boolean(target.checked);
      setLocalLan();
      return;
    }
    if (target.matches('[data-lan-interface]')) {
      state.interfaceIpv4 = String(target.value || '');
      if (state.receiveEnabled) {
        setLocalLan();
      } else {
        renderAll();
      }
      return;
    }
    if (target.matches('[data-lan-scope]')) {
      var nextScope = target.value === 'lan' ? 'lan' : 'loopback';
      if (nextScope === 'lan') {
        confirmAction(
          '切换到「同网段可见」后，同一局域网的其他设备将能看到房间名与端口。\n确定切换吗？',
          true
        ).then(function (ok) {
          if (!ok) {
            target.value = state.announceScope;
            return;
          }
          state.announceScope = 'lan';
          state.lanShareToSubnet = false;
          setLocalLan();
          renderAll();
        });
      } else {
        state.announceScope = 'loopback';
        state.lanShareToSubnet = false;
        setLocalLan();
        renderAll();
      }
      return;
    }
    if (target.matches('[data-lan-share]')) {
      if (state.announceScope !== 'lan') {
        target.checked = false;
        showError('只有公告可见范围切换为「同网段可见」后才能开启同网段转发。');
        return;
      }
      if (target.checked) {
        confirmAction(
          '开启后，同网段其他设备可能经本机转发连入游戏。\n确定开启同网段转发吗？',
          true
        ).then(function (ok) {
          if (!ok) {
            target.checked = false;
            state.lanShareToSubnet = false;
            renderAll();
            return;
          }
          state.lanShareToSubnet = true;
          setLocalLan();
          renderAll();
        });
      } else {
        state.lanShareToSubnet = false;
        setLocalLan();
        renderAll();
      }
    }
  }

  function handleInput(ev) {
    var target = ev.target;
    if (!target || typeof target.getAttribute !== 'function') { return; }
    var field = target.getAttribute('data-lan-field');
    if (!field) { return; }
    if (field === 'manualPort') { state.manualPort = String(target.value || ''); }
    else if (field === 'manualMotd') { state.manualMotd = String(target.value || ''); }
    else if (field === 'manualLocalAddress') { state.manualLocalAddress = String(target.value || ''); }
  }

  function handleClick(ev) {
    var target = ev.target;
    if (!target || typeof target.closest !== 'function') { return; }
    var actionBtn = target.closest('[data-lan-action]');
    if (!actionBtn) { return; }
    var action = actionBtn.getAttribute('data-lan-action') || '';
    if (action === 'refresh') {
      refresh();
      if (deps && typeof deps.refresh === 'function') { deps.refresh(); }
      return;
    }
    if (action === 'manual-publish') {
      manualPublish();
      return;
    }
    if (action === 'withdraw-room') {
      withdrawRoom(
        actionBtn.getAttribute('data-lan-space') || state.spaceId,
        actionBtn.getAttribute('data-lan-room') || ''
      );
    }
  }

  function handleToggle(ev) {
    var target = ev.target;
    if (!target || typeof target.matches !== 'function') { return; }
    if (target.matches('#lan-overview-body .gm-lan-config')) {
      state.configOpen = Boolean(target.open);
    } else if (target.matches('#lan-overview-body .gm-lan-tutorial')) {
      state.tutorialOpen = Boolean(target.open);
    }
  }

  function bindRootEvents() {
    if (bound) { return; }
    bound = true;
    var root = el('app');
    if (!root) { return; }
    root.addEventListener('click', handleClick);
    root.addEventListener('change', handleChange);
    root.addEventListener('input', handleInput);
    root.addEventListener('toggle', handleToggle, true);
  }

  window.GroupMeshLan = {
    init: function (injected) {
      deps = injected || {};
      bindRootEvents();
    },
    setStatus: setStatus,
    refresh: refresh,
    stopPolling: function () { state.disposed = true; },
    roomDirectAddress: roomDirectAddress,
    errorText: errorText,
    tutorialSteps: function () { return TUTORIAL_STEPS.slice(); }
  };
})();
