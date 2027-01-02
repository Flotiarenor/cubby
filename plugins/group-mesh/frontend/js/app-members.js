/** group-mesh 成员资料、签名身份/展示标签模型与治理弹窗。 */

(function () {
  'use strict';

  var App = window.GroupMeshApp;
  var state = App.state;
  var el = App.el;
  var call = App.call;
  var escapeHtml = App.escapeHtml;
  var sanitizeHexColor = App.sanitizeHexColor;
  var showError = App.showError;
  var toast = App.toast;
  var openModal = App.openModal;
  var getCachedAvatarUrl = App.getCachedAvatarUrl;
  var requestAvatar = App.requestAvatar;
  var getCachedBannerUrl = App.getCachedBannerUrl;
  var requestBanner = App.requestBanner;

  var ROLE_PERMISSIONS = [
    ['announcement', '修改公告'],
    ['approve_join', '批准入团'],
    ['reject_join', '拒绝入团'],
    ['issue_auto_invite', '签发免审邀请'],
    ['remove_member', '移出成员'],
    ['manage_channels', '管理频道'],
    ['manage_network', '管理空间局域网发现']
  ];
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

  function implicitRole(id) {
    if (id === 'owner') {
      return { id: 'owner', role_id: 'owner', name: '频道主', color: '#22d3ee', icon: DEFAULT_OWNER_ICON, kind: 'display', permissions: [], is_system: true, position: 0 };
    }
    return { id: 'member', role_id: 'member', name: '成员', color: '', icon: '', kind: 'display', permissions: [], is_system: true, position: 999 };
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
    list.forEach(function (item, idx) {
      var norm = normalizeRoleItem(item, idx);
      if (!norm) { return; }
      roles.push(norm);
      known[norm.id] = norm;
    });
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
      state.rolesHeadId = '';
      state.memberRolesAccount = '';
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
      renderRolesModal();
    }).catch(function () {});
  }

  function renderRoleTagViews() {
    if (state.status) {
      App.renderMemberDrawer(state.status);
      if (state.activeProfilePub) { App.renderProfilePopover(state.activeProfilePub); }
    }
    renderMemberRolesList();
    renderMemberRolesDetail();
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

  function rolePillHtml(role, removable) {
    var safeC = sanitizeHexColor(role.color);
    return '<span class="gm-profile-pill"' + (safeC ? (' style="--gm-pill-c:' + escapeHtml(safeC) + '"') : '') + '>' +
      (role.icon ? ('<span>' + escapeHtml(role.icon) + '</span> ') : '') +
      escapeHtml(role.name) + '</span>';
  }

  // ── 简介栏快速添加下拉框（只添加，不撤销） ──────────────────────────────

  function quickAddCandidates(accountPub) {
    var assigned = memberCustomRoleIds(accountPub);
    var ownerTarget = isOwnerAccount(accountPub);
    return state.roles.filter(function (role) {
      if (assigned.indexOf(role.id) >= 0) { return false; }
      if (ownerTarget && role.kind === 'permission') { return false; }
      return true;
    });
  }

  function renderRoleQuickPicker(accountPub) {
    var candidates = quickAddCandidates(accountPub);
    if (!candidates.length) {
      return '<div class="gm-profile-tag-picker"><span class="gm-hint-inline">已拥有全部可添加身份</span>' +
        '<button type="button" class="gm-profile-tag-manage" data-open-member-roles="' + escapeHtml(accountPub) + '">进入成员详情调整…</button></div>';
    }
    var groups = [['permission', '权限身份'], ['display', '展示标签']];
    var html = '<div class="gm-profile-tag-picker">';
    groups.forEach(function (group) {
      var items = candidates.filter(function (r) { return r.kind === group[0]; });
      if (!items.length) { return; }
      html += '<div class="gm-profile-tag-group-title">' + group[1] + '</div>';
      items.forEach(function (r) {
        var summary = r.kind === 'permission' ? permissionSummary(r) : '仅展示，不带权限';
        html += '<button type="button" class="gm-profile-tag-opt" data-add-member-role="' + escapeHtml(r.id) + '"' +
          ' data-member-acct="' + escapeHtml(accountPub) + '" title="' + escapeHtml(summary) + '">' +
          (r.icon ? ('<span>' + escapeHtml(r.icon) + '</span> ') : '') +
          '<span>' + escapeHtml(r.name) + '</span>' +
          '<span class="gm-profile-tag-hint">' + escapeHtml(summary) + '</span></button>';
      });
    });
    html += '<button type="button" class="gm-profile-tag-manage" data-open-member-roles="' + escapeHtml(accountPub) + '">进入成员详情调整…</button></div>';
    return html;
  }

  function addMemberRole(accountPub, roleId) {
    if (!state.activeSpaceId || !accountPub || !roleId || !canManageRoles()) { return; }
    var current = memberCustomRoleIds(accountPub).slice();
    if (current.indexOf(roleId) >= 0) { return; }
    call('add_member_role', {
      space_id: state.activeSpaceId,
      account_pub: accountPub,
      role_id: roleId,
      base_head_id: state.rolesHeadId || undefined
    }).then(function (res) {
      if (!res || res.success === false) {
        showError((res && res.error) || '添加身份失败');
        loadSpaceRoles(state.activeSpaceId);
        return;
      }
      if (res.member_roles) {
        state.roleAssignments = normalizeAssignments(res.member_roles);
      } else {
        state.roleAssignments[accountPub] = (res.role_ids || current.concat([roleId])).slice();
      }
      state.rolesHeadId = String(res.roster_id || state.rolesHeadId || '');
      toast('已添加身份');
      renderRoleTagViews();
    }).catch(function (err) {
      showError(String(err && err.message ? err.message : err));
      loadSpaceRoles(state.activeSpaceId);
    });
  }

  // ── 身份组权限管理弹窗 ──────────────────────────────────────────────────

  function renderRolesSwatches() {
    var iconBox = el('role-icon-swatches');
    if (iconBox) {
      iconBox.innerHTML = ROLE_ICON_PRESETS.map(function (em) {
        return '<button type="button" class="gm-emoji-chip" data-pick-role-icon="' + escapeHtml(em) + '">' + escapeHtml(em) + '</button>';
      }).join('');
    }
    var colorBox = el('role-color-swatches');
    if (colorBox) {
      colorBox.innerHTML = ROLE_COLOR_PRESETS.map(function (c) {
        return '<button type="button" class="gm-color-swatch" data-pick-role-color="' + escapeHtml(c) +
          '" style="background:' + escapeHtml(c) + '" aria-label="选择颜色 ' + escapeHtml(c) + '"></button>';
      }).join('');
    }
  }

  function renderRolePermissionChecks(selected) {
    var box = el('role-edit-permissions');
    if (!box) { return; }
    var set = Array.isArray(selected) ? selected : [];
    box.innerHTML = ROLE_PERMISSIONS.map(function (pair) {
      return '<label class="gm-check"><input type="checkbox" data-role-perm-key="' + escapeHtml(pair[0]) + '"' +
        (set.indexOf(pair[0]) >= 0 ? ' checked' : '') + '><span>' + escapeHtml(pair[1]) + '</span></label>';
    }).join('');
  }

  function syncRoleKindEditor() {
    var kindEl = el('role-edit-kind');
    var wrap = el('role-edit-permissions-wrap');
    if (!kindEl || !wrap) { return; }
    wrap.hidden = kindEl.value !== 'permission';
  }

  function resetRoleEditor() {
    state.editingRoleId = '';
    if (el('role-editor-title')) { el('role-editor-title').textContent = '新建身份或展示标签'; }
    if (el('role-edit-kind')) { el('role-edit-kind').value = 'display'; el('role-edit-kind').disabled = false; }
    if (el('role-edit-name')) { el('role-edit-name').value = ''; }
    if (el('role-edit-icon')) { el('role-edit-icon').value = ''; }
    if (el('role-edit-color')) { el('role-edit-color').value = '#22d3ee'; }
    if (el('btn-role-save')) { el('btn-role-save').textContent = '添加身份'; }
    if (el('btn-role-reset')) { el('btn-role-reset').hidden = true; }
    renderRolePermissionChecks([]);
    syncRoleKindEditor();
  }

  function startEditRole(roleId) {
    var r = findRoleById(roleId);
    if (!r || r.is_system) { return; }
    state.editingRoleId = r.id;
    if (el('role-editor-title')) {
      el('role-editor-title').textContent = (r.kind === 'permission' ? '编辑权限身份：' : '编辑展示标签：') + r.name;
    }
    if (el('role-edit-kind')) { el('role-edit-kind').value = r.kind; el('role-edit-kind').disabled = true; }
    if (el('role-edit-name')) { el('role-edit-name').value = r.name || ''; }
    if (el('role-edit-icon')) { el('role-edit-icon').value = r.icon || ''; }
    if (el('role-edit-color')) { el('role-edit-color').value = sanitizeHexColor(r.color) || '#22d3ee'; }
    if (el('btn-role-save')) { el('btn-role-save').textContent = '保存修改'; }
    if (el('btn-role-reset')) { el('btn-role-reset').hidden = false; }
    renderRolePermissionChecks(r.permissions || []);
    syncRoleKindEditor();
  }

  function renderRolesModal() {
    var listEl = el('roles-list');
    if (!listEl) { return; }
    if (!state.roles.length) {
      listEl.innerHTML = '<div class="empty-state empty-state--inline"><div class="empty-state-text">还没有身份，先创建权限身份或展示标签</div></div>';
      return;
    }
    listEl.innerHTML = state.roles.map(function (r) {
      var safeC = sanitizeHexColor(r.color);
      var kindLabel = r.kind === 'permission' ? '权限身份' : '展示标签';
      var detail = r.kind === 'permission' ? permissionSummary(r) : '不带任何权限';
      return (
        '<div class="gm-role-item">' +
          '<div class="gm-role-item-main">' +
            '<span class="gm-profile-pill"' + (safeC ? (' style="--gm-pill-c:' + escapeHtml(safeC) + '"') : '') + '>' +
              (r.icon ? ('<span>' + escapeHtml(r.icon) + '</span> ') : '') + escapeHtml(r.name) +
            '</span>' +
            '<span class="gm-hint-inline">' + kindLabel + ' · ' + escapeHtml(detail) + '</span>' +
          '</div>' +
          '<div class="gm-actions">' +
            '<button type="button" class="btn btn-sm" data-edit-role="' + escapeHtml(r.id) + '">编辑</button>' +
            '<button type="button" class="btn btn-sm btn-danger" data-delete-role="' + escapeHtml(r.id) + '">删除</button>' +
          '</div>' +
        '</div>'
      );
    }).join('');
  }

  function openRolesModal() {
    if (!state.activeSpaceId || !canManageRoles()) {
      showError('只有频道主可以管理身份组权限');
      return;
    }
    App.hideProfilePopover();
    renderRolesSwatches();
    resetRoleEditor();
    renderRolesModal();
    openModal('roles-modal');
    loadSpaceRoles(state.activeSpaceId);
  }

  function saveRoleFromEditor() {
    if (!state.activeSpaceId) { return; }
    if (!canManageRoles()) { showError('只有频道主可以修改身份与权限'); return; }
    var name = (el('role-edit-name') && el('role-edit-name').value || '').trim();
    var icon = (el('role-edit-icon') && el('role-edit-icon').value || '').trim();
    var color = sanitizeHexColor((el('role-edit-color') && el('role-edit-color').value) || '');
    var kind = (el('role-edit-kind') && el('role-edit-kind').value) || 'display';
    if (!name) { showError('身份或标签名称不能为空'); return; }
    var perms = [];
    if (kind === 'permission') {
      var checks = document.querySelectorAll('[data-role-perm-key]:checked');
      for (var i = 0; i < checks.length; i += 1) {
        perms.push(checks[i].getAttribute('data-role-perm-key') || '');
      }
      perms = perms.filter(Boolean);
      if (!perms.length) { showError('权限身份至少需要勾选一项权限'); return; }
    }
    var payload = {
      space_id: state.activeSpaceId,
      name: name,
      kind: kind,
      permissions: perms,
      color: color,
      icon: icon
    };
    if (state.editingRoleId) { payload.role_id = state.editingRoleId; }
    call('upsert_space_role', payload).then(function (res) {
      if (!res || res.success === false) {
        showError((res && res.error) || '保存身份失败');
        return;
      }
      if (Array.isArray(res.roles)) {
        mergeRolesPayload(res.roles, res.member_roles || res.assignments || null);
      }
      resetRoleEditor();
      toast('已保存身份设置');
      loadSpaceRoles(state.activeSpaceId);
      App.refresh();
    }).catch(function (err) {
      showError(String(err && err.message ? err.message : err));
    });
  }

  // ── 角色标签管理（全部成员、搜索、详情复选框、踢出） ────────────────────

  function memberSearchText(member) {
    var acct = String(member.account_pub || '');
    var prof = state.profiles[acct] || {};
    var parts = [prof.display_name, member.display_name, member.name, acct];
    (member.devices || []).forEach(function (dev) { parts.push(dev.device_name || ''); });
    return parts.filter(Boolean).join(' ').toLowerCase();
  }

  function renderMemberRolesList() {
    var listEl = el('member-roles-list');
    if (!listEl) { return; }
    var searchEl = el('member-roles-search');
    if (searchEl && searchEl.value !== state.memberRolesQuery) { searchEl.value = state.memberRolesQuery; }
    if (!state.status || !state.status.roster) {
      listEl.innerHTML = '<div class="empty-state empty-state--inline"><div class="empty-state-text">当前没有成员</div></div>';
      return;
    }
    var query = String(state.memberRolesQuery || '').trim().toLowerCase();
    var members = (state.status.roster.members || []).filter(function (m) {
      return m && m.account_pub && (!query || memberSearchText(m).indexOf(query) >= 0);
    });
    if (!members.length) {
      listEl.innerHTML = '<div class="empty-state empty-state--inline"><div class="empty-state-text">没有匹配的成员</div></div>';
      return;
    }
    listEl.innerHTML = members.map(function (m) {
      var acct = m.account_pub;
      var prof = getMemberProfileInfo(acct);
      var active = acct === state.memberRolesAccount ? ' is-active' : '';
      var role = prof.group_role || implicitRole('member');
      return '<button type="button" class="gm-member-roles-row' + active + '" data-member-role-acct="' + escapeHtml(acct) + '">' +
        '<span class="gm-member-roles-row-name">' + escapeHtml(prof.display_name) + '</span>' +
        '<span class="gm-member-roles-row-meta">' + escapeHtml(role.name) + ' · ' + escapeHtml(acct.slice(0, 10)) + '…</span>' +
      '</button>';
    }).join('');
  }

  function roleCheckboxHtml(accountPub, role, checked, ownerAccount) {
    var disabled = !canManageRoles() || (ownerAccount && role.kind === 'permission');
    var detail = role.kind === 'permission' ? permissionSummary(role) : '仅展示，不带权限';
    return '<label class="gm-member-role-check' + (disabled ? ' is-disabled' : '') + '">' +
      '<input type="checkbox" data-member-role-check="1" data-member-acct="' + escapeHtml(accountPub) + '"' +
        ' data-role-id="' + escapeHtml(role.id) + '"' + (checked ? ' checked' : '') + (disabled ? ' disabled' : '') + '>' +
      '<span class="gm-member-role-check-name">' + (role.icon ? (escapeHtml(role.icon) + ' ') : '') + escapeHtml(role.name) + '</span>' +
      '<span class="gm-member-role-check-detail">' + escapeHtml(detail) + '</span>' +
    '</label>';
  }

  function renderMemberRolesDetail() {
    var box = el('member-roles-detail');
    if (!box) { return; }
    var acct = state.memberRolesAccount;
    if (!acct) {
      box.innerHTML = '<div class="empty-state empty-state--inline"><div class="empty-state-text">从左侧选择成员查看详情</div></div>';
      return;
    }
    var member = findRosterMember(acct);
    if (!member) {
      state.memberRolesAccount = '';
      box.innerHTML = '<div class="empty-state empty-state--inline"><div class="empty-state-text">该成员已不在空间中</div></div>';
      return;
    }
    var prof = getMemberProfileInfo(acct);
    var assigned = memberCustomRoleIds(acct);
    var ownerAccount = isOwnerAccount(acct);
    var permRoles = state.roles.filter(function (r) { return r.kind === 'permission'; });
    var displayRoles = state.roles.filter(function (r) { return r.kind === 'display'; });
    var devices = Array.isArray(member.devices) ? member.devices : [];
    var effective = [];
    if (ownerAccount) {
      effective = ROLE_PERMISSIONS.map(function (pair) { return pair[1]; });
    } else {
      permRoles.forEach(function (r) {
        if (assigned.indexOf(r.id) < 0) { return; }
        (r.permissions || []).forEach(function (p) {
          var label = PERMISSION_LABELS[p] || p;
          if (effective.indexOf(label) < 0) { effective.push(label); }
        });
      });
    }
    var permChecks = permRoles.map(function (r) {
      return roleCheckboxHtml(acct, r, assigned.indexOf(r.id) >= 0, ownerAccount);
    }).join('');
    var displayChecks = displayRoles.map(function (r) {
      return roleCheckboxHtml(acct, r, assigned.indexOf(r.id) >= 0, false);
    }).join('');
    var canEdit = canManageRoles();
    var kickHtml = canKickAccount(acct)
      ? '<button type="button" class="btn btn-sm btn-danger" data-kick-member="' + escapeHtml(acct) + '">踢出空间</button>'
      : '';
    box.innerHTML =
      '<div class="gm-member-roles-detail-head">' +
        '<div><h4>' + escapeHtml(prof.display_name) + '</h4>' +
        '<div class="gm-hint-inline gm-mono">' + escapeHtml(acct) + '</div></div>' +
        (kickHtml ? '<div class="gm-actions">' + kickHtml + '</div>' : '') +
      '</div>' +
      '<div class="gm-member-roles-section">' +
        '<div class="gm-member-roles-section-title">已登记设备 · ' + escapeHtml(String(devices.length)) + ' 台</div>' +
        devices.map(function (d) {
          return '<div class="gm-member-roles-device"><span>' + escapeHtml(d.device_name || '设备') + '</span>' +
            '<span class="gm-mono gm-hint-inline">' + escapeHtml(d.vip || '') + '</span></div>';
        }).join('') +
      '</div>' +
      '<div class="gm-member-roles-section">' +
        '<div class="gm-member-roles-section-title">最终有效权限</div>' +
        '<div class="gm-hint">' + (effective.length ? escapeHtml(effective.join('、')) : '仅普通成员能力') + '</div>' +
      '</div>' +
      '<div class="gm-member-roles-section">' +
        '<div class="gm-member-roles-section-title">权限身份</div>' +
        (ownerAccount
          ? '<div class="gm-hint">频道主始终拥有全部权限，不需要分配权限身份。</div>'
          : (permChecks || '<div class="gm-hint">还没有权限身份。</div>')) +
        (!canEdit && !ownerAccount ? '<div class="gm-hint-inline">只有频道主可以调整身份分配。</div>' : '') +
      '</div>' +
      '<div class="gm-member-roles-section">' +
        '<div class="gm-member-roles-section-title">展示标签</div>' +
        (displayChecks || '<div class="gm-hint">还没有展示标签，可在“身份组权限管理”中创建。</div>') +
        (!canEdit ? '<div class="gm-hint-inline">只有频道主可以调整展示标签。</div>' : '') +
      '</div>';
  }

  function openMemberRolesModal() {
    if (!state.activeSpaceId) { return; }
    if (!canManageRoles() && !canRemoveMembers()) {
      showError('没有管理成员身份或移除成员的权限');
      return;
    }
    App.hideProfilePopover();
    state.memberRolesQuery = '';
    if (!state.memberRolesAccount) {
      var first = state.status && state.status.roster && state.status.roster.members && state.status.roster.members[0];
      state.memberRolesAccount = first ? String(first.account_pub || '') : '';
    }
    openModal('member-roles-modal');
    renderMemberRolesList();
    renderMemberRolesDetail();
    loadSpaceRoles(state.activeSpaceId);
  }

  function selectMemberRoleAccount(accountPub) {
    state.memberRolesAccount = String(accountPub || '');
    renderMemberRolesList();
    renderMemberRolesDetail();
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

  function kickMember(accountPub) {
    if (!state.activeSpaceId || !accountPub || !canKickAccount(accountPub)) { return; }
    App.confirmAction('确定将「' + getMemberProfileInfo(accountPub).display_name + '」及全部设备踢出空间？其身份与展示标签会同时清除，历史消息只保留只读。', true).then(function (ok) {
      if (!ok) { return; }
      call('remove_member', {
        space_id: state.activeSpaceId,
        account_pub: accountPub,
        base_head_id: state.rolesHeadId || undefined
      }).then(function (res) {
        if (!res || res.success === false) {
          showError((res && res.error) || '踢出成员失败');
          return;
        }
        if (state.memberRolesAccount === accountPub) { state.memberRolesAccount = ''; }
        state.rolesHeadId = String(res.roster_id || '');
        toast('已踢出成员');
        App.refresh().then(function () { loadSpaceRoles(state.activeSpaceId); });
      }).catch(function (err) {
        showError(String(err && err.message ? err.message : err));
      });
    });
  }

  function removeRoleById(roleId) {
    var target = findRoleById(roleId);
    if (!target || !state.activeSpaceId) { return; }
    App.confirmAction('确定删除「' + target.name + '」？已分配该身份的成员会同时失去它。', true).then(function (ok) {
      if (!ok) { return; }
      call('delete_space_role', {
        space_id: state.activeSpaceId,
        role_id: roleId,
        base_head_id: state.rolesHeadId || undefined
      }).then(function (res) {
        if (!res || res.success === false) {
          showError((res && res.error) || '删除身份失败');
          return;
        }
        if (state.editingRoleId === roleId) { resetRoleEditor(); }
        if (res.member_roles) { state.roleAssignments = normalizeAssignments(res.member_roles); }
        if (res.roster_id) { state.rolesHeadId = String(res.roster_id); }
        toast('已删除身份');
        loadSpaceRoles(state.activeSpaceId);
        App.refresh();
      }).catch(function (err) {
        showError(String(err && err.message ? err.message : err));
      });
    });
  }

  // Compatibility alias for the old profile quick-picker cleanup.
  function toggleMemberRole(accountPub, roleId) {
    addMemberRole(accountPub, roleId);
  }

  App.defaultSystemRoles = defaultSystemRoles;
  App.normalizeRoleItem = normalizeRoleItem;
  App.mergeRolesPayload = mergeRolesPayload;
  App.syncProfilesAndRolesFromStatus = syncProfilesAndRolesFromStatus;
  App.loadSpaceRoles = loadSpaceRoles;
  App.findRoleById = findRoleById;
  App.findRosterMember = findRosterMember;
  App.memberSystemRoleKey = memberSystemRoleKey;
  App.memberCustomRoleIds = memberCustomRoleIds;
  App.memberDisplayGroupRole = memberDisplayGroupRole;
  App.getMemberProfileInfo = getMemberProfileInfo;
  App.canManageRoles = canManageRoles;
  App.canRemoveMembers = canRemoveMembers;
  App.canKickAccount = canKickAccount;
  App.renderRoleQuickPicker = renderRoleQuickPicker;
  App.addMemberRole = addMemberRole;
  App.renderRolesSwatches = renderRolesSwatches;
  App.renderRolePermissionChecks = renderRolePermissionChecks;
  App.syncRoleKindEditor = syncRoleKindEditor;
  App.resetRoleEditor = resetRoleEditor;
  App.startEditRole = startEditRole;
  App.renderRolesModal = renderRolesModal;
  App.openRolesModal = openRolesModal;
  App.saveRoleFromEditor = saveRoleFromEditor;
  App.toggleMemberRole = toggleMemberRole;
  App.openMemberRolesModal = openMemberRolesModal;
  App.renderMemberRolesList = renderMemberRolesList;
  App.renderMemberRolesDetail = renderMemberRolesDetail;
  App.selectMemberRoleAccount = selectMemberRoleAccount;
  App.setMemberRoleChecked = setMemberRoleChecked;
  App.kickMember = kickMember;
  App.removeRoleById = removeRoleById;
})();
