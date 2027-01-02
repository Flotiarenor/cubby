/** group-mesh 内容页横幅、引导、概览/诊断面板与成员抽屉渲染。 */

(function () {
  'use strict';

  var App = window.GroupMeshApp;
  var state = App.state;
  var el = App.el;
  var escapeHtml = App.escapeHtml;
  var iconHtml = App.iconHtml;
  var formatTime = App.formatTime;
  var shortKey = App.shortKey;
  var localVirtualIp = App.localVirtualIp;
  var findRoleById = App.findRoleById;
  var memberDisplayGroupRole = App.memberDisplayGroupRole;
  var getMemberProfileInfo = App.getMemberProfileInfo;
  var avatarCircleHtml = App.avatarCircleHtml;
  var canManageRoles = App.canManageRoles;
  var sanitizeHexColor = App.sanitizeHexColor;
  var call = App.call;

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
                  ' · 指纹：' + escapeHtml(shortKey(req.tls_fp)) + '</div>' +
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
          '<p>创建个人账号后，系统会自动为你建立「我的设备」私人空间；你也可以通过配对码绑定已有账号，或从加密恢复包恢复主设备身份。</p>' +
        '</div>' +
        '<div class="gm-onboard-grid">' +
          '<section class="gm-card">' +
            '<div class="gm-card-title"><h2>创建新个人账号</h2></div>' +
            '<label class="gm-field"><span>你的昵称</span>' +
              '<input type="text" id="onboard-account-name" maxlength="60" placeholder="输入你的昵称">' +
            '</label>' +
            '<label class="gm-field"><span>本机设备名称（可选）</span>' +
              '<input type="text" id="onboard-device-name" maxlength="60" placeholder="输入本机设备名（可选）">' +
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
              '<input type="text" id="onboard-pair-devname" maxlength="60" placeholder="输入本机设备名（可选）">' +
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
      return { cls: 'gm-badge gm-badge-danger', text: '已解散', color: '', icon: '' };
    }
    var custom = (role === 'owner' || role === 'admin' || role === 'member') ? findRoleById(role) : null;
    if (role === 'owner') {
      return {
        cls: 'gm-badge gm-badge-owner',
        text: (custom && custom.name) || '群主',
        color: (custom && custom.color) || '',
        icon: (custom && custom.icon) || ''
      };
    }
    if (role === 'admin') {
      return {
        cls: 'gm-badge gm-badge-admin',
        text: (custom && custom.name) || '管理员',
        color: (custom && custom.color) || '',
        icon: (custom && custom.icon) || ''
      };
    }
    if (role === 'pending') {
      return { cls: 'gm-badge gm-badge-warn', text: '待审批', color: '', icon: '' };
    }
    return {
      cls: 'gm-badge',
      text: (custom && custom.name) || '成员',
      color: (custom && custom.color) || '',
      icon: (custom && custom.icon) || ''
    };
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
        annEl.textContent = '暂无公告';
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
            '<div class="empty-state-text">暂无已发布服务</div>' +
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
      return '<span class="gm-badge gm-badge-ok">系统账户加密保护</span>';
    }
    if (tier === 'passphrase') {
      return '<span class="gm-badge gm-badge-ok">口令加密保护</span>';
    }
    if (tier === 'keyring') {
      return '<span class="gm-badge gm-badge-ok">系统密钥环保护</span>';
    }
    if (tier === 'local_file') {
      return '<span class="gm-badge gm-badge-warn">本地受限权限文件（建议配置环境变量口令）</span>';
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
            (acct.primary ? '<span class="gm-badge gm-badge-owner">主设备</span>' : '<span class="gm-badge">关联设备</span>') +
            ' · ' + escapeHtml(acct.device_name || '-') + '</div>' +
          '<div class="gm-kv-key">本地密钥保护</div><div class="gm-kv-val">' + protectorBadgeHtml(acct.protector) + '</div>' +
          '<div class="gm-kv-key">连接安全</div><div class="gm-kv-val"><span class="gm-badge gm-badge-ok">端到端加密已开启</span></div>' +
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
          ? '<span class="gm-badge gm-badge-ok">虚拟隧道加密已就绪</span>'
          : '<span class="gm-badge gm-badge-muted">等待对端连入后自动协商密钥</span>')
        : '<span class="gm-badge gm-badge-muted">守护进程未运行</span>';
      tunBody.innerHTML =
        '<div class="gm-kv">' +
          '<div class="gm-kv-key">服务状态</div><div class="gm-kv-val">' + escapeHtml((tun.service && tun.service.status_text) || '-') + '</div>' +
          '<div class="gm-kv-key">虚拟网卡</div><div class="gm-kv-val gm-mono">' +
            escapeHtml(d.interface_name || 'cubby0') + ' · 已启用空间 ' + escapeHtml(String((tun.local && tun.local.active_spaces) || 0)) + ' 个</div>' +
          '<div class="gm-kv-key">隧道保护</div><div class="gm-kv-val">' + pqBadge + '</div>' +
          '<div class="gm-kv-key">节点转发角色</div><div class="gm-kv-val">' +
            escapeHtml((tun.local && tun.local.tun_role === 'hub') ? '中继节点' : '普通直连节点') + '</div>' +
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
        ['issue_auto_invite', '签发免审口令'],
        ['manage_channels', '管理频道'],
        ['manage_network', '管理局域网发现']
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
      '<div class="gm-hint">空间成员变更记录（最近 ' + Math.min(12, state.historyItems.length) + ' 条）：</div>' +
      state.historyItems.slice(0, 12).map(function (h) {
        return (
          '<div class="gm-row-item">' +
            '<div>' +
              '<strong class="gm-mono">v' + escapeHtml(String(h.version)) + '</strong> ' +
              '<span class="gm-mono">' + escapeHtml(String(h.roster_id).slice(0, 12)) + '</span> ' +
              (h.is_head ? '<span class="gm-badge gm-badge-accent">当前版本</span> ' : '') +
              (h.resolution ? '<span class="gm-badge gm-badge-ok">冲突合并</span> ' : '') +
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
    var rolesBtn = el('btn-open-roles-modal');
    if (!drawer || !body) { return; }

    var sp = st && st.space;
    if (!state.membersOpen || !sp || !st.roster) {
      drawer.hidden = true;
      return;
    }
    drawer.hidden = false;
    if (rolesBtn) {
      rolesBtn.hidden = !canManageRoles();
    }
    var members = st.roster.members || [];
    var deviceCount = 0;
    members.forEach(function (member) {
      deviceCount += Array.isArray(member.devices) ? member.devices.length : 0;
    });
    if (titleEl) {
      titleEl.textContent = '成员 · ' + members.length + ' 人 / ' + deviceCount + ' 台';
    }

    var myAcct = (st.account && st.account.account_pub) || '';
    var groupsMap = {};
    var groupOrder = [];
    members.forEach(function (m) {
      if (!m) { return; }
      var role = memberDisplayGroupRole(m.account_pub || '');
      var gid = role ? role.id : 'member';
      if (!groupsMap[gid]) {
        groupsMap[gid] = { role: role, members: [] };
        groupOrder.push(gid);
      }
      groupsMap[gid].members.push(m);
    });
    groupOrder.sort(function (a, b) {
      var ra = groupsMap[a].role || { sort_order: 100, name: '' };
      var rb = groupsMap[b].role || { sort_order: 100, name: '' };
      if (ra.sort_order !== rb.sort_order) { return ra.sort_order - rb.sort_order; }
      return String(ra.name).localeCompare(String(rb.name), 'zh-CN');
    });

    var groupsHtml = groupOrder.map(function (gid) {
      var g = groupsMap[gid];
      var r = g.role || { name: '成员', color: '', icon: '' };
      var headerColor = sanitizeHexColor(r.color);
      var rowsHtml = g.members.map(function (m) {
        var prof = getMemberProfileInfo(m.account_pub || '');
        var devs = Array.isArray(m.devices) ? m.devices : [];
        var devSummary = devs.map(function (d) { return d.device_name || '设备'; }).join(' · ');
        var isSelfMember = m.account_pub === myAcct;
        var activity = (isSelfMember && state.activityEnabled !== false) ? state.selfActivity : null;
        var subText;
        var subClass = 'gm-member-row-sub';
        if (activity) {
          // 有活动时覆盖个人简介，成员列表外侧直接展示“正在玩 X · 已持续 …”。
          subText = App.activitySummaryText
            ? App.activitySummaryText(activity)
            : String(activity.name || '');
          subClass += ' gm-member-row-sub--activity';
        } else {
          subText = prof.bio
            ? prof.bio.replace(/\s+/g, ' ').trim()
            : (devSummary || (devs.length + ' 台已登记设备'));
        }
        var nameStyle = prof.role_color ? (' style="color:' + escapeHtml(prof.role_color) + '"') : '';
        return (
          '<button type="button" class="gm-member-row" data-open-profile="' + escapeHtml(m.account_pub || '') + '">' +
            avatarCircleHtml(prof.display_name, m.account_pub || prof.display_name, 'gm-avatar-md', prof.avatar_url, prof.avatar_sha256) +
            '<span class="gm-member-row-text">' +
              '<span class="gm-member-row-name"' + nameStyle + '>' +
                escapeHtml(prof.display_name) +
                (m.account_pub === myAcct ? '<span class="gm-self-tag">我</span>' : '') +
              '</span>' +
              '<span class="' + subClass + '">' + escapeHtml(subText) + '</span>' +
            '</span>' +
          '</button>'
        );
      }).join('');
      return (
        '<section class="gm-member-group">' +
          '<div class="gm-member-group-head"' + (headerColor ? (' style="color:' + escapeHtml(headerColor) + '"') : '') + '>' +
            (r.icon ? '<span class="gm-member-group-icon" aria-hidden="true">' + escapeHtml(r.icon) + '</span>' : '') +
            '<span class="gm-member-group-name">' + escapeHtml(r.name) + '</span>' +
            '<span class="gm-member-group-count"> - ' + escapeHtml(String(g.members.length)) + '</span>' +
          '</div>' +
          '<div class="gm-member-group-list">' + rowsHtml + '</div>' +
        '</section>'
      );
    }).join('');

    body.innerHTML =
      '<div class="gm-drawer-note">成员 / 已登记设备 · 虚拟 IP（仅列出名单已登记设备，不表示设备实时可达）</div>' +
      '<div class="gm-member-list">' + groupsHtml + '</div>';
  }

  App.renderBanners = renderBanners;
  App.renderOnboarding = renderOnboarding;
  App.roleBadgeInfo = roleBadgeInfo;
  App.renderOverviewPanel = renderOverviewPanel;
  App.protectorBadgeHtml = protectorBadgeHtml;
  App.renderDiagnosticsPanel = renderDiagnosticsPanel;
  App.renderGovernanceCard = renderGovernanceCard;
  App.loadSpaceHistory = loadSpaceHistory;
  App.renderHistoryList = renderHistoryList;
  App.renderMemberDrawer = renderMemberDrawer;
})();
