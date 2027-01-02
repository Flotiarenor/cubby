/** group-mesh 「空间管理」独立双栏主从工作台。 */

(function () {
  'use strict';

  var App = window.GroupMeshApp;
  var state = App.state;
  var el = App.el;
  var call = App.call;
  var escapeHtml = App.escapeHtml;
  var sanitizeHexColor = App.sanitizeHexColor;
  var formatTime = App.formatTime;
  var shortKey = App.shortKey;
  var showError = App.showError;
  var toast = App.toast;
  var avatarCircleHtml = App.avatarCircleHtml;
  var findRoleById = App.findRoleById;
  var findRosterMember = App.findRosterMember;
  var isOwnerAccount = App.isOwnerAccount;
  var memberCustomRoleIds = App.memberCustomRoleIds;
  var getMemberProfileInfo = App.getMemberProfileInfo;
  var canManageRoles = App.canManageRoles;
  var canRemoveMembers = App.canRemoveMembers;
  var canKickAccount = App.canKickAccount;
  var permissionSummary = App.permissionSummary;
  var mergeRolesPayload = App.mergeRolesPayload;
  var loadSpaceRoles = App.loadSpaceRoles;
  var setMemberRoleChecked = App.setMemberRoleChecked;
  var kickMember = App.kickMember;
  var removeRoleById = App.removeRoleById;
  var implicitRole = App.implicitRole;
  var PERMISSION_GROUPS = App.PERMISSION_GROUPS;
  var ROLE_PERMISSIONS = App.ROLE_PERMISSIONS;
  var PERMISSION_LABELS = App.PERMISSION_LABELS;
  var ROLE_COLOR_PRESETS = App.ROLE_COLOR_PRESETS;
  var ROLE_ICON_PRESETS = App.ROLE_ICON_PRESETS;

  var GOV_SECTIONS = ['roles', 'members', 'approvals', 'settings', 'advanced'];
  var govEventsBound = false;

  function pillHtml(name, icon, color) {
    var safeC = sanitizeHexColor(color);
    return '<span class="gm-profile-pill"' + (safeC ? (' style="--gm-pill-c:' + escapeHtml(safeC) + '"') : '') + '>' +
      (icon ? ('<span>' + escapeHtml(icon) + '</span> ') : '') +
      escapeHtml(name || '未命名') +
    '</span>';
  }

  function rosterMembers() {
    var st = state.status;
    return (st && st.roster && Array.isArray(st.roster.members))
      ? st.roster.members.filter(function (m) { return m && m.account_pub; })
      : [];
  }

  function countMembersForRole(roleId) {
    var members = rosterMembers();
    if (roleId === 'owner') {
      return members.filter(function (m) { return isOwnerAccount(m.account_pub); }).length;
    }
    if (roleId === 'member') {
      return members.length;
    }
    return members.filter(function (m) {
      return memberCustomRoleIds(m.account_pub).indexOf(roleId) >= 0;
    }).length;
  }

  function createDraftFromRole(role) {
    if (!role) {
      return {
        isNew: true,
        kind: 'display',
        name: '',
        icon: '',
        color: '#22d3ee',
        permissions: [],
        position: 50
      };
    }
    return {
      isNew: false,
      id: role.id,
      kind: role.kind || 'display',
      name: role.name || '',
      icon: role.icon || '',
      color: sanitizeHexColor(role.color) || '#22d3ee',
      permissions: Array.isArray(role.permissions) ? role.permissions.slice() : [],
      position: typeof role.position === 'number' ? role.position : 50
    };
  }

  function ensureSelectedRole() {
    if (state.govRoleId === '__new__') {
      if (!state.govRoleDraft || !state.govRoleDraft.isNew) {
        state.govRoleDraft = createDraftFromRole(null);
      }
      return null;
    }
    if (state.govRoleId === 'owner' || state.govRoleId === 'member') {
      return implicitRole(state.govRoleId);
    }
    var found = state.govRoleId ? findRoleById(state.govRoleId) : null;
    if (!found) {
      if (state.roles.length) {
        found = state.roles[0];
        state.govRoleId = found.id;
      } else {
        state.govRoleId = 'owner';
        return implicitRole('owner');
      }
    }
    if (!state.govRoleDraft || state.govRoleDraft.isNew || state.govRoleDraft.id !== found.id) {
      state.govRoleDraft = createDraftFromRole(found);
    }
    return found;
  }

  function syncGovNav() {
    var nav = el('gov-nav');
    if (!nav) { return; }
    var active = GOV_SECTIONS.indexOf(state.govSection) >= 0 ? state.govSection : 'roles';
    state.govSection = active;
    var buttons = nav.querySelectorAll('[data-gov-section]');
    for (var i = 0; i < buttons.length; i += 1) {
      var key = buttons[i].getAttribute('data-gov-section') || '';
      var isAct = key === active;
      buttons[i].classList.toggle('is-active', isAct);
      buttons[i].setAttribute('aria-current', isAct ? 'page' : 'false');
    }
    GOV_SECTIONS.forEach(function (sec) {
      var pane = el('gov-pane-' + sec);
      if (pane) { pane.hidden = sec !== active; }
    });

    var st = state.status;
    var pendingCount = (st && Array.isArray(st.pending_requests)) ? st.pending_requests.length : 0;
    var approvalBadge = el('gov-badge-approvals');
    if (approvalBadge) {
      approvalBadge.hidden = pendingCount <= 0;
      approvalBadge.textContent = String(pendingCount);
    }
    var conflicted = Boolean(st && st.space && st.space.conflicted);
    var advBadge = el('gov-badge-advanced');
    if (advBadge) {
      advBadge.hidden = !conflicted;
      advBadge.textContent = '!';
    }

    var notice = el('gov-readonly-notice');
    if (notice) {
      var canEdit = canManageRoles();
      var showNotice = Boolean(st && st.space && !canEdit && active === 'roles');
      notice.hidden = !showNotice;
      if (showNotice) {
        notice.textContent = '仅频道主主设备可修改身份组与权限分配，当前为只读视图。';
      }
    }
  }

  // ── 分区 1：身份组与权限 ────────────────────────────────────────────────

  function roleListRowHtml(role, opts) {
    var active = state.govRoleId === role.id;
    var count = countMembersForRole(role.id);
    var safeC = sanitizeHexColor(role.color);
    var controls = '';
    if (opts && opts.reorderable && canManageRoles()) {
      controls =
        '<span class="gm-gov-role-move">' +
          '<button type="button" class="gm-icon-btn" data-gov-role-move="up" data-role-id="' + escapeHtml(role.id) + '"' +
            (opts.isFirst ? ' disabled' : '') + ' aria-label="上移 ' + escapeHtml(role.name) + '" title="上移">↑</button>' +
          '<button type="button" class="gm-icon-btn" data-gov-role-move="down" data-role-id="' + escapeHtml(role.id) + '"' +
            (opts.isLast ? ' disabled' : '') + ' aria-label="下移 ' + escapeHtml(role.name) + '" title="下移">↓</button>' +
        '</span>';
    }
    return (
      '<div class="gm-gov-role-row' + (active ? ' is-active' : '') + '">' +
        '<button type="button" class="gm-gov-role-select" data-gov-role-select="' + escapeHtml(role.id) + '">' +
          '<span class="gm-gov-role-dot"' + (safeC ? (' style="background:' + escapeHtml(safeC) + '"') : '') + '></span>' +
          '<span class="gm-gov-role-label">' +
            (role.icon ? ('<span class="gm-gov-role-ico">' + escapeHtml(role.icon) + '</span>') : '') +
            '<span>' + escapeHtml(role.name) + '</span>' +
          '</span>' +
          '<span class="gm-gov-role-count">' + escapeHtml(String(count)) + '</span>' +
        '</button>' +
        controls +
      '</div>'
    );
  }

  function renderRoleMembersRows(roleId, query) {
    var members = rosterMembers();
    var q = String(query || '').trim().toLowerCase();
    var filtered = members.filter(function (m) {
      if (!q) { return true; }
      var prof = getMemberProfileInfo(m.account_pub);
      var text = [prof.display_name, m.name, m.account_pub].filter(Boolean).join(' ').toLowerCase();
      return text.indexOf(q) >= 0;
    });
    if (!filtered.length) {
      return '<div class="empty-state empty-state--inline"><div class="empty-state-text">没有匹配的成员</div></div>';
    }
    var role = findRoleById(roleId);
    var editable = canManageRoles();
    return filtered.map(function (m) {
      var acct = m.account_pub;
      var prof = getMemberProfileInfo(acct);
      var assigned = memberCustomRoleIds(acct).indexOf(roleId) >= 0;
      var ownerLocked = Boolean(role && role.kind === 'permission' && isOwnerAccount(acct));
      var disabled = !editable || ownerLocked;
      return (
        '<label class="gm-gov-inline-member' + (disabled ? ' is-disabled' : '') + '">' +
          '<input type="checkbox" data-member-role-check="1" data-member-acct="' + escapeHtml(acct) + '"' +
            ' data-role-id="' + escapeHtml(roleId) + '"' + (assigned ? ' checked' : '') + (disabled ? ' disabled' : '') + '>' +
          avatarCircleHtml(prof.display_name, acct, 'gm-avatar-sm', prof.avatar_url, prof.avatar_sha256) +
          '<span class="gm-gov-inline-member-meta">' +
            '<span class="gm-gov-inline-member-name">' + escapeHtml(prof.display_name) + '</span>' +
            '<span class="gm-hint-inline gm-mono">' + escapeHtml(shortKey(acct)) +
              (ownerLocked ? ' · 频道主拥有全部权限' : '') + '</span>' +
          '</span>' +
        '</label>'
      );
    }).join('');
  }

  function renderPermissionGroupsHtml(selectedPerms, disabled) {
    var list = Array.isArray(selectedPerms) ? selectedPerms : [];
    return PERMISSION_GROUPS.map(function (group) {
      var rows = group.items.map(function (pair) {
        var key = pair[0];
        var label = pair[1];
        var checked = list.indexOf(key) >= 0;
        return (
          '<label class="gm-gov-perm-row' + (disabled ? ' is-disabled' : '') + '">' +
            '<span class="gm-gov-perm-name">' + escapeHtml(label) + '</span>' +
            '<input type="checkbox" class="gm-switch-input" data-gov-draft-perm="' + escapeHtml(key) + '"' +
              (checked ? ' checked' : '') + (disabled ? ' disabled' : '') + ' role="switch" aria-checked="' + (checked ? 'true' : 'false') + '">' +
          '</label>'
        );
      }).join('');
      return (
        '<div class="gm-gov-perm-group">' +
          '<div class="gm-gov-perm-group-title">' + escapeHtml(group.title) + '</div>' +
          rows +
        '</div>'
      );
    }).join('');
  }

  function renderRoleDisplayFormHtml(draft, editable, isNew) {
    var swatches = ROLE_ICON_PRESETS.map(function (em) {
      return '<button type="button" class="gm-emoji-chip" data-gov-pick-icon="' + escapeHtml(em) + '"' +
        (editable ? '' : ' disabled') + '>' + escapeHtml(em) + '</button>';
    }).join('');
    var colors = ROLE_COLOR_PRESETS.map(function (c) {
      return '<button type="button" class="gm-color-swatch" data-gov-pick-color="' + escapeHtml(c) + '"' +
        ' style="background:' + escapeHtml(c) + '" aria-label="选择颜色 ' + escapeHtml(c) + '"' +
        (editable ? '' : ' disabled') + '></button>';
    }).join('');
    return (
      '<div class="gm-gov-preview-box">' +
        '<span class="gm-hint-inline">预览</span>' +
        '<span id="gov-role-live-preview">' + pillHtml(draft.name, draft.icon, draft.color) + '</span>' +
      '</div>' +
      (isNew
        ? '<label class="gm-field"><span>类型</span>' +
            '<select id="gov-role-kind" data-gov-draft-field="kind"' + (editable ? '' : ' disabled') + '>' +
              '<option value="permission"' + (draft.kind === 'permission' ? ' selected' : '') + '>权限身份（携带管理权限）</option>' +
              '<option value="display"' + (draft.kind === 'display' ? ' selected' : '') + '>展示标签（仅标识与分组）</option>' +
            '</select>' +
          '</label>'
        : '') +
      '<div class="gm-form-grid">' +
        '<label class="gm-field"><span>名称</span>' +
          '<input type="text" id="gov-role-name" data-gov-draft-field="name" maxlength="24"' +
            ' value="' + escapeHtml(draft.name) + '" placeholder="输入身份组名称"' + (editable ? '' : ' disabled') + '>' +
        '</label>' +
        '<label class="gm-field"><span>图标（可选）</span>' +
          '<input type="text" id="gov-role-icon" data-gov-draft-field="icon" maxlength="4"' +
            ' value="' + escapeHtml(draft.icon) + '" placeholder="字符或表情"' + (editable ? '' : ' disabled') + '>' +
        '</label>' +
      '</div>' +
      '<div class="gm-emoji-swatches">' + swatches + '</div>' +
      '<div class="gm-field"><span>配色</span>' +
        '<div class="gm-color-row">' +
          '<div class="gm-color-swatches">' + colors + '</div>' +
          '<input type="color" id="gov-role-color" data-gov-draft-field="color" value="' + escapeHtml(sanitizeHexColor(draft.color) || '#22d3ee') + '"' +
            ' aria-label="自定义颜色"' + (editable ? '' : ' disabled') + '>' +
        '</div>' +
      '</div>'
    );
  }

  function renderRolesSection() {
    var pane = el('gov-pane-roles');
    if (!pane) { return; }
    var st = state.status;
    if (!st || !st.space) {
      pane.innerHTML = '<div class="empty-state empty-state--inline"><div class="empty-state-text">未选择空间</div></div>';
      return;
    }
    var editable = canManageRoles();
    var selected = ensureSelectedRole();
    if (!state.govRoleDraft) {
      state.govRoleDraft = createDraftFromRole(selected);
    }
    var draft = state.govRoleDraft;
    var permRoles = state.roles.filter(function (r) { return r.kind === 'permission'; });
    var displayRoles = state.roles.filter(function (r) { return r.kind === 'display'; });

    var listHtml =
      '<div class="gm-gov-role-list-head">' +
        '<strong>身份组</strong>' +
        (editable && state.govRoleId !== '__new__'
          ? '<button type="button" class="btn btn-sm btn-primary" id="btn-gov-new-role">+ 新建身份组</button>'
          : '') +
      '</div>' +
      '<div class="gm-gov-role-group">' +
        '<div class="gm-gov-role-group-title">系统基线</div>' +
        roleListRowHtml(implicitRole('owner'), { reorderable: false }) +
        roleListRowHtml(implicitRole('member'), { reorderable: false }) +
      '</div>' +
      '<div class="gm-gov-role-group">' +
        '<div class="gm-gov-role-group-title">权限身份</div>' +
        (permRoles.length
          ? permRoles.map(function (r, idx) {
              return roleListRowHtml(r, { reorderable: true, isFirst: idx === 0, isLast: idx === permRoles.length - 1 });
            }).join('')
          : '<div class="gm-gov-empty-line">暂无权限身份</div>') +
      '</div>' +
      '<div class="gm-gov-role-group">' +
        '<div class="gm-gov-role-group-title">展示标签</div>' +
        (displayRoles.length
          ? displayRoles.map(function (r, idx) {
              return roleListRowHtml(r, { reorderable: true, isFirst: idx === 0, isLast: idx === displayRoles.length - 1 });
            }).join('')
          : '<div class="gm-gov-empty-line">暂无展示标签</div>') +
      '</div>';

    var detailHtml = '';
    if (state.govRoleId === '__new__') {
      detailHtml =
        '<div class="gm-gov-detail-head">' +
          '<div><h3>新建身份组</h3></div>' +
        '</div>' +
        '<div class="gm-gov-detail-card">' +
          renderRoleDisplayFormHtml(draft, editable, true) +
          (draft.kind === 'permission'
            ? '<div class="gm-gov-subblock">' + renderPermissionGroupsHtml(draft.permissions, !editable) + '</div>'
            : '<div class="gm-hint-inline">展示标签仅用于成员标识与分组显示，不授予管理权限。</div>') +
          '<div class="gm-actions gm-gov-detail-actions">' +
            '<button type="button" class="btn btn-sm" id="btn-gov-role-cancel-new">取消</button>' +
            '<button type="button" class="btn btn-sm btn-primary" id="btn-gov-role-save"' + (editable ? '' : ' disabled') + '>创建身份组</button>' +
          '</div>' +
        '</div>';
    } else if (selected && selected.is_system) {
      var isOwnerSys = selected.id === 'owner';
      detailHtml =
        '<div class="gm-gov-detail-head">' +
          '<div class="gm-gov-detail-title">' +
            pillHtml(selected.name, selected.icon, selected.color) +
            '<span class="gm-badge gm-badge-muted">系统基线</span>' +
            '<span class="gm-hint-inline">' + escapeHtml(String(countMembersForRole(selected.id))) + ' 人</span>' +
          '</div>' +
        '</div>' +
        '<div class="gm-gov-detail-card">' +
          renderRoleDisplayFormHtml(draft, editable, false) +
          '<div class="gm-hint-inline">' +
            (isOwnerSys
              ? '顺序固定在最高位，默认拥有全部管理权限，仅支持调整名称、图标与配色。'
              : '顺序固定在最低位，为未分配其他身份成员的默认基线，仅支持调整名称、图标与配色。') +
          '</div>' +
          (editable
            ? '<div class="gm-actions gm-gov-detail-actions">' +
                '<button type="button" class="btn btn-sm" id="btn-gov-role-reset">重置</button>' +
                '<button type="button" class="btn btn-sm btn-primary" id="btn-gov-role-save">保存</button>' +
              '</div>'
            : '') +
        '</div>';
    } else if (selected) {
      var tab = state.govRoleTab || 'display';
      var kindBadge = selected.kind === 'permission'
        ? '<span class="gm-badge gm-badge-admin">权限身份</span>'
        : '<span class="gm-badge gm-badge-muted">展示标签</span>';
      var tabBody = '';
      if (tab === 'display') {
        tabBody =
          renderRoleDisplayFormHtml(draft, editable, false) +
          (editable
            ? '<div class="gm-actions gm-gov-detail-actions">' +
                '<button type="button" class="btn btn-sm btn-danger gm-footer-lead" data-delete-role="' + escapeHtml(selected.id) + '">删除</button>' +
                '<button type="button" class="btn btn-sm" id="btn-gov-role-reset">重置</button>' +
                '<button type="button" class="btn btn-sm btn-primary" id="btn-gov-role-save">保存</button>' +
              '</div>'
            : '');
      } else if (tab === 'permissions') {
        if (selected.kind === 'display') {
          tabBody = '<div class="empty-state empty-state--inline"><div class="empty-state-text">无管理权限</div>' +
            '<div class="empty-state-hint">展示标签仅用于成员标识与分组显示，不授予管理权限。</div></div>';
        } else {
          tabBody =
            renderPermissionGroupsHtml(draft.permissions, !editable) +
            (editable
              ? '<div class="gm-actions gm-gov-detail-actions">' +
                  '<button type="button" class="btn btn-sm" id="btn-gov-role-reset">重置</button>' +
                  '<button type="button" class="btn btn-sm btn-primary" id="btn-gov-role-save">保存</button>' +
                '</div>'
              : '');
        }
      } else {
        tabBody =
          '<input type="search" id="gov-role-member-search" class="gm-gov-search"' +
            ' placeholder="搜索成员昵称或 ID" value="' + escapeHtml(state.govRoleMemberQuery || '') + '" autocomplete="off">' +
          '<div id="gov-role-member-rows" class="gm-gov-inline-members">' +
            renderRoleMembersRows(selected.id, state.govRoleMemberQuery) +
          '</div>';
      }

      detailHtml =
        '<div class="gm-gov-detail-head">' +
          '<div class="gm-gov-detail-title">' +
            pillHtml(selected.name, selected.icon, selected.color) +
            kindBadge +
            '<span class="gm-hint-inline">' + escapeHtml(String(countMembersForRole(selected.id))) + ' 人</span>' +
          '</div>' +
        '</div>' +
        '<div class="gm-segmented gm-gov-tabs" role="tablist">' +
          '<button type="button" class="gm-seg-btn' + (tab === 'display' ? ' is-active' : '') + '" data-gov-role-tab="display" role="tab" aria-selected="' + (tab === 'display' ? 'true' : 'false') + '">显示设置</button>' +
          '<button type="button" class="gm-seg-btn' + (tab === 'permissions' ? ' is-active' : '') + '" data-gov-role-tab="permissions" role="tab" aria-selected="' + (tab === 'permissions' ? 'true' : 'false') + '">权限设置</button>' +
          '<button type="button" class="gm-seg-btn' + (tab === 'members' ? ' is-active' : '') + '" data-gov-role-tab="members" role="tab" aria-selected="' + (tab === 'members' ? 'true' : 'false') + '">管理成员</button>' +
        '</div>' +
        '<div class="gm-gov-detail-card">' + tabBody + '</div>';
    }

    pane.innerHTML =
      '<div class="gm-gov-split">' +
        '<div class="gm-gov-master">' + listHtml + '</div>' +
        '<div class="gm-gov-detail">' + detailHtml + '</div>' +
      '</div>';
  }

  function saveGovRoleDraft() {
    if (!state.activeSpaceId || !canManageRoles()) {
      showError('仅频道主主设备可修改身份组与权限分配');
      return;
    }
    var draft = state.govRoleDraft;
    if (!draft) { return; }
    var name = String(draft.name || '').trim();
    var icon = String(draft.icon || '').trim();
    var color = sanitizeHexColor(draft.color || '') || '#22d3ee';
    var kind = draft.kind === 'permission' ? 'permission' : 'display';
    if (!name) {
      showError('身份组名称不能为空');
      return;
    }
    var perms = kind === 'permission' ? (draft.permissions || []).slice() : [];
    if (kind === 'permission' && !perms.length) {
      showError('权限身份至少需要开启一项权限');
      return;
    }
    var payload = {
      space_id: state.activeSpaceId,
      name: name,
      kind: kind,
      permissions: perms,
      color: color,
      icon: icon,
      base_head_id: state.rolesHeadId || undefined
    };
    if (!draft.isNew && draft.id) {
      payload.role_id = draft.id;
      payload.position = draft.position;
    }
    call('upsert_space_role', payload).then(function (res) {
      if (!res || res.success === false) {
        showError((res && res.error) || '保存身份组失败');
        return;
      }
      if (Array.isArray(res.roles)) {
        mergeRolesPayload(res.roles, res.member_roles || res.assignments || null);
      }
      if (res.role && res.role.role_id) {
        state.govRoleId = String(res.role.role_id);
      } else if (res.role_id) {
        state.govRoleId = String(res.role_id);
      } else if (draft.isNew && state.roles.length) {
        var matched = state.roles.filter(function (r) { return r.name === name && r.kind === kind; });
        state.govRoleId = matched.length ? matched[matched.length - 1].id : state.roles[state.roles.length - 1].id;
      }
      if (res.roster_id) { state.rolesHeadId = String(res.roster_id); }
      state.govRoleDraft = null;
      toast('已保存身份组设置');
      loadSpaceRoles(state.activeSpaceId);
      App.refresh();
    }).catch(function (err) {
      showError(String(err && err.message ? err.message : err));
    });
  }

  function moveRoleOrder(roleId, direction) {
    if (!state.activeSpaceId || !canManageRoles()) { return; }
    var target = findRoleById(roleId);
    if (!target || target.is_system) { return; }
    var group = state.roles.filter(function (r) { return r.kind === target.kind; });
    var idx = -1;
    for (var i = 0; i < group.length; i += 1) {
      if (group[i].id === roleId) { idx = i; break; }
    }
    var swapIdx = direction === 'up' ? idx - 1 : idx + 1;
    if (idx < 0 || swapIdx < 0 || swapIdx >= group.length) { return; }
    var other = group[swapIdx];
    var posA = typeof target.position === 'number' ? target.position : (idx + 1) * 10;
    var posB = typeof other.position === 'number' ? other.position : (swapIdx + 1) * 10;
    if (posA === posB) {
      posA = (idx + 1) * 10;
      posB = (swapIdx + 1) * 10;
    }
    call('upsert_space_role', {
      space_id: state.activeSpaceId,
      role_id: target.id,
      name: target.name,
      kind: target.kind,
      permissions: target.permissions,
      color: target.color,
      icon: target.icon,
      position: posB,
      base_head_id: state.rolesHeadId || undefined
    }).then(function (res1) {
      if (!res1 || res1.success === false) {
        showError((res1 && res1.error) || '调整排序失败');
        return;
      }
      var nextHead = String(res1.roster_id || state.rolesHeadId || '');
      return call('upsert_space_role', {
        space_id: state.activeSpaceId,
        role_id: other.id,
        name: other.name,
        kind: other.kind,
        permissions: other.permissions,
        color: other.color,
        icon: other.icon,
        position: posA,
        base_head_id: nextHead || undefined
      }).then(function (res2) {
        if (!res2 || res2.success === false) {
          showError((res2 && res2.error) || '调整排序失败');
        } else {
          toast('已调整顺序');
        }
        return loadSpaceRoles(state.activeSpaceId);
      });
    }).catch(function (err) {
      showError(String(err && err.message ? err.message : err));
    });
  }

  // ── 分区 2：成员管理 ────────────────────────────────────────────────────

  function memberMatchesFilter(member) {
    var acct = String(member.account_pub || '');
    var q = String(state.govMemberQuery || '').trim().toLowerCase();
    var filter = String(state.govMemberRoleFilter || '');
    if (filter === 'owner' && !isOwnerAccount(acct)) { return false; }
    if (filter === 'member' && isOwnerAccount(acct)) { return false; }
    if (filter && filter !== 'owner' && filter !== 'member') {
      if (memberCustomRoleIds(acct).indexOf(filter) < 0) { return false; }
    }
    if (!q) { return true; }
    var prof = getMemberProfileInfo(acct);
    var parts = [prof.display_name, member.name, acct];
    (member.devices || []).forEach(function (d) { parts.push(d.device_name || ''); });
    return parts.filter(Boolean).join(' ').toLowerCase().indexOf(q) >= 0;
  }

  function renderMemberListHtml() {
    var filtered = rosterMembers().filter(memberMatchesFilter);
    if (!filtered.length) {
      return '<div class="empty-state empty-state--inline"><div class="empty-state-text">没有匹配的成员</div></div>';
    }
    return filtered.map(function (m) {
      var acct = m.account_pub;
      var prof = getMemberProfileInfo(acct);
      var role = prof.group_role || implicitRole('member');
      var devCount = Array.isArray(m.devices) ? m.devices.length : 0;
      var active = acct === state.govSelectedMember ? ' is-active' : '';
      return (
        '<button type="button" class="gm-gov-member-row' + active + '" data-gov-member-select="' + escapeHtml(acct) + '">' +
          avatarCircleHtml(prof.display_name, acct, 'gm-avatar-sm', prof.avatar_url, prof.avatar_sha256) +
          '<span class="gm-gov-member-row-text">' +
            '<span class="gm-gov-member-row-name"' + (prof.role_color ? (' style="color:' + escapeHtml(prof.role_color) + '"') : '') + '>' +
              escapeHtml(prof.display_name) +
            '</span>' +
            '<span class="gm-hint-inline">' + escapeHtml(role.name) + ' · ' + escapeHtml(String(devCount)) + ' 台设备</span>' +
          '</span>' +
        '</button>'
      );
    }).join('');
  }

  function renderMemberDetailHtml() {
    var acct = state.govSelectedMember;
    var member = acct ? findRosterMember(acct) : null;
    if (!member) {
      return '<div class="empty-state empty-state--inline"><div class="empty-state-text">从左侧选择成员查看详情</div></div>';
    }
    var st = state.status;
    var prof = getMemberProfileInfo(acct);
    var ownerTarget = isOwnerAccount(acct);
    var assigned = memberCustomRoleIds(acct);
    var permRoles = state.roles.filter(function (r) { return r.kind === 'permission'; });
    var displayRoles = state.roles.filter(function (r) { return r.kind === 'display'; });
    var devices = Array.isArray(member.devices) ? member.devices : [];
    var myDev = (st && st.account && st.account.device_key) || '';
    var editableRoles = canManageRoles();
    var canRemoveDev = Boolean(st && st.capabilities && st.capabilities.can_remove_member && st.space && (
      st.space.role === 'owner'
        ? (!ownerTarget || devices.length > 1)
        : (prof.system_role === 'member')
    ));
    var effective = [];
    if (ownerTarget) {
      effective = ROLE_PERMISSIONS.map(function (p) { return p[1]; });
    } else {
      permRoles.forEach(function (r) {
        if (assigned.indexOf(r.id) < 0) { return; }
        (r.permissions || []).forEach(function (p) {
          var label = PERMISSION_LABELS[p] || p;
          if (effective.indexOf(label) < 0) { effective.push(label); }
        });
      });
    }

    function roleCheckRow(role, disabled) {
      var checked = assigned.indexOf(role.id) >= 0;
      var safeColor = sanitizeHexColor(role.color);
      var detailHtml = '';
      if (role.kind === 'permission') {
        var perms = Array.isArray(role.permissions) ? role.permissions : [];
        if (perms.length) {
          detailHtml = perms.map(function (p) {
            return '<span class="gm-member-role-perm-pill">' + escapeHtml(PERMISSION_LABELS[p] || p) + '</span>';
          }).join('');
        } else {
          detailHtml = '<span class="gm-hint-inline">' + escapeHtml(permissionSummary(role)) + '</span>';
        }
      } else {
        detailHtml = '<span class="gm-hint-inline">仅展示标识，不授予管理权限</span>';
      }
      return (
        '<label class="gm-member-role-check' + (checked ? ' is-checked' : '') + (disabled ? ' is-disabled' : '') + '">' +
          '<span class="gm-member-role-check-head">' +
            '<input type="checkbox" data-member-role-check="1" data-member-acct="' + escapeHtml(acct) + '"' +
              ' data-role-id="' + escapeHtml(role.id) + '"' + (checked ? ' checked' : '') + (disabled ? ' disabled' : '') + '>' +
            (safeColor ? ('<span class="gm-gov-role-dot" style="background:' + escapeHtml(safeColor) + '"></span>') : '') +
            (role.icon ? ('<span class="gm-member-role-check-ico" aria-hidden="true">' + escapeHtml(role.icon) + '</span>') : '') +
            '<span class="gm-member-role-check-name">' + escapeHtml(role.name) + '</span>' +
          '</span>' +
          '<span class="gm-member-role-check-detail">' + detailHtml + '</span>' +
        '</label>'
      );
    }

    return (
      '<div class="gm-gov-detail-card">' +
        '<div class="gm-gov-member-head">' +
          '<div class="gm-gov-member-identity">' +
            avatarCircleHtml(prof.display_name, acct, 'gm-avatar-lg', prof.avatar_url, prof.avatar_sha256) +
            '<div class="gm-gov-member-identity-meta">' +
              '<h3>' + escapeHtml(prof.display_name) + '</h3>' +
              '<button type="button" class="gm-profile-id gm-mono" data-copy-text="' + escapeHtml(acct) + '" title="点击复制 ID">' +
                escapeHtml(shortKey(acct)) + ' · 复制 ID' +
              '</button>' +
            '</div>' +
          '</div>' +
          (canKickAccount(acct)
            ? '<button type="button" class="btn btn-sm btn-danger gm-gov-member-kick" data-kick-member="' + escapeHtml(acct) + '">移出空间</button>'
            : '') +
        '</div>' +

        '<div class="gm-gov-subblock">' +
          '<div class="gm-gov-perm-group-title">权限身份</div>' +
          (ownerTarget
            ? '<div class="gm-hint-inline">频道主拥有全部权限。</div>'
            : (permRoles.length
              ? '<div class="gm-member-role-list">' + permRoles.map(function (r) { return roleCheckRow(r, !editableRoles); }).join('') + '</div>'
              : '<div class="gm-hint-inline">暂无权限身份</div>')) +
        '</div>' +

        '<div class="gm-gov-subblock">' +
          '<div class="gm-gov-perm-group-title">展示标签</div>' +
          (displayRoles.length
            ? '<div class="gm-member-role-list">' + displayRoles.map(function (r) { return roleCheckRow(r, !editableRoles); }).join('') + '</div>'
            : '<div class="gm-hint-inline">暂无展示标签</div>') +
        '</div>' +

        '<div class="gm-gov-subblock">' +
          '<div class="gm-gov-perm-group-title">最终有效权限</div>' +
          (effective.length
            ? '<div class="gm-gov-perm-chips">' + effective.map(function (label) {
                return '<span class="gm-badge gm-badge-ok">' + escapeHtml(label) + '</span>';
              }).join('') + '</div>'
            : '<div class="gm-hint-inline">仅普通成员权限</div>') +
        '</div>' +

        '<div class="gm-gov-subblock">' +
          '<div class="gm-gov-perm-group-title">已登记设备 · ' + escapeHtml(String(devices.length)) + ' 台</div>' +
          devices.map(function (d) {
            var isSelfDev = d.device_key === myDev;
            return (
              '<div class="gm-gov-device-row">' +
                '<div>' +
                  '<strong>' + escapeHtml(d.device_name || '设备') + (isSelfDev ? ' · 本机' : '') + '</strong> ' +
                  (d.vip ? '<span class="gm-mono gm-hint-inline">' + escapeHtml(d.vip) + '</span>' : '') +
                '</div>' +
                (canRemoveDev && !isSelfDev
                  ? '<button type="button" class="btn btn-sm btn-danger" data-remove-device="' + escapeHtml(d.device_key) + '">移除</button>'
                  : '') +
              '</div>'
            );
          }).join('') +
        '</div>' +
      '</div>'
    );
  }

  function renderMembersSection() {
    var pane = el('gov-pane-members');
    if (!pane) { return; }
    var members = rosterMembers();
    var totalDevices = 0;
    members.forEach(function (m) {
      totalDevices += Array.isArray(m.devices) ? m.devices.length : 0;
    });
    if (state.govSelectedMember && !findRosterMember(state.govSelectedMember)) {
      state.govSelectedMember = '';
    }
    if (!state.govSelectedMember && members.length) {
      state.govSelectedMember = String(members[0].account_pub || '');
    }
    var filterOpts = [
      '<option value=""' + (!state.govMemberRoleFilter ? ' selected' : '') + '>全部身份</option>',
      '<option value="owner"' + (state.govMemberRoleFilter === 'owner' ? ' selected' : '') + '>频道主</option>',
      '<option value="member"' + (state.govMemberRoleFilter === 'member' ? ' selected' : '') + '>非频道主</option>'
    ];
    state.roles.forEach(function (r) {
      filterOpts.push(
        '<option value="' + escapeHtml(r.id) + '"' + (state.govMemberRoleFilter === r.id ? ' selected' : '') + '>' +
          escapeHtml(r.name) +
        '</option>'
      );
    });
    pane.innerHTML =
      '<div class="gm-gov-toolbar">' +
        '<input type="search" id="gov-member-search" class="gm-gov-search" placeholder="搜索昵称、ID 或设备名"' +
          ' value="' + escapeHtml(state.govMemberQuery || '') + '" autocomplete="off">' +
        '<select id="gov-member-role-filter" class="gm-gov-select" aria-label="按身份筛选">' + filterOpts.join('') + '</select>' +
        '<span class="gm-badge gm-badge-muted">' + escapeHtml(String(members.length)) + ' 人 · ' + escapeHtml(String(totalDevices)) + ' 台</span>' +
      '</div>' +
      '<div class="gm-gov-split">' +
        '<div class="gm-gov-master" id="gov-member-list">' + renderMemberListHtml() + '</div>' +
        '<div class="gm-gov-detail" id="gov-member-detail">' + renderMemberDetailHtml() + '</div>' +
      '</div>';
  }

  // ── 分区 3：入团审批 ────────────────────────────────────────────────────

  function renderApprovalsSection() {
    var pane = el('gov-pane-approvals');
    if (!pane) { return; }
    var st = state.status;
    var reqs = (st && Array.isArray(st.pending_requests)) ? st.pending_requests : [];
    var caps = (st && st.capabilities) || {};
    if (!reqs.length) {
      pane.innerHTML =
        '<div class="gm-gov-detail-card">' +
          '<div class="empty-state empty-state--inline">' +
            '<div class="empty-state-text">暂无待审批申请</div>' +
          '</div>' +
        '</div>';
      return;
    }
    pane.innerHTML =
      '<div class="gm-gov-detail-card">' +
        '<div class="gm-gov-section-head"><h3>待审批入团申请</h3><span class="gm-badge gm-badge-accent">' + escapeHtml(String(reqs.length)) + ' 条</span></div>' +
        '<div class="gm-row-list">' +
          reqs.map(function (item) {
            return (
              '<div class="gm-row-item">' +
                '<div class="gm-row-main">' +
                  '<div><strong>' + escapeHtml(item.name || item.device_name || '申请人') + '</strong> · ' +
                    '<span class="gm-hint-inline">设备：' + escapeHtml(item.device_name || '-') + '</span></div>' +
                  '<div class="gm-row-sub gm-mono">公钥指纹：' + escapeHtml(shortKey(item.device_key || item.account_pub || '')) + '</div>' +
                '</div>' +
                '<div class="gm-actions">' +
                  (caps.can_approve
                    ? '<button type="button" class="btn btn-sm btn-primary" data-approve-join="' + escapeHtml(item.device_key) + '">批准入团</button>'
                    : '') +
                  (caps.can_reject
                    ? '<button type="button" class="btn btn-sm btn-danger" data-reject-join="' + escapeHtml(item.device_key) + '">拒绝</button>'
                    : '') +
                '</div>' +
              '</div>'
            );
          }).join('') +
        '</div>' +
      '</div>';
  }

  // ── 分区 4：空间资料与策略 ──────────────────────────────────────────────

  function ensureSettingsDraft(sp) {
    if (!state.govSettingsDraft || state.govSettingsDraft.spaceId !== sp.id) {
      state.govSettingsDraft = {
        spaceId: sp.id,
        name: sp.name || '',
        announcement: sp.announcement || ''
      };
    }
    return state.govSettingsDraft;
  }

  function renderSettingsSection() {
    var pane = el('gov-pane-settings');
    if (!pane) { return; }
    var st = state.status;
    var sp = st && st.space;
    if (!sp) {
      pane.innerHTML = '<div class="empty-state empty-state--inline"><div class="empty-state-text">未选择空间</div></div>';
      return;
    }
    var caps = st.capabilities || {};
    var isOwner = sp.role === 'owner' && !sp.disbanded;
    var canEditAnn = Boolean(caps.can_edit_announcement && !sp.disbanded);
    var canManageNet = typeof caps.can_manage_network === 'boolean' ? caps.can_manage_network : isOwner;
    var draft = ensureSettingsDraft(sp);
    var policyLan = sp.lan_discovery_enabled === true || sp.lan_policy_enabled === true;

    var chatMod = window.GroupMeshChat;
    var channels = (chatMod && typeof chatMod.getChannels === 'function') ? chatMod.getChannels() : [];
    var canManageCh = Boolean(chatMod && typeof chatMod.canManageChannels === 'function' && chatMod.canManageChannels());
    var channelRows = channels.length
      ? channels.map(function (ch) {
          return (
            '<div class="gm-row-item">' +
              '<div class="gm-row-main">' +
                '<div><strong># ' + escapeHtml(App.formatChannelName(ch.channel_id, ch.name)) + '</strong>' +
                  (ch.archived ? ' <span class="gm-badge gm-badge-muted">已归档</span>' : '') +
                '</div>' +
                (ch.topic ? '<div class="gm-row-sub">' + escapeHtml(ch.topic) + '</div>' : '') +
              '</div>' +
              '<div class="gm-actions">' +
                '<button type="button" class="btn btn-sm" data-gov-open-channel="' + escapeHtml(ch.channel_id) + '">前往</button>' +
              '</div>' +
            '</div>'
          );
        }).join('')
      : '<div class="gm-hint-inline">暂无已加载频道</div>';

    pane.innerHTML =
      '<div class="gm-gov-stack">' +
        '<section class="gm-gov-detail-card">' +
          '<div class="gm-gov-section-head"><h3>空间资料</h3></div>' +
          '<label class="gm-field">' +
            '<span>空间名称' + (isOwner ? '' : '（仅频道主可修改）') + '</span>' +
            '<input type="text" id="gov-space-name-input" maxlength="60" value="' + escapeHtml(draft.name) + '"' +
              (isOwner ? '' : ' disabled') + '>' +
          '</label>' +
          '<label class="gm-field">' +
            '<span>空间公告</span>' +
            '<textarea id="gov-space-ann-input" rows="4" maxlength="2000" placeholder="填写空间置顶公告"' +
              (canEditAnn ? '' : ' disabled') + '>' + escapeHtml(draft.announcement) + '</textarea>' +
          '</label>' +
          (canEditAnn || isOwner
            ? '<div class="gm-actions gm-gov-detail-actions">' +
                '<button type="button" class="btn btn-sm" id="btn-gov-reset-meta">重置</button>' +
                '<button type="button" class="btn btn-sm btn-primary" id="btn-gov-save-meta">保存并发布</button>' +
              '</div>'
            : '<div class="gm-hint-inline">当前身份无修改公告权限。</div>') +
        '</section>' +

        '<section class="gm-gov-detail-card">' +
          '<div class="gm-gov-section-head">' +
            '<h3>文字频道</h3>' +
            (canManageCh
              ? '<button type="button" class="btn btn-sm btn-primary" id="btn-gov-new-channel">新建频道</button>'
              : '') +
          '</div>' +
          '<div class="gm-row-list">' + channelRows + '</div>' +
        '</section>' +

        '<section class="gm-gov-detail-card">' +
          '<div class="gm-gov-section-head"><h3>局域网发现策略</h3></div>' +
          '<label class="gm-gov-perm-row' + (canManageNet ? '' : ' is-disabled') + '">' +
            '<span>' +
              '<strong>允许局域网游戏发现</strong>' +
              '<small class="gm-hint-inline gm-block-hint">控制本空间是否允许成员开启局域网发现与房间发布。</small>' +
            '</span>' +
            '<input type="checkbox" class="gm-switch-input" data-lan-space-toggle="1"' +
              (policyLan ? ' checked' : '') + (canManageNet ? '' : ' disabled') +
              ' role="switch" aria-checked="' + (policyLan ? 'true' : 'false') + '">' +
          '</label>' +
        '</section>' +
      '</div>';
  }

  // ── 分区 5：高级与变更记录 ──────────────────────────────────────────────

  function renderAdvancedSection() {
    var pane = el('gov-pane-advanced');
    if (!pane) { return; }
    var st = state.status;
    var sp = st && st.space;
    if (!sp) {
      pane.innerHTML = '<div class="empty-state empty-state--inline"><div class="empty-state-text">未选择空间</div></div>';
      return;
    }
    var caps = st.capabilities || {};
    var conflict = st.conflicts;
    var hasConflict = Boolean(conflict && Array.isArray(conflict.heads) && conflict.heads.length >= 2);
    var blocks = [];

    if (hasConflict) {
      var canResolve = Boolean(caps.can_resolve_conflict);
      var headIdsJson = escapeHtml(JSON.stringify(conflict.heads.map(function (h) { return h.roster_id; })));
      blocks.push(
        '<section class="gm-gov-detail-card gm-gov-card-warn">' +
          '<div class="gm-gov-section-head"><h3>名单分叉冲突</h3><span class="gm-badge gm-badge-danger">' +
            escapeHtml(String(conflict.heads.length)) + ' 个分支</span></div>' +
          '<div class="gm-row-list">' +
            conflict.heads.map(function (h) {
              return (
                '<div class="gm-row-item">' +
                  '<div class="gm-row-main">' +
                    '<div><span class="gm-mono">v' + escapeHtml(String(h.version)) + ' (' + escapeHtml(String(h.roster_id).slice(0, 10)) + ')</span>' +
                      ' · ' + escapeHtml(h.writer_name || '') + '</div>' +
                  '</div>' +
                  (canResolve
                    ? '<button type="button" class="btn btn-sm btn-primary" data-resolve-head="' + escapeHtml(h.roster_id) + '"' +
                        ' data-expected-heads="' + headIdsJson + '">保留此分支</button>'
                    : '<span class="gm-badge gm-badge-warn">等待频道主合并</span>') +
                '</div>'
              );
            }).join('') +
          '</div>' +
        '</section>'
      );
    }

    if (caps.can_rotate_subnet) {
      blocks.push(
        '<section class="gm-gov-detail-card">' +
          '<div class="gm-gov-section-head"><h3>虚拟子网轮换</h3>' +
            '<span class="gm-subnet-pill gm-mono">' + escapeHtml(sp.subnet || '-') + ' · #' + escapeHtml(String(sp.subnet_epoch || 0)) + '</span></div>' +
          '<div class="gm-hint-inline">与本机物理网段冲突时可切换至空闲 /24 并重新分配虚拟 IP。</div>' +
          '<div class="gm-actions gm-gov-inline-form">' +
            '<input type="text" id="rotate-subnet-input" class="gm-gov-input-grow" placeholder="留空自动分配，或指定合法 /24">' +
            '<button type="button" class="btn btn-sm btn-primary" id="btn-rotate-subnet">轮换子网</button>' +
          '</div>' +
        '</section>'
      );
    }

    blocks.push(
      '<section class="gm-gov-detail-card">' +
        '<div class="gm-gov-section-head"><h3>变更记录</h3></div>' +
        '<div id="history-body" class="gm-history-list"></div>' +
      '</section>'
    );

    var isPrimaryOwner = Boolean(st.account && st.account.primary && sp.role === 'owner' && !sp.disbanded);
    blocks.push(
      '<section class="gm-gov-detail-card gm-gov-card-danger">' +
        '<div class="gm-gov-section-head"><h3>危险操作</h3></div>' +
        '<div class="gm-gov-danger-row">' +
          '<span class="gm-hint-inline">' +
            (isPrimaryOwner ? '解散后将签发不可逆终态策略并停止所有成员共享与虚拟网。' : '退出后将清除本机该空间缓存。') +
          '</span>' +
          (isPrimaryOwner
            ? '<button type="button" class="btn btn-sm btn-danger" id="btn-disband-space">解散空间</button>'
            : '<button type="button" class="btn btn-sm btn-danger" id="btn-leave-space">退出此空间</button>') +
        '</div>' +
      '</section>'
    );

    pane.innerHTML = '<div class="gm-gov-stack">' + blocks.join('') + '</div>';
    if (typeof App.renderHistoryList === 'function') { App.renderHistoryList(); }
  }

  function renderGovernancePanel(st) {
    if (!el('panel-governance')) { return; }
    syncGovNav();
    renderRolesSection();
    renderMembersSection();
    renderApprovalsSection();
    renderSettingsSection();
    renderAdvancedSection();
  }

  function openGovernanceSection(section, options) {
    var sec = GOV_SECTIONS.indexOf(section) >= 0 ? section : 'roles';
    state.govSection = sec;
    if (options && options.accountPub) {
      state.govSelectedMember = String(options.accountPub);
    }
    if (options && options.roleId) {
      state.govRoleId = String(options.roleId);
      state.govRoleDraft = null;
    }
    if (typeof App.setPanel === 'function') {
      App.setPanel('governance');
    }
    renderGovernancePanel(state.status);
    if (sec === 'advanced' && state.activeSpaceId && typeof App.loadSpaceHistory === 'function') {
      App.loadSpaceHistory(state.activeSpaceId);
    }
    if (options && options.focusAnnouncement) {
      window.setTimeout(function () {
        var box = el('gov-space-ann-input');
        if (box && !box.disabled && typeof box.focus === 'function') { box.focus(); }
      }, 0);
    }
  }

  function bindGovernanceEvents() {
    if (govEventsBound) { return; }
    var panel = el('panel-governance');
    if (!panel) { return; }
    govEventsBound = true;

    panel.addEventListener('click', function (ev) {
      var target = ev.target;
      if (!target || typeof target.closest !== 'function') { return; }

      var navBtn = target.closest('[data-gov-section]');
      if (navBtn) {
        state.govSection = navBtn.getAttribute('data-gov-section') || 'roles';
        syncGovNav();
        if (state.govSection === 'advanced' && state.activeSpaceId && typeof App.loadSpaceHistory === 'function') {
          App.loadSpaceHistory(state.activeSpaceId);
        }
        return;
      }

      if (target.closest('#btn-gov-new-role')) {
        state.govRoleId = '__new__';
        state.govRoleDraft = createDraftFromRole(null);
        renderRolesSection();
        return;
      }
      if (target.closest('#btn-gov-role-cancel-new')) {
        state.govRoleId = state.roles.length ? state.roles[0].id : 'owner';
        state.govRoleDraft = null;
        renderRolesSection();
        return;
      }
      if (target.closest('#btn-gov-role-reset')) {
        state.govRoleDraft = null;
        renderRolesSection();
        return;
      }
      if (target.closest('#btn-gov-role-save')) {
        saveGovRoleDraft();
        return;
      }

      var roleSelect = target.closest('[data-gov-role-select]');
      if (roleSelect) {
        state.govRoleId = roleSelect.getAttribute('data-gov-role-select') || '';
        state.govRoleDraft = null;
        renderRolesSection();
        return;
      }

      var roleMove = target.closest('[data-gov-role-move]');
      if (roleMove) {
        moveRoleOrder(
          roleMove.getAttribute('data-role-id') || '',
          roleMove.getAttribute('data-gov-role-move') || ''
        );
        return;
      }

      var tabBtn = target.closest('[data-gov-role-tab]');
      if (tabBtn) {
        state.govRoleTab = tabBtn.getAttribute('data-gov-role-tab') || 'display';
        renderRolesSection();
        return;
      }

      var iconBtn = target.closest('[data-gov-pick-icon]');
      if (iconBtn && state.govRoleDraft) {
        state.govRoleDraft.icon = iconBtn.getAttribute('data-gov-pick-icon') || '';
        var iconInput = el('gov-role-icon');
        if (iconInput) { iconInput.value = state.govRoleDraft.icon; }
        var preview = el('gov-role-live-preview');
        if (preview) { preview.innerHTML = pillHtml(state.govRoleDraft.name, state.govRoleDraft.icon, state.govRoleDraft.color); }
        return;
      }

      var colorBtn = target.closest('[data-gov-pick-color]');
      if (colorBtn && state.govRoleDraft) {
        state.govRoleDraft.color = colorBtn.getAttribute('data-gov-pick-color') || '#22d3ee';
        var colorInput = el('gov-role-color');
        if (colorInput) { colorInput.value = state.govRoleDraft.color; }
        var previewEl = el('gov-role-live-preview');
        if (previewEl) { previewEl.innerHTML = pillHtml(state.govRoleDraft.name, state.govRoleDraft.icon, state.govRoleDraft.color); }
        return;
      }

      var memberSelect = target.closest('[data-gov-member-select]');
      if (memberSelect) {
        state.govSelectedMember = memberSelect.getAttribute('data-gov-member-select') || '';
        var listBox = el('gov-member-list');
        var detailBox = el('gov-member-detail');
        if (listBox) { listBox.innerHTML = renderMemberListHtml(); }
        if (detailBox) { detailBox.innerHTML = renderMemberDetailHtml(); }
        return;
      }

      if (target.closest('#btn-gov-reset-meta')) {
        state.govSettingsDraft = null;
        renderSettingsSection();
        return;
      }

      if (target.closest('#btn-gov-save-meta') && state.status && state.status.space) {
        var sp = state.status.space;
        var nameInput = el('gov-space-name-input');
        var annInput = el('gov-space-ann-input');
        var patch = {
          space_id: sp.id,
          announcement: annInput ? annInput.value : ''
        };
        if (sp.role === 'owner' && nameInput) {
          var newName = nameInput.value.trim();
          if (newName && newName !== sp.name) { patch.name = newName; }
        }
        call('update_space_meta', patch).then(function (res) {
          if (!res || res.success === false) {
            showError((res && res.error) || '更新空间资料失败');
            return;
          }
          state.govSettingsDraft = null;
          toast('已保存空间资料');
          App.refresh();
        }).catch(function (err) { showError(String(err)); });
        return;
      }

      if (target.closest('#btn-gov-new-channel') && window.GroupMeshChat
          && typeof window.GroupMeshChat.openCreateChannelDialog === 'function') {
        window.GroupMeshChat.openCreateChannelDialog();
        return;
      }

      var openChBtn = target.closest('[data-gov-open-channel]');
      if (openChBtn && typeof App.setPanel === 'function') {
        App.setPanel('chat:' + (openChBtn.getAttribute('data-gov-open-channel') || 'general'));
      }
    });

    panel.addEventListener('input', function (ev) {
      var target = ev.target;
      if (!target) { return; }
      if (target.id === 'gov-role-member-search') {
        state.govRoleMemberQuery = target.value || '';
        var rows = el('gov-role-member-rows');
        if (rows && state.govRoleId) {
          rows.innerHTML = renderRoleMembersRows(state.govRoleId, state.govRoleMemberQuery);
        }
        return;
      }
      if (target.id === 'gov-member-search') {
        state.govMemberQuery = target.value || '';
        var list = el('gov-member-list');
        if (list) { list.innerHTML = renderMemberListHtml(); }
        return;
      }
      if (target.id === 'gov-space-name-input' && state.govSettingsDraft) {
        state.govSettingsDraft.name = target.value || '';
        return;
      }
      if (target.id === 'gov-space-ann-input' && state.govSettingsDraft) {
        state.govSettingsDraft.announcement = target.value || '';
        return;
      }
      var draftField = target.getAttribute('data-gov-draft-field');
      if (draftField && state.govRoleDraft && draftField !== 'kind') {
        state.govRoleDraft[draftField] = target.value || '';
        var preview = el('gov-role-live-preview');
        if (preview) {
          preview.innerHTML = pillHtml(state.govRoleDraft.name, state.govRoleDraft.icon, state.govRoleDraft.color);
        }
      }
    });

    panel.addEventListener('change', function (ev) {
      var target = ev.target;
      if (!target) { return; }
      if (target.id === 'gov-member-role-filter') {
        state.govMemberRoleFilter = target.value || '';
        var list = el('gov-member-list');
        if (list) { list.innerHTML = renderMemberListHtml(); }
        return;
      }
      if (target.getAttribute('data-gov-draft-field') === 'kind' && state.govRoleDraft) {
        state.govRoleDraft.kind = target.value === 'permission' ? 'permission' : 'display';
        renderRolesSection();
        return;
      }
      var permKey = target.getAttribute('data-gov-draft-perm');
      if (permKey && state.govRoleDraft) {
        var perms = state.govRoleDraft.permissions || [];
        var idx = perms.indexOf(permKey);
        if (target.checked && idx < 0) { perms.push(permKey); }
        if (!target.checked && idx >= 0) { perms.splice(idx, 1); }
        state.govRoleDraft.permissions = perms;
        target.setAttribute('aria-checked', target.checked ? 'true' : 'false');
      }
    });
  }

  App.renderGovernancePanel = renderGovernancePanel;
  App.openGovernanceSection = openGovernanceSection;
  App.bindGovernanceEvents = bindGovernanceEvents;
})();
