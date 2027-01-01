/** group-mesh 成员资料浮卡、资料编辑与头像压缩交互。 */

(function () {
  'use strict';

  var App = window.GroupMeshApp;
  var state = App.state;
  var el = App.el;
  var escapeHtml = App.escapeHtml;
  var iconHtml = App.iconHtml;
  var shortKey = App.shortKey;
  var sanitizeHexColor = App.sanitizeHexColor;
  var avatarHue = App.avatarHue;
  var avatarCircleHtml = App.avatarCircleHtml;
  var findRosterMember = App.findRosterMember;
  var getMemberProfileInfo = App.getMemberProfileInfo;
  var findRoleById = App.findRoleById;
  var memberCustomRoleIds = App.memberCustomRoleIds;
  var canManageRoles = App.canManageRoles;
  var showError = App.showError;
  var toast = App.toast;
  var openModal = App.openModal;
  var closeModal = App.closeModal;
  var call = App.call;

  // ── OOPZ 风格成员资料浮卡 ───────────────────────────────────────────────

  function hideProfilePopover() {
    state.activeProfilePub = '';
    state.profileTagPickerOpen = false;
    var pop = el('profile-popover');
    if (pop) { pop.hidden = true; }
  }

  function renderProfilePopover(accountPub) {
    var pop = el('profile-popover');
    if (!pop || !accountPub || !state.status) { return; }
    var st = state.status;
    var member = findRosterMember(accountPub);
    var prof = getMemberProfileInfo(accountPub);
    var myAcct = (st.account && st.account.account_pub) || '';
    var myDev = (st.account && st.account.device_key) || '';
    var isSelf = Boolean(myAcct && myAcct === accountPub);
    var hue = avatarHue(accountPub || prof.display_name);
    var bannerColor = prof.role_color || ('hsl(' + hue + ' 68% 54%)');
    var sysRoleObj = findRoleById(prof.system_role) || { id: prof.system_role, name: prof.system_role === 'owner' ? '群主' : (prof.system_role === 'admin' ? '管理员' : '成员'), color: '', icon: '' };
    var customIds = memberCustomRoleIds(accountPub);
    var customRoles = customIds.map(findRoleById).filter(Boolean);
    var allCustomRoles = state.roles.filter(function (r) { return !r.is_system; });
    var allowAssignRoles = canManageRoles();
    var canRemove = Boolean(st.capabilities && st.capabilities.can_remove_member);
    var allowRemovePerson = canRemove && st.space && (
      st.space.role === 'owner'
        ? (prof.system_role !== 'owner' || (member && (member.devices || []).length > 1))
        : (prof.system_role === 'member')
    );
    var devices = (member && Array.isArray(member.devices)) ? member.devices : [];

    var pills = [];
    pills.push(
      '<span class="gm-profile-pill"' +
        (sanitizeHexColor(sysRoleObj.color)
          ? (' style="--gm-pill-c:' + escapeHtml(sanitizeHexColor(sysRoleObj.color)) + '"')
          : '') + '>' +
        (sysRoleObj.icon ? ('<span>' + escapeHtml(sysRoleObj.icon) + '</span> ') : '') +
        escapeHtml(sysRoleObj.name) +
      '</span>'
    );
    customRoles.forEach(function (r) {
      pills.push(
        '<span class="gm-profile-pill"' +
          (sanitizeHexColor(r.color)
            ? (' style="--gm-pill-c:' + escapeHtml(sanitizeHexColor(r.color)) + '"')
            : '') + '>' +
          (r.icon ? ('<span>' + escapeHtml(r.icon) + '</span> ') : '') +
          escapeHtml(r.name) +
        '</span>'
      );
    });
    if (allowAssignRoles) {
      pills.push(
        '<button type="button" class="gm-profile-pill gm-profile-pill-add" id="btn-toggle-profile-tags"' +
          ' title="分配角色标签" aria-label="分配角色标签">+</button>'
      );
    }

    var tagPickerHtml = '';
    if (allowAssignRoles && state.profileTagPickerOpen) {
      if (allCustomRoles.length) {
        tagPickerHtml =
          '<div class="gm-profile-tag-picker">' +
            allCustomRoles.map(function (r) {
              var checked = customIds.indexOf(r.id) >= 0;
              return (
                '<button type="button" class="gm-profile-tag-opt' + (checked ? ' is-selected' : '') + '"' +
                  ' data-toggle-member-role="' + escapeHtml(r.id) + '"' +
                  ' data-member-acct="' + escapeHtml(accountPub) + '">' +
                  (r.icon ? ('<span>' + escapeHtml(r.icon) + '</span> ') : '') +
                  '<span>' + escapeHtml(r.name) + '</span>' +
                  '<span class="gm-profile-tag-check">' + (checked ? (iconHtml('check') || '已选') : '') + '</span>' +
                '</button>'
              );
            }).join('') +
            '<button type="button" class="gm-profile-tag-manage" id="btn-profile-manage-roles">管理角色与标签…</button>' +
          '</div>';
      } else {
        tagPickerHtml =
          '<div class="gm-profile-tag-picker">' +
            '<span class="gm-hint-inline">还没有自定义标签</span>' +
            '<button type="button" class="gm-profile-tag-manage" id="btn-profile-manage-roles">去创建标签…</button>' +
          '</div>';
      }
    }

    var devicesHtml = devices.map(function (d) {
      var isSelfDev = d.device_key === myDev;
      return (
        '<div class="gm-profile-dev-row">' +
          '<div class="gm-profile-dev-meta">' +
            '<span class="gm-profile-dev-name">' + escapeHtml(d.device_name || '设备') + (isSelfDev ? ' · 本机' : '') + '</span>' +
            (d.vip
              ? '<button type="button" class="gm-vip-pill gm-vip-pill--ghost" data-copy-text="' + escapeHtml(d.vip) + '" title="点击复制虚拟 IP">' + escapeHtml(d.vip) + '</button>'
              : '') +
          '</div>' +
          (allowRemovePerson && !isSelfDev
            ? '<button type="button" class="btn btn-sm btn-danger gm-device-remove" data-remove-device="' + escapeHtml(d.device_key) + '">移除</button>'
            : '') +
        '</div>'
      );
    }).join('');

    pop.innerHTML =
      '<div class="gm-profile-banner" style="--gm-banner-c:' + escapeHtml(bannerColor) + '">' +
        '<button type="button" class="gm-profile-close" id="btn-close-profile-popover" aria-label="关闭">×</button>' +
      '</div>' +
      '<div class="gm-profile-body">' +
        '<div class="gm-profile-top-row">' +
          avatarCircleHtml(prof.display_name, accountPub || prof.display_name, 'gm-avatar-lg', prof.avatar_url, prof.avatar_sha256) +
          (isSelf
            ? '<button type="button" class="btn btn-sm" id="btn-open-profile-edit">编辑资料</button>'
            : '') +
        '</div>' +
        '<div class="gm-profile-name-row">' +
          '<strong class="gm-profile-name"' + (prof.role_color ? (' style="color:' + escapeHtml(prof.role_color) + '"') : '') + '>' +
            escapeHtml(prof.display_name) +
          '</strong>' +
          (isSelf ? '<span class="gm-badge gm-badge-muted">我</span>' : '') +
        '</div>' +
        '<button type="button" class="gm-profile-id gm-mono" data-copy-text="' + escapeHtml(accountPub) + '" title="点击复制成员 ID">' +
          'ID: ' + escapeHtml(shortKey(accountPub)) +
        '</button>' +
        '<div class="gm-profile-bio' + (prof.bio ? '' : ' is-empty') + '">' +
          escapeHtml(prof.bio || (isSelf ? '点击「编辑资料」写一句个人简介吧' : '暂无个人简介')) +
        '</div>' +
        '<div class="gm-profile-pills">' + pills.join('') + '</div>' +
        tagPickerHtml +
        (devices.length
          ? '<div class="gm-profile-devices">' +
              '<div class="gm-profile-section-label">已登记设备 · ' + escapeHtml(String(devices.length)) + ' 台</div>' +
              devicesHtml +
            '</div>'
          : '') +
      '</div>';
  }

  function openProfilePopover(accountPub, anchorEl) {
    var acct = String(accountPub || '').trim();
    if (!acct) { return; }
    var pop = el('profile-popover');
    if (!pop) { return; }
    if (!pop.hidden && state.activeProfilePub === acct) {
      hideProfilePopover();
      return;
    }
    state.activeProfilePub = acct;
    state.profileTagPickerOpen = false;
    renderProfilePopover(acct);
    pop.hidden = false;
    if (anchorEl && typeof anchorEl.getBoundingClientRect === 'function') {
      var rect = anchorEl.getBoundingClientRect();
      var pw = pop.offsetWidth || 308;
      var ph = pop.offsetHeight || 320;
      var left = rect.left - pw - 10;
      if (left < 12) {
        left = Math.min(window.innerWidth - pw - 12, rect.right + 10);
      }
      if (left < 12) {
        left = Math.max(12, Math.round((window.innerWidth - pw) / 2));
      }
      var top = rect.top;
      if (top + ph > window.innerHeight - 12) {
        top = Math.max(12, window.innerHeight - ph - 12);
      }
      pop.style.left = Math.round(left) + 'px';
      pop.style.top = Math.round(top) + 'px';
    }
  }

  // ── 编辑个人资料弹窗 & 前端 128×128 居中裁切压缩 ────────────────────────

  function renderProfileEditPreview(name, seed, dataUrl, sha) {
    var box = el('profile-edit-avatar-preview');
    if (!box) { return; }
    box.innerHTML = avatarCircleHtml(name, seed, 'gm-avatar-xl', dataUrl, sha);
  }

  function openProfileEditModal() {
    var st = state.status;
    if (!st || !st.account) { return; }
    hideProfilePopover();
    var myAcct = st.account.account_pub || '';
    var prof = getMemberProfileInfo(myAcct);
    state.profileDraftAvatarB64 = null;
    state.profileDraftAvatarMime = null;
    state.profileDraftAvatarClear = false;
    if (el('profile-display-name')) { el('profile-display-name').value = prof.display_name || ''; }
    if (el('profile-bio-input')) { el('profile-bio-input').value = prof.bio || ''; }
    if (el('profile-bio-counter')) {
      el('profile-bio-counter').textContent = Array.from(prof.bio || '').length + ' / 200';
    }
    if (el('profile-avatar-hint')) {
      el('profile-avatar-hint').textContent = '自动居中裁切并压缩为 128×128 小图';
    }
    if (el('btn-clear-avatar')) {
      el('btn-clear-avatar').hidden = !prof.avatar_url;
    }
    if (el('profile-modal-note')) {
      el('profile-modal-note').hidden = true;
      el('profile-modal-note').textContent = '';
    }
    renderProfileEditPreview(prof.display_name, myAcct, prof.avatar_url, prof.avatar_sha256);
    openModal('profile-modal');
  }

  function compressAvatarFile(file) {
    return new Promise(function (resolve, reject) {
      if (!file || !file.type || !/^image\/(png|jpeg|webp|gif)$/i.test(file.type)) {
        reject(new Error('仅支持 PNG、JPEG、WebP 或 GIF 图片'));
        return;
      }
      var objUrl = URL.createObjectURL(file);
      var img = new Image();
      img.onload = function () {
        try {
          var size = 128;
          var canvas = document.createElement('canvas');
          canvas.width = size;
          canvas.height = size;
          var ctx = canvas.getContext('2d');
          var sw = img.naturalWidth || img.width;
          var sh = img.naturalHeight || img.height;
          var side = Math.min(sw, sh);
          var sx = Math.max(0, (sw - side) / 2);
          var sy = Math.max(0, (sh - side) / 2);
          ctx.drawImage(img, sx, sy, side, side, 0, 0, size, size);
          var dataUrl = canvas.toDataURL('image/webp', 0.84);
          var mime = 'image/webp';
          if (dataUrl.indexOf('data:image/webp;base64,') !== 0) {
            dataUrl = canvas.toDataURL('image/jpeg', 0.84);
            mime = 'image/jpeg';
          }
          var comma = dataUrl.indexOf(',');
          var b64 = comma >= 0 ? dataUrl.slice(comma + 1) : '';
          var approxBytes = Math.floor(b64.length * 0.75);
          URL.revokeObjectURL(objUrl);
          resolve({ dataUrl: dataUrl, b64: b64, mime: mime, bytes: approxBytes });
        } catch (err) {
          URL.revokeObjectURL(objUrl);
          reject(err);
        }
      };
      img.onerror = function () {
        URL.revokeObjectURL(objUrl);
        reject(new Error('无法读取该图片文件'));
      };
      img.src = objUrl;
    });
  }

  function saveProfileFromModal() {
    var displayName = (el('profile-display-name') && el('profile-display-name').value || '').trim();
    var bio = (el('profile-bio-input') && el('profile-bio-input').value || '').trim();
    if (!displayName) {
      showError('显示昵称不能为空');
      return;
    }
    if (Array.from(bio).length > 200) {
      showError('个人简介最多 200 字');
      return;
    }
    var payload = { display_name: displayName, bio: bio };
    if (state.profileDraftAvatarClear) {
      payload.avatar_b64 = '';
      payload.avatar_mime = '';
    } else if (state.profileDraftAvatarB64) {
      payload.avatar_b64 = state.profileDraftAvatarB64;
      payload.avatar_mime = state.profileDraftAvatarMime || 'image/webp';
    }
    call('update_profile', payload).then(function (res) {
      if (!res || res.success === false) {
        var note = el('profile-modal-note');
        if (res && res.code === 'unsupported' && note) {
          note.textContent = '当前版本后端尚未启用个人资料保存接口。';
          note.hidden = false;
          return;
        }
        showError((res && res.error) || '保存个人资料失败');
        return;
      }
      if (state.profileDraftAvatarB64 && res.avatar_sha256) {
        var url = 'data:' + (state.profileDraftAvatarMime || 'image/webp') + ';base64,' + state.profileDraftAvatarB64;
        App.avatarMemory[res.avatar_sha256] = url;
        App.writeAvatarToStorage(res.avatar_sha256, url);
      }
      closeModal('profile-modal');
      toast('已保存个人资料');
      App.refresh();
    }).catch(function (err) {
      showError(String(err && err.message ? err.message : err));
    });
  }

  App.hideProfilePopover = hideProfilePopover;
  App.renderProfilePopover = renderProfilePopover;
  App.openProfilePopover = openProfilePopover;
  App.renderProfileEditPreview = renderProfileEditPreview;
  App.openProfileEditModal = openProfileEditModal;
  App.compressAvatarFile = compressAvatarFile;
  App.saveProfileFromModal = saveProfileFromModal;
})();
