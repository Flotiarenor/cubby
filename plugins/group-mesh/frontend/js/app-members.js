/** group-mesh 成员资料、签名身份/展示标签模型与共享治理辅助。 */

(function () {
  'use strict';

  var App = window.GroupMeshApp;
  var state = App.state;
  var call = App.call;
  var escapeHtml = App.escapeHtml;
  var sanitizeHexColor = App.sanitizeHexColor;
  var showError = App.showError;
  var toast = App.toast;
  var getCachedAvatarUrl = App.getCachedAvatarUrl;
  var requestAvatar = App.requestAvatar;
  var getCachedBannerUrl = App.getCachedBannerUrl;
  var requestBanner = App.requestBanner;

  var PERMISSION_GROUPS = [
    {
      title: '成员与准入',
      items: [
        ['approve_join', '批准入团'],
        ['reject_join', '拒绝入团'],
        ['issue_auto_invite', '签发免审邀请'],
        ['remove_member', '移出成员']
      ]
    },
    {
      title: '内容与网络',
      items: [
        ['announcement', '修改公告'],
        ['manage_channels', '管理频道'],
        ['manage_network', '管理空间局域网发现']
      ]
    }
  ];
  var ROLE_PERMISSIONS = [];
  PERMISSION_GROUPS.forEach(function (group) {
    group.items.forEach(function (pair) { ROLE_PERMISSIONS.push(pair); });
  });
  var PERMISSION_LABELS = {};
  ROLE_PERMISSIONS.forEach(function (pair) { PERMISSION_LABELS[pair[0]] = pair[1]; });
  var ROLE_COLOR_PRESETS = [
    '#22d3ee', '#38bdf8', '#818cf8', '#a78bfa', '#f472b6',
    '#fb7185', '#f97316', '#f59e0b', '#34d399', '#94a3b8'
  ];
  var ROLE_ICON_PRESETS = [
    [0x1F451], [0x2B50], [0x1F525], [0x1F3AE], [0x1F3A8], [0x1F3B5], [0x1F319],
    [0x1F30A], [0x1F34A], [0x1F6E1, 0xFE0F], [0x1F48E], [0x2728], [0x26A1], [0x1F33F]
  ].map(function (cps) { return String.fromCodePoint.apply(null, cps); });
  var DEFAULT_OWNER_ICON = String.fromCodePoint(0x1F451);

  if (typeof state.memberRolesAccount !== 'string') { state.memberRolesAccount = ''; }
  if (typeof state.memberRolesQuery !== 'string') { state.memberRolesQuery = ''; }
  if (typeof state.rolesHeadId !== 'string') { state.rolesHeadId = ''; }
  if (!state.systemRoleOverrides || typeof state.systemRoleOverrides !== 'object') {
    state.systemRoleOverrides = {};
  }

  function implicitRole(id) {
    var override = (state.systemRoleOverrides && state.systemRoleOverrides[id]) || null;
    if (id === 'owner') {
      return {
        id: 'owner',
        role_id: 'owner',
        name: (override && override.name) || '频道主',
        color: (override && override.color) || '#22d3ee',
        icon: override ? String(override.icon || '') : DEFAULT_OWNER_ICON,
        kind: 'display',
        permissions: [],
        is_system: true,
        position: 0
      };
    }
    return {
      id: 'member',
      role_id: 'member',
      name: (override && override.name) || '普通成员',
      color: (override && override.color) || '#94a3b8',
      icon: override ? String(override.icon || '') : '',
      kind: 'display',
      permissions: [],
      is_system: true,
      position: 9999
    };
  }

  function defaultSystemRoles() {
    return [implicitRole('owner'), implicitRole('member')];
  }

  function normalizedPermissions(raw) {
    var out = [];
    (Array.isArray(raw) ? raw : []).forEach(function (perm) {
      var key = String(perm || '');
      if (PERMISSION_LABELS[key] && out.indexOf(key) < 0) { out.push(key); }
    });
    return out;
  }

  function normalizeRoleItem(raw, idx) {
    if (!raw || typeof raw !== 'object') { return null; }
    var rid = String(raw.role_id || raw.id || '').trim();
    if (!rid) { return null; }
    var perms = normalizedPermissions(raw.permissions);
    var kind = raw.kind === 'permission' ? 'permission' : (raw.kind === 'display' ? 'display' : (perms.length ? 'permission' : 'display'));
    if (kind === 'display') { perms = []; }
    var fallbackName = rid === 'admin' ? '管理员' : (rid === 'senior_admin' ? '高级管理员' : rid);
    var position = typeof raw.position === 'number'
      ? raw.position
      : (typeof raw.sort_order === 'number' ? raw.sort_order : 50 + idx);
    return {
      id: rid,
      role_id: rid,
      name: String(raw.name || raw.label || fallbackName).trim() || fallbackName,
      color: sanitizeHexColor(raw.color || ''),
      icon: String(raw.icon || '').trim(),
      kind: kind,
      permissions: perms,
      is_system: false,
      is_builtin: (rid === 'admin' || rid === 'senior_admin'),
      sort_order: position,
      position: position,
      member_accounts: Array.isArray(raw.member_accounts) ? raw.member_accounts.map(String) : []
    };
  }

  function normalizeAssignments(raw) {
    var map = {};
    if (Array.isArray(raw)) {
      raw.forEach(function (entry) {
        if (!entry || typeof entry !== 'object') { return; }
        var acct = String(entry.account_pub || '').trim();
        if (!acct || !Array.isArray(entry.role_ids)) { return; }
        map[acct] = entry.role_ids.map(String).filter(Boolean);
      });
      return map;
    }
    if (raw && typeof raw === 'object') {
      Object.keys(raw).forEach(function (acct) {
        if (!acct || !Array.isArray(raw[acct])) { return; }
        map[acct] = raw[acct].map(String).filter(Boolean);
      });
    }
    return map;
  }

  function mergeRolesPayload(rawRoles, rawAssignments) {
    var list = [];
    if (Array.isArray(rawRoles)) {
      list = rawRoles;
    } else if (rawRoles && typeof rawRoles === 'object' && Array.isArray(rawRoles.roles)) {
      list = rawRoles.roles;
      if (rawAssignments === null || rawAssignments === undefined) {
        rawAssignments = rawRoles.member_roles || rawRoles.assignments || null;
      }
    }
    var roles = [];
    var known = {};
    var sysOverrides = {};
    list.forEach(function (item, idx) {
      var norm = normalizeRoleItem(item, idx);
      if (!norm) { return; }
      if (norm.id === 'owner' || norm.id === 'member') {
        sysOverrides[norm.id] = norm;
        return;
      }
      roles.push(norm);
      known[norm.id] = norm;
    });
    state.systemRoleOverrides = sysOverrides;
    roles.sort(function (a, b) {
      if (a.sort_order !== b.sort_order) { return a.sort_order - b.sort_order; }
      return a.id.localeCompare(b.id);
    });
    state.roles = roles;
    if (rawAssignments !== null && rawAssignments !== undefined) {
      state.roleAssignments = normalizeAssignments(rawAssignments);
    } else {
      var derived = {};
      list.forEach(function (item, idx) {
        var norm = normalizeRoleItem(item, idx);
        if (!norm) { return; }
        norm.member_accounts.forEach(function (acct) {
          var key = String(acct || '').trim();
          if (!key) { return; }
          if (!derived[key]) { derived[key] = []; }
          if (derived[key].indexOf(norm.id) < 0) { derived[key].push(norm.id); }
        });
      });
      state.roleAssignments = derived;
    }
    Object.keys(state.roleAssignments).forEach(function (acct) {
      state.roleAssignments[acct] = state.roleAssignments[acct].filter(function (rid) { return Boolean(known[rid]); });
      if (!state.roleAssignments[acct].length) { delete state.roleAssignments[acct]; }
    });
  }

  function syncProfilesAndRolesFromStatus(st) {
    if (!st) { return; }
    var incomingProfiles = (st.profiles && typeof st.profiles === 'object') ? st.profiles : {};
    state.profiles = incomingProfiles;
    Object.keys(incomingProfiles).forEach(function (acct) {
      var p = incomingProfiles[acct];
      if (p && p.avatar_sha256) { requestAvatar(p.avatar_sha256); }
      if (p && p.banner_sha256) { requestBanner(p.banner_sha256); }
    });
    if (st.account && st.account.account_pub && st.account.avatar_sha256) {
      requestAvatar(st.account.avatar_sha256);
    }
    if (st.account && st.account.account_pub && st.account.banner_sha256) {
      requestBanner(st.account.banner_sha256);
    }
    var sp = st.space;
    var sid = sp ? String(sp.id || '') : '';
    if (sid !== state.rolesSpaceId) {
      state.rolesSpaceId = sid;
      state.roleAssignments = {};
      state.roles = [];
      state.systemRoleOverrides = {};
      state.rolesHeadId = '';
      state.memberRolesAccount = '';
      state.govRoleId = '';
      state.govRoleDraft = null;
      state.govSelectedMember = '';
      state.govSettingsDraft = null;
      state.rolesSupported = true;
    }
    if (Array.isArray(st.roles)) {
      mergeRolesPayload(st.roles, st.role_assignments || {});
      if (st.role_head_id) { state.rolesHeadId = String(st.role_head_id); }
    }
  }

  function loadSpaceRoles(spaceId) {
    if (!spaceId) { return Promise.resolve(); }
    return call('list_space_roles', { space_id: spaceId }).then(function (res) {
      if (state.activeSpaceId !== spaceId) { return; }
      if (!res || res.success === false) {
        if (res && res.code === 'unsupported') { state.rolesSupported = false; }
        return;
      }
      state.rolesSupported = true;
      state.rolesHeadId = String(res.head_id || state.rolesHeadId || '');
      mergeRolesPayload(res.roles || [], res.member_roles || res.assignments || {});
      renderRoleTagViews();
    }).catch(function () {});
  }

  function renderRoleTagViews() {
    if (state.status) {
      if (App.renderMemberDrawer) { App.renderMemberDrawer(state.status); }
      if (state.activeProfilePub && App.renderProfilePopover) { App.renderProfilePopover(state.activeProfilePub); }
      if (App.renderGovernancePanel) { App.renderGovernancePanel(state.status); }
    }
    if (window.GroupMeshChat && typeof window.GroupMeshChat.rerenderMessages === 'function') {
      window.GroupMeshChat.rerenderMessages();
    }
  }

  function findRoleById(roleId) {
    if (roleId === 'owner' || roleId === 'member') { return implicitRole(roleId); }
    for (var i = 0; i < state.roles.length; i += 1) {
      if (state.roles[i].id === roleId) { return state.roles[i]; }
    }
    return null;
  }

  function findRosterMember(accountPub) {
    var st = state.status;
    if (!st || !st.roster || !Array.isArray(st.roster.members)) { return null; }
    for (var i = 0; i < st.roster.members.length; i += 1) {
      if (st.roster.members[i] && st.roster.members[i].account_pub === accountPub) {
        return st.roster.members[i];
      }
    }
    return null;
  }

  function isOwnerAccount(accountPub) {
    var st = state.status;
    var owner = st && st.policy && st.policy.owner_account ? st.policy.owner_account : '';
    return Boolean(owner && accountPub === owner);
  }

  function memberSystemRoleKey(accountPub) {
    if (isOwnerAccount(accountPub)) { return 'owner'; }
    var ids = memberCustomRoleIds(accountPub);
    for (var i = 0; i < ids.length; i += 1) {
      var r = findRoleById(ids[i]);
      if (r && r.kind === 'permission') { return 'admin'; }
    }
    return 'member';
  }

  function memberCustomRoleIds(accountPub) {
    var raw = state.roleAssignments[accountPub];
    if (!Array.isArray(raw)) { return []; }
    return raw.filter(function (rid) {
      var r = findRoleById(rid);
      return Boolean(r && !r.is_system);
    });
  }

  function memberDisplayGroupRole(accountPub) {
    if (isOwnerAccount(accountPub)) { return implicitRole('owner'); }
    var assigned = memberCustomRoleIds(accountPub).map(findRoleById).filter(Boolean);
    assigned.sort(function (a, b) {
      if (a.sort_order !== b.sort_order) { return a.sort_order - b.sort_order; }
      return a.id.localeCompare(b.id);
    });
    var permissionRole = assigned.filter(function (r) { return r.kind === 'permission'; })[0];
    if (permissionRole) { return permissionRole; }
    if (assigned.length) { return assigned[0]; }
    return implicitRole('member');
  }

  function getMemberProfileInfo(accountPub) {
    var acct = String(accountPub || '');
    var member = findRosterMember(acct);
    var prof = state.profiles[acct] || {};
    var isSelf = Boolean(state.status && state.status.account && state.status.account.account_pub === acct);
    var selfAcct = isSelf ? state.status.account : {};
    var displayName = String(prof.display_name || selfAcct.display_name || (member && member.name) || selfAcct.name || '成员');
    var bio = String(prof.bio || selfAcct.bio || '');
    var avatarSha = String(prof.avatar_sha256 || selfAcct.avatar_sha256 || '');
    var avatarUrl = avatarSha ? getCachedAvatarUrl(avatarSha) : '';
    var bannerSha = String(prof.banner_sha256 || selfAcct.banner_sha256 || '');
    var bannerUrl = bannerSha ? getCachedBannerUrl(bannerSha) : '';
    if (bannerSha && !bannerUrl) { requestBanner(bannerSha); }
    if (avatarSha && !avatarUrl) { requestAvatar(avatarSha); }
    var groupRole = memberDisplayGroupRole(acct);
    return {
      account_pub: acct,
      display_name: displayName,
      bio: bio,
      avatar_sha256: avatarSha,
      avatar_url: avatarUrl,
      banner_sha256: bannerSha,
      banner_url: bannerUrl,
      system_role: memberSystemRoleKey(acct),
      role_color: groupRole ? sanitizeHexColor(groupRole.color) : '',
      group_role: groupRole
    };
  }

  function canManageRoles() {
    var st = state.status;
    if (!st || !st.space || st.space.disbanded) { return false; }
    var caps = st.capabilities || {};
    if (typeof caps.can_manage_roles === 'boolean') { return caps.can_manage_roles; }
    return isOwnerAccount(st.account && st.account.account_pub);
  }

  function canRemoveMembers() {
    var caps = state.status && state.status.capabilities;
    return Boolean(caps && caps.can_remove_member);
  }

  function hasGovernanceAccess() {
    var st = state.status;
    if (!st || !st.space || st.space.role === 'pending') { return false; }
    if (st.space.role === 'owner' || st.space.role === 'admin') { return true; }
    var caps = st.capabilities || {};
    return Boolean(
      caps.can_manage_roles ||
      caps.can_remove_member ||
      caps.can_approve ||
      caps.can_reject ||
      caps.can_edit_announcement ||
      caps.can_rotate_subnet ||
      caps.can_resolve_conflict ||
      caps.can_manage_network ||
      caps.can_manage_channels ||
      (st.space.conflicted && st.account && st.account.primary && isOwnerAccount(st.account.account_pub))
    );
  }

  function canKickAccount(accountPub) {
    if (!canRemoveMembers() || !accountPub) { return false; }
    var myAcct = (state.status && state.status.account && state.status.account.account_pub) || '';
    if (accountPub === myAcct || isOwnerAccount(accountPub)) { return false; }
    if (canManageRoles()) { return true; }
    var ids = memberCustomRoleIds(accountPub);
    for (var i = 0; i < ids.length; i += 1) {
      var r = findRoleById(ids[i]);
      if (r && r.kind === 'permission') { return false; }
    }
    return true;
  }

  function permissionSummary(role) {
    var labels = (role.permissions || []).map(function (p) { return PERMISSION_LABELS[p] || p; });
    return labels.join('、');
  }

  // ── 成员浮卡内联身份勾选下拉（支持直接勾选/取消） ──────────────────────

  function renderRoleQuickPicker(accountPub) {
    var assigned = memberCustomRoleIds(accountPub);
    var ownerTarget = isOwnerAccount(accountPub);
    var assignable = state.roles.filter(function (role) {
      if (ownerTarget && role.kind === 'permission') { return false; }
      return true;
    });
    var groups = [['permission', '权限身份'], ['display', '展示标签']];
    var html = '<div class="gm-profile-tag-picker">';
    if (!assignable.length) {
      html += '<span class="gm-hint-inline">暂无可分配身份</span>';
    } else {
      groups.forEach(function (group) {
        var items = assignable.filter(function (r) { return r.kind === group[0]; });
        if (!items.length) { return; }
        html += '<div class="gm-profile-tag-group-title">' + group[1] + '</div>';
        items.forEach(function (r) {
          var checked = assigned.indexOf(r.id) >= 0;
          var summary = r.kind === 'permission' ? permissionSummary(r) : '仅展示';
          var safeC = sanitizeHexColor(r.color);
          html += '<label class="gm-profile-tag-opt gm-profile-tag-check" title="' + escapeHtml(summary) + '">' +
            '<input type="checkbox" data-member-role-check="1" data-member-acct="' + escapeHtml(accountPub) + '"' +
              ' data-role-id="' + escapeHtml(r.id) + '"' + (checked ? ' checked' : '') + '>' +
            '<span class="gm-profile-tag-swatch"' + (safeC ? (' style="background:' + escapeHtml(safeC) + '"') : '') + '></span>' +
            '<span class="gm-profile-tag-name">' + (r.icon ? (escapeHtml(r.icon) + ' ') : '') + escapeHtml(r.name) + '</span>' +
            '<span class="gm-profile-tag-hint">' + escapeHtml(summary) + '</span>' +
          '</label>';
        });
      });
    }
    html += '<button type="button" class="gm-profile-tag-manage" data-open-gov-member="' + escapeHtml(accountPub) + '">在空间管理中查看成员详情</button></div>';
    return html;
  }

  function setMemberRoleChecked(accountPub, roleId, checked) {
    if (!state.activeSpaceId || !accountPub || !roleId || !canManageRoles()) { return; }
    var current = memberCustomRoleIds(accountPub).slice();
    var idx = current.indexOf(roleId);
    if (checked && idx < 0) { current.push(roleId); }
    if (!checked && idx >= 0) { current.splice(idx, 1); }
    call('set_member_roles', {
      space_id: state.activeSpaceId,
      account_pub: accountPub,
      role_ids: current,
      base_head_id: state.rolesHeadId || undefined
    }).then(function (res) {
      if (!res || res.success === false) {
        showError((res && res.error) || '更新成员身份失败');
        loadSpaceRoles(state.activeSpaceId);
        return;
      }
      if (res.member_roles) {
        state.roleAssignments = normalizeAssignments(res.member_roles);
      } else {
        if (current.length) { state.roleAssignments[accountPub] = current; }
        else { delete state.roleAssignments[accountPub]; }
      }
      state.rolesHeadId = String(res.roster_id || state.rolesHeadId || '');
      toast('已更新成员身份');
      renderRoleTagViews();
    }).catch(function (err) {
      showError(String(err && err.message ? err.message : err));
      loadSpaceRoles(state.activeSpaceId);
    });
  }

  function addMemberRole(accountPub, roleId) {
    setMemberRoleChecked(accountPub, roleId, true);
  }

  function removeMemberRole(accountPub, roleId) {
    setMemberRoleChecked(accountPub, roleId, false);
  }

  function toggleMemberRole(accountPub, roleId) {
    var assigned = memberCustomRoleIds(accountPub);
    setMemberRoleChecked(accountPub, roleId, assigned.indexOf(roleId) < 0);
  }

  function kickMember(accountPub) {
    if (!state.activeSpaceId || !accountPub || !canKickAccount(accountPub)) { return; }
    App.confirmAction('确定将「' + getMemberProfileInfo(accountPub).display_name + '」及其全部设备移出空间？', true).then(function (ok) {
      if (!ok) { return; }
      call('remove_member', {
        space_id: state.activeSpaceId,
        account_pub: accountPub,
        base_head_id: state.rolesHeadId || undefined
      }).then(function (res) {
        if (!res || res.success === false) {
          showError((res && res.error) || '移出成员失败');
          return;
        }
        if (state.govSelectedMember === accountPub) { state.govSelectedMember = ''; }
        if (state.memberRolesAccount === accountPub) { state.memberRolesAccount = ''; }
        state.rolesHeadId = String(res.roster_id || '');
        toast('已移出成员');
        App.refresh().then(function () { loadSpaceRoles(state.activeSpaceId); });
      }).catch(function (err) {
        showError(String(err && err.message ? err.message : err));
      });
    });
  }

  function removeRoleById(roleId) {
    var target = findRoleById(roleId);
    if (!target || !state.activeSpaceId) { return; }
    App.confirmAction('确定删除身份组「' + target.name + '」？已分配成员将同时失去该身份。', true).then(function (ok) {
      if (!ok) { return; }
      call('delete_space_role', {
        space_id: state.activeSpaceId,
        role_id: roleId,
        base_head_id: state.rolesHeadId || undefined
      }).then(function (res) {
        if (!res || res.success === false) {
          showError((res && res.error) || '删除身份组失败');
          return;
        }
        if (state.govRoleId === roleId) {
          state.govRoleId = '';
          state.govRoleDraft = null;
        }
        if (state.editingRoleId === roleId) { state.editingRoleId = ''; }
        if (res.member_roles) { state.roleAssignments = normalizeAssignments(res.member_roles); }
        if (res.roster_id) { state.rolesHeadId = String(res.roster_id); }
        toast('已删除身份组');
        loadSpaceRoles(state.activeSpaceId);
        App.refresh();
      }).catch(function (err) {
        showError(String(err && err.message ? err.message : err));
      });
    });
  }

  App.PERMISSION_GROUPS = PERMISSION_GROUPS;
  App.ROLE_PERMISSIONS = ROLE_PERMISSIONS;
  App.PERMISSION_LABELS = PERMISSION_LABELS;
  App.ROLE_COLOR_PRESETS = ROLE_COLOR_PRESETS;
  App.ROLE_ICON_PRESETS = ROLE_ICON_PRESETS;
  App.implicitRole = implicitRole;
  App.defaultSystemRoles = defaultSystemRoles;
  App.normalizeRoleItem = normalizeRoleItem;
  App.normalizeAssignments = normalizeAssignments;
  App.mergeRolesPayload = mergeRolesPayload;
  App.syncProfilesAndRolesFromStatus = syncProfilesAndRolesFromStatus;
  App.loadSpaceRoles = loadSpaceRoles;
  App.renderRoleTagViews = renderRoleTagViews;
  App.findRoleById = findRoleById;
  App.findRosterMember = findRosterMember;
  App.isOwnerAccount = isOwnerAccount;
  App.memberSystemRoleKey = memberSystemRoleKey;
  App.memberCustomRoleIds = memberCustomRoleIds;
  App.memberDisplayGroupRole = memberDisplayGroupRole;
  App.getMemberProfileInfo = getMemberProfileInfo;
  App.canManageRoles = canManageRoles;
  App.canRemoveMembers = canRemoveMembers;
  App.hasGovernanceAccess = hasGovernanceAccess;
  App.canKickAccount = canKickAccount;
  App.permissionSummary = permissionSummary;
  App.renderRoleQuickPicker = renderRoleQuickPicker;
  App.setMemberRoleChecked = setMemberRoleChecked;
  App.addMemberRole = addMemberRole;
  App.removeMemberRole = removeMemberRole;
  App.toggleMemberRole = toggleMemberRole;
  App.kickMember = kickMember;
  App.removeRoleById = removeRoleById;
})();
