/** group-mesh 成员资料/身份组数据模型与角色管理弹窗。 */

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

  var ROLE_COLOR_PRESETS = [
    '#22d3ee', '#38bdf8', '#818cf8', '#a78bfa', '#f472b6',
    '#fb7185', '#f97316', '#f59e0b', '#34d399', '#94a3b8'
  ];
  var ROLE_ICON_PRESETS = [
    [0x1F451], [0x2B50], [0x1F525], [0x1F3AE], [0x1F3A8], [0x1F3B5], [0x1F319],
    [0x1F30A], [0x1F34A], [0x1F6E1, 0xFE0F], [0x1F48E], [0x2728], [0x26A1], [0x1F33F]
  ].map(function (cps) { return String.fromCodePoint.apply(null, cps); });
  var DEFAULT_OWNER_ICON = String.fromCodePoint(0x1F451);
  var DEFAULT_ADMIN_ICON = String.fromCodePoint(0x1F6E1, 0xFE0F);

  function defaultSystemRoles() {
    return [
      { id: 'owner', name: '群主', color: '#22d3ee', icon: DEFAULT_OWNER_ICON, is_system: true, sort_order: 0 },
      { id: 'admin', name: '管理员', color: '#f59e0b', icon: DEFAULT_ADMIN_ICON, is_system: true, sort_order: 10 },
      { id: 'member', name: '成员', color: '', icon: '', is_system: true, sort_order: 100 }
    ];
  }

  function normalizeRoleItem(raw, idx) {
    if (!raw || typeof raw !== 'object') { return null; }
    var rid = String(raw.id || raw.role_id || '').trim();
    if (!rid) { return null; }
    var isSys = Boolean(raw.is_system || raw.system || rid === 'owner' || rid === 'admin' || rid === 'member');
    var fallbackName = rid === 'owner' ? '群主' : (rid === 'admin' ? '管理员' : (rid === 'member' ? '成员' : rid));
    return {
      id: rid,
      name: String(raw.name || raw.label || fallbackName).trim() || fallbackName,
      color: sanitizeHexColor(raw.color || ''),
      icon: String(raw.icon || '').trim().slice(0, 4),
      is_system: isSys,
      sort_order: typeof raw.sort_order === 'number'
        ? raw.sort_order
        : (typeof raw.position === 'number' ? raw.position : (isSys ? (rid === 'owner' ? 0 : (rid === 'admin' ? 10 : 100)) : 50 + idx))
    };
  }

  function mergeRolesPayload(rawRoles, rawAssignments) {
    var byId = {};
    defaultSystemRoles().forEach(function (r) { byId[r.id] = r; });
    var list = [];
    if (Array.isArray(rawRoles)) {
      list = rawRoles;
    } else if (rawRoles && typeof rawRoles === 'object' && Array.isArray(rawRoles.roles)) {
      list = rawRoles.roles;
      if (!rawAssignments && rawRoles.assignments && typeof rawRoles.assignments === 'object') {
        rawAssignments = rawRoles.assignments;
      }
    }
    var derivedAssignments = {};
    var hasMemberAccounts = false;
    list.forEach(function (item, idx) {
      var norm = normalizeRoleItem(item, idx);
      if (!norm) { return; }
      byId[norm.id] = norm;
      if (!norm.is_system && item && Array.isArray(item.member_accounts)) {
        hasMemberAccounts = true;
        item.member_accounts.forEach(function (acct) {
          var key = String(acct || '').trim();
          if (!key) { return; }
          if (!derivedAssignments[key]) { derivedAssignments[key] = []; }
          if (derivedAssignments[key].indexOf(norm.id) < 0) {
            derivedAssignments[key].push(norm.id);
          }
        });
      }
    });
    var merged = Object.keys(byId).map(function (k) { return byId[k]; });
    merged.sort(function (a, b) {
      if (a.sort_order !== b.sort_order) { return a.sort_order - b.sort_order; }
      return a.name.localeCompare(b.name, 'zh-CN');
    });
    state.roles = merged;
    if (rawAssignments && typeof rawAssignments === 'object') {
      state.roleAssignments = rawAssignments;
    } else if (hasMemberAccounts) {
      state.roleAssignments = derivedAssignments;
    }
  }

  function syncProfilesAndRolesFromStatus(st) {
    if (!st) { return; }
    var incomingProfiles = (st.profiles && typeof st.profiles === 'object') ? st.profiles : {};
    state.profiles = incomingProfiles;
    Object.keys(incomingProfiles).forEach(function (acct) {
      var p = incomingProfiles[acct];
      if (p && p.avatar_sha256) {
        requestAvatar(p.avatar_sha256);
      }
      if (p && p.banner_sha256) {
        requestBanner(p.banner_sha256);
      }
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
      state.roles = defaultSystemRoles();
      state.rolesSupported = true;
    }
    var statusRoles = st.roles || (sp && sp.roles) || null;
    if (statusRoles) {
      mergeRolesPayload(statusRoles, st.role_assignments || null);
    } else if (!state.roles.length) {
      state.roles = defaultSystemRoles();
    }
    // 从 roster 成员对象里提取可能附带的 role_ids / custom_role_ids
    if (st.roster && Array.isArray(st.roster.members)) {
      st.roster.members.forEach(function (m) {
        if (!m || !m.account_pub) { return; }
        var ids = m.role_ids || m.custom_role_ids || m.roles;
        if (Array.isArray(ids)) {
          state.roleAssignments[m.account_pub] = ids.map(String);
        }
      });
    }
  }

  function loadSpaceRoles(spaceId) {
    if (!spaceId) { return Promise.resolve(); }
    return call('list_space_roles', { space_id: spaceId }).then(function (res) {
      if (state.activeSpaceId !== spaceId) { return; }
      if (!res || res.success === false) {
        if (res && res.code === 'unsupported') {
          state.rolesSupported = false;
        }
        return;
      }
      state.rolesSupported = true;
      mergeRolesPayload(res.roles || [], res.assignments || res.member_roles || null);
      if (state.status) {
        App.renderMemberDrawer(state.status);
        if (state.activeProfilePub) { App.renderProfilePopover(state.activeProfilePub); }
      }
      if (window.GroupMeshChat && typeof window.GroupMeshChat.rerenderMessages === 'function') {
        window.GroupMeshChat.rerenderMessages();
      }
      renderRolesModal();
    }).catch(function () {
      /* 后端尚未上线该 API 时优雅降级为默认系统角色 */
    });
  }

  function findRoleById(roleId) {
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

  function memberSystemRoleKey(accountPub) {
    var st = state.status;
    var policy = (st && st.policy) || {};
    if (policy.owner_account && accountPub === policy.owner_account) { return 'owner'; }
    var admins = Array.isArray(policy.admins) ? policy.admins : [];
    for (var i = 0; i < admins.length; i += 1) {
      if (admins[i] && admins[i].account_pub === accountPub) { return 'admin'; }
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
    var sysKey = memberSystemRoleKey(accountPub);
    var customIds = memberCustomRoleIds(accountPub);
    var assignedCustom = customIds.map(findRoleById).filter(Boolean);
    assignedCustom.sort(function (a, b) { return a.sort_order - b.sort_order; });
    if (sysKey === 'owner') {
      return findRoleById('owner') || { id: 'owner', name: '群主', color: '#22d3ee', icon: DEFAULT_OWNER_ICON, is_system: true, sort_order: 0 };
    }
    if (assignedCustom.length) {
      return assignedCustom[0];
    }
    return findRoleById(sysKey) || { id: sysKey, name: sysKey === 'admin' ? '管理员' : '成员', color: '', icon: '', is_system: true, sort_order: sysKey === 'admin' ? 10 : 100 };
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
    if (bannerSha && !bannerUrl) {
      requestBanner(bannerSha);
    }
    if (avatarSha && !avatarUrl) {
      requestAvatar(avatarSha);
    }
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
    if (typeof caps.can_set_admins === 'boolean' && caps.can_set_admins) { return true; }
    return st.space.role === 'owner' || st.space.role === 'admin';
  }

  // ── 角色与标签管理弹窗 ──────────────────────────────────────────────────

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

  function resetRoleEditor() {
    state.editingRoleId = '';
    if (el('role-editor-title')) { el('role-editor-title').textContent = '新建自定义标签'; }
    if (el('role-edit-name')) { el('role-edit-name').value = ''; }
    if (el('role-edit-icon')) { el('role-edit-icon').value = ''; }
    if (el('role-edit-color')) { el('role-edit-color').value = '#22d3ee'; }
    if (el('btn-role-save')) { el('btn-role-save').textContent = '添加标签'; }
    if (el('btn-role-reset')) { el('btn-role-reset').hidden = true; }
  }

  function startEditRole(roleId) {
    var r = findRoleById(roleId);
    if (!r) { return; }
    state.editingRoleId = r.id;
    if (el('role-editor-title')) {
      el('role-editor-title').textContent = r.is_system ? ('编辑系统角色：' + r.name) : ('编辑标签：' + r.name);
    }
    if (el('role-edit-name')) { el('role-edit-name').value = r.name || ''; }
    if (el('role-edit-icon')) { el('role-edit-icon').value = r.icon || ''; }
    if (el('role-edit-color')) { el('role-edit-color').value = sanitizeHexColor(r.color) || '#22d3ee'; }
    if (el('btn-role-save')) { el('btn-role-save').textContent = '保存修改'; }
    if (el('btn-role-reset')) { el('btn-role-reset').hidden = false; }
  }

  function renderRolesModal() {
    var listEl = el('roles-list');
    if (!listEl) { return; }
    if (!state.roles.length) {
      state.roles = defaultSystemRoles();
    }
    listEl.innerHTML = state.roles.map(function (r) {
      var safeC = sanitizeHexColor(r.color);
      return (
        '<div class="gm-role-item">' +
          '<div class="gm-role-item-main">' +
            '<span class="gm-profile-pill"' + (safeC ? (' style="--gm-pill-c:' + escapeHtml(safeC) + '"') : '') + '>' +
              (r.icon ? ('<span>' + escapeHtml(r.icon) + '</span> ') : '') +
              escapeHtml(r.name) +
            '</span>' +
            (r.is_system ? '<span class="gm-hint-inline">系统角色</span>' : '<span class="gm-hint-inline">自定义标签</span>') +
          '</div>' +
          '<div class="gm-actions">' +
            '<button type="button" class="btn btn-sm" data-edit-role="' + escapeHtml(r.id) + '">编辑</button>' +
            (!r.is_system
              ? '<button type="button" class="btn btn-sm btn-danger" data-delete-role="' + escapeHtml(r.id) + '">删除</button>'
              : '') +
          '</div>' +
        '</div>'
      );
    }).join('');
  }

  function openRolesModal() {
    if (!state.activeSpaceId) { return; }
    App.hideProfilePopover();
    renderRolesSwatches();
    resetRoleEditor();
    renderRolesModal();
    openModal('roles-modal');
    loadSpaceRoles(state.activeSpaceId);
  }

  function saveRoleFromEditor() {
    if (!state.activeSpaceId) { return; }
    var name = (el('role-edit-name') && el('role-edit-name').value || '').trim();
    var icon = (el('role-edit-icon') && el('role-edit-icon').value || '').trim().slice(0, 4);
    var color = sanitizeHexColor((el('role-edit-color') && el('role-edit-color').value) || '');
    if (!name) {
      showError('角色或标签名称不能为空');
      return;
    }
    var payload = {
      space_id: state.activeSpaceId,
      name: name,
      color: color,
      icon: icon
    };
    if (state.editingRoleId) {
      payload.role_id = state.editingRoleId;
    }
    call('upsert_space_role', payload).then(function (res) {
      if (!res || res.success === false) {
        if (res && res.code === 'unsupported') {
          toast('当前版本后端暂不支持保存自定义角色');
          return;
        }
        showError((res && res.error) || '保存角色失败');
        return;
      }
      if (Array.isArray(res.roles)) {
        mergeRolesPayload(res.roles, null);
      }
      resetRoleEditor();
      toast('已保存角色设置');
      loadSpaceRoles(state.activeSpaceId);
      App.refresh();
    }).catch(function (err) {
      showError(String(err && err.message ? err.message : err));
    });
  }

  function toggleMemberRole(accountPub, roleId) {
    if (!state.activeSpaceId || !accountPub || !roleId) { return; }
    var current = memberCustomRoleIds(accountPub).slice();
    var idx = current.indexOf(roleId);
    if (idx >= 0) {
      current.splice(idx, 1);
    } else {
      current.push(roleId);
    }
    state.roleAssignments[accountPub] = current;
    App.renderProfilePopover(accountPub);
    App.renderMemberDrawer(state.status);
    call('set_member_roles', {
      space_id: state.activeSpaceId,
      account_pub: accountPub,
      role_ids: current
    }).then(function (res) {
      if (!res || res.success === false) {
        if (res && res.code === 'unsupported') {
          toast('当前版本后端暂不支持分配自定义标签');
        } else {
          showError((res && res.error) || '更新成员标签失败');
        }
        loadSpaceRoles(state.activeSpaceId);
        return;
      }
      if (Array.isArray(res.roles)) {
        mergeRolesPayload(res.roles, null);
        App.renderMemberDrawer(state.status);
        if (state.activeProfilePub) { App.renderProfilePopover(state.activeProfilePub); }
      }
      toast('已更新成员标签');
      if (window.GroupMeshChat && typeof window.GroupMeshChat.rerenderMessages === 'function') {
        window.GroupMeshChat.rerenderMessages();
      }
    }).catch(function () {
      toast('当前版本后端暂不支持分配自定义标签');
      loadSpaceRoles(state.activeSpaceId);
    });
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
  App.renderRolesSwatches = renderRolesSwatches;
  App.resetRoleEditor = resetRoleEditor;
  App.startEditRole = startEditRole;
  App.renderRolesModal = renderRolesModal;
  App.openRolesModal = openRolesModal;
  App.saveRoleFromEditor = saveRoleFromEditor;
  App.toggleMemberRole = toggleMemberRole;
})();
