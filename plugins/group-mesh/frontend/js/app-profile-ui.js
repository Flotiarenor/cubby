/** group-mesh 成员资料浮卡、资料编辑与头像压缩交互。 */

(function () {
  'use strict';

  var App = window.GroupMeshApp;
  var state = App.state;
  var el = App.el;
  var escapeHtml = App.escapeHtml;
  var iconHtml = App.iconHtml;
  var shortKey = App.shortKey;
  var formatSize = App.formatSize;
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

  var IMAGE_CROP_MIN_ZOOM = 1;
  var IMAGE_CROP_MAX_ZOOM = 4;
  var MAX_IMAGE_SOURCE_BYTES = 32 * 1024 * 1024;
  var profileEditorControlsBound = false;

  function currentProfileAccount() {
    return String((state.status && state.status.account && state.status.account.account_pub) || '');
  }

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
    var safeBannerUrl = App.isSafeAvatarUrl(prof.banner_url) ? prof.banner_url : '';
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
    var selfActivity = (isSelf && state.activityEnabled !== false) ? state.selfActivity : null;
    var activityHtml = '';
    if (selfActivity) {
      var actIcon = App.activityIconUrl ? App.activityIconUrl(selfActivity.icon) : '';
      var actName = String(selfActivity.name || '应用');
      var actElapsed = selfActivity.kind !== 'music' && typeof App.formatActivityElapsed === 'function'
        ? App.formatActivityElapsed(selfActivity.elapsed_seconds)
        : '';
      var actPrefix = selfActivity.kind === 'game' ? '正在玩 ' : (selfActivity.kind === 'music' ? '正在听 ' : '正在用 ');
      if (selfActivity.kind === 'custom') { actPrefix = ''; }
      var actTitle = actPrefix + actName;
      var actDetail = '';
      if (selfActivity.kind === 'music') {
        if (selfActivity.title) {
          actDetail = String(selfActivity.title) + (selfActivity.artist ? ' - ' + String(selfActivity.artist) : '');
        }
      } else if (selfActivity.kind !== 'custom' && actElapsed) {
        actDetail = '已持续 ' + actElapsed;
      }
      activityHtml =
        '<div class="gm-profile-activity">' +
          (actIcon
            ? '<img class="gm-profile-activity-icon" src="' + escapeHtml(actIcon) + '" alt="">'
            : '<span class="gm-profile-activity-icon gm-profile-activity-icon--fallback" aria-hidden="true">' +
                escapeHtml(actName.slice(0, 1)) + '</span>') +
          '<div class="gm-profile-activity-body">' +
            '<div class="gm-profile-activity-name" title="' + escapeHtml(actTitle) + '">' +
              escapeHtml(actTitle) +
            '</div>' +
            (actDetail
              ? '<div class="gm-profile-activity-time">' + escapeHtml(actDetail) + '</div>'
              : '') +
          '</div>' +
        '</div>';
    }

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
      '<div class="gm-profile-banner' + (safeBannerUrl ? ' has-image' : '') +
        '" style="--gm-banner-c:' + escapeHtml(bannerColor) + '">' +
        (safeBannerUrl
          ? '<img class="gm-profile-banner-img" src="' + escapeHtml(safeBannerUrl) + '" alt="">'
          : '') +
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
        activityHtml +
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
    releaseProfileCrop();
    setProfileEditorMode('form');
    state.profileDraftAvatarB64 = null;
    state.profileDraftAvatarMime = null;
    state.profileDraftAvatarClear = false;
    state.profileDraftBannerB64 = null;
    state.profileDraftBannerMime = null;
    state.profileDraftBannerClear = false;
    state.profileDraftBannerUrl = '';
    if (el('profile-display-name')) { el('profile-display-name').value = prof.display_name || ''; }
    if (el('profile-bio-input')) { el('profile-bio-input').value = prof.bio || ''; }
    if (el('profile-bio-counter')) {
      el('profile-bio-counter').textContent = Array.from(prof.bio || '').length + ' / 200';
    }
    if (el('profile-avatar-hint')) {
      el('profile-avatar-hint').textContent = '选择图片后可拖动、缩放并调整圆形取景';
    }
    if (el('btn-clear-avatar')) {
      el('btn-clear-avatar').hidden = !prof.avatar_url;
    }
    if (el('profile-banner-hint')) {
      el('profile-banner-hint').textContent = '选择图片后可调整 16:5 横幅取景，保存为 960×300';
    }
    if (el('btn-clear-banner')) {
      el('btn-clear-banner').hidden = !prof.banner_sha256;
    }
    if (el('profile-modal-note')) {
      el('profile-modal-note').hidden = true;
      el('profile-modal-note').textContent = '';
    }
    renderProfileEditPreview(prof.display_name, myAcct, prof.avatar_url, prof.avatar_sha256);
    renderProfileEditBannerPreview();
    openModal('profile-modal');
  }

  function saveProfileFromModal() {
    if (state.profileCrop && !applyProfileCrop()) { return; }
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
    if (state.profileDraftBannerClear) {
      payload.banner_b64 = '';
      payload.banner_mime = '';
    } else if (state.profileDraftBannerB64) {
      payload.banner_b64 = state.profileDraftBannerB64;
      payload.banner_mime = state.profileDraftBannerMime || 'image/webp';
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
      if (state.profileDraftBannerB64 && res.banner_sha256) {
        var bannerUrl = 'data:' + (state.profileDraftBannerMime || 'image/webp') + ';base64,' + state.profileDraftBannerB64;
        App.bannerMemory[res.banner_sha256] = bannerUrl;
        App.writeBannerToStorage(res.banner_sha256, bannerUrl);
      }
      closeModal('profile-modal');
      toast('已保存个人资料');
      App.refresh();
    }).catch(function (err) {
      showError(String(err && err.message ? err.message : err));
    });
  }

  function releaseProfileCrop() {
    var crop = state.profileCrop;
    if (crop && crop.objectUrl) {
      try { URL.revokeObjectURL(crop.objectUrl); } catch (_e) { /* 忽略失效的 object URL */ }
    }
    state.profileCrop = null;
  }

  function setProfileEditorMode(mode) {
    var avatarRow = el('profile-edit-avatar-row');
    var bannerRow = el('profile-edit-banner-row');
    var fields = el('profile-edit-fields');
    var cropper = el('profile-image-cropper');
    var footer = el('profile-modal-footer');
    var cropping = mode === 'avatar' || mode === 'banner';
    if (avatarRow) { avatarRow.hidden = cropping; }
    if (bannerRow) { bannerRow.hidden = cropping; }
    if (fields) { fields.hidden = cropping; }
    if (cropper) { cropper.hidden = !cropping; }
    if (footer) { footer.hidden = cropping; }
    if (!cropping) { return; }
    var stage = el('profile-image-crop-stage');
    var mask = el('profile-image-crop-mask');
    var title = el('profile-image-crop-title');
    var hint = el('profile-image-crop-hint');
    var applyBtn = el('btn-profile-crop-apply');
    if (stage) {
      stage.classList.toggle('is-avatar', mode === 'avatar');
      stage.classList.toggle('is-banner', mode === 'banner');
      stage.classList.remove('is-dragging');
      stage.setAttribute(
        'aria-label',
        mode === 'avatar'
          ? '头像裁剪区域，拖动图片移动，方向键微调，加减键缩放'
          : '横幅裁剪区域，拖动图片移动，方向键微调，加减键缩放'
      );
    }
    if (mask) { mask.hidden = mode !== 'avatar'; }
    if (title) { title.textContent = mode === 'avatar' ? '调整头像' : '调整身份卡横幅'; }
    if (hint) {
      hint.textContent = mode === 'avatar'
        ? '拖动图片调整圆形取景，滚轮或滑杆缩放'
        : '拖动图片调整 16:5 横幅取景，滚轮或滑杆缩放';
    }
    if (applyBtn) { applyBtn.textContent = mode === 'avatar' ? '使用此头像' : '使用此横幅'; }
  }

  function updateProfileCropView() {
    var crop = state.profileCrop;
    if (!crop) { return; }
    var scale = crop.baseScale * crop.zoom;
    var displayW = crop.naturalWidth * scale;
    var displayH = crop.naturalHeight * scale;
    var maxX = Math.max(0, (displayW - crop.stageW) / 2);
    var maxY = Math.max(0, (displayH - crop.stageH) / 2);
    crop.offsetX = Math.max(-maxX, Math.min(maxX, crop.offsetX));
    crop.offsetY = Math.max(-maxY, Math.min(maxY, crop.offsetY));
    var display = el('profile-image-crop-image');
    if (display) {
      display.style.width = displayW + 'px';
      display.style.height = displayH + 'px';
      display.style.left = (crop.stageW / 2 + crop.offsetX - displayW / 2) + 'px';
      display.style.top = (crop.stageH / 2 + crop.offsetY - displayH / 2) + 'px';
    }
    var zoomInput = el('profile-image-crop-zoom');
    if (zoomInput) { zoomInput.value = crop.zoom.toFixed(2); }
    var zoomValue = el('profile-image-crop-zoom-value');
    if (zoomValue) { zoomValue.textContent = Math.round(crop.zoom * 100) + '%'; }
    var zoomOut = el('btn-profile-crop-zoom-out');
    if (zoomOut) { zoomOut.disabled = crop.zoom <= IMAGE_CROP_MIN_ZOOM + 0.001; }
    var zoomIn = el('btn-profile-crop-zoom-in');
    if (zoomIn) { zoomIn.disabled = crop.zoom >= IMAGE_CROP_MAX_ZOOM - 0.001; }
  }

  function setProfileCropZoom(nextZoom, anchorX, anchorY) {
    var crop = state.profileCrop;
    if (!crop) { return; }
    var clamped = Math.max(
      IMAGE_CROP_MIN_ZOOM,
      Math.min(IMAGE_CROP_MAX_ZOOM, Number(nextZoom) || IMAGE_CROP_MIN_ZOOM)
    );
    if (Math.abs(clamped - crop.zoom) < 0.0001) { return; }
    var pointerX = Number(anchorX) || 0;
    var pointerY = Number(anchorY) || 0;
    var ratio = clamped / crop.zoom;
    crop.offsetX = pointerX - (pointerX - crop.offsetX) * ratio;
    crop.offsetY = pointerY - (pointerY - crop.offsetY) * ratio;
    crop.zoom = clamped;
    updateProfileCropView();
  }

  function resetProfileCrop() {
    var crop = state.profileCrop;
    if (!crop) { return; }
    crop.zoom = IMAGE_CROP_MIN_ZOOM;
    crop.offsetX = 0;
    crop.offsetY = 0;
    updateProfileCropView();
  }

  function cancelProfileCrop() {
    releaseProfileCrop();
    setProfileEditorMode('form');
    renderProfileEditBannerPreview();
  }

  function openProfileCrop(file, kind) {
    if (!file) { return; }
    var allowedMime = /^image\/(png|jpeg|webp|gif)$/i.test(String(file.type || ''));
    if (!allowedMime) {
      showError('仅支持 PNG、JPEG、WebP 或 GIF 图片');
      return;
    }
    if (Number(file.size || 0) > MAX_IMAGE_SOURCE_BYTES) {
      showError('图片文件不能超过 32 MiB');
      return;
    }
    releaseProfileCrop();
    var objectUrl = URL.createObjectURL(file);
    var image = new Image();
    image.onload = function () {
      var naturalW = Number(image.naturalWidth || image.width || 0);
      var naturalH = Number(image.naturalHeight || image.height || 0);
      if (!naturalW || !naturalH) {
        URL.revokeObjectURL(objectUrl);
        showError('无法读取该图片尺寸');
        return;
      }
      setProfileEditorMode(kind || 'avatar');
      var stage = el('profile-image-crop-stage');
      var rect = stage && stage.getBoundingClientRect
        ? stage.getBoundingClientRect()
        : { width: 240, height: kind === 'banner' ? 110 : 240 };
      var stageW = Math.max(1, Math.round(rect.width || (kind === 'banner' ? 352 : 240)));
      var stageH = Math.max(1, Math.round(
        rect.height || (kind === 'banner' ? stageW * 5 / 16 : stageW)
      ));
      state.profileCrop = {
        kind: kind || 'avatar',
        image: image,
        objectUrl: objectUrl,
        naturalWidth: naturalW,
        naturalHeight: naturalH,
        stageW: stageW,
        stageH: stageH,
        baseScale: Math.max(stageW / naturalW, stageH / naturalH),
        zoom: IMAGE_CROP_MIN_ZOOM,
        offsetX: 0,
        offsetY: 0,
        drag: null
      };
      var display = el('profile-image-crop-image');
      if (display) {
        display.src = objectUrl;
        display.alt = kind === 'banner' ? '待裁剪的身份卡横幅' : '待裁剪的头像';
      }
      updateProfileCropView();
      if (stage && typeof stage.focus === 'function') { stage.focus(); }
    };
    image.onerror = function () {
      URL.revokeObjectURL(objectUrl);
      showError('无法读取该图片文件');
    };
    image.src = objectUrl;
  }

  function encodeCanvasWithinBudget(canvas, maxBytes) {
    var trials = [
      ['image/webp', 0.88], ['image/webp', 0.74], ['image/webp', 0.6],
      ['image/jpeg', 0.84], ['image/jpeg', 0.68], ['image/jpeg', 0.52]
    ];
    var best = null;
    for (var i = 0; i < trials.length; i += 1) {
      var mime = trials[i][0];
      var dataUrl = canvas.toDataURL(mime, trials[i][1]);
      if (dataUrl.indexOf('data:' + mime + ';base64,') !== 0) { continue; }
      var comma = dataUrl.indexOf(',');
      var b64 = comma >= 0 ? dataUrl.slice(comma + 1) : '';
      var pad = b64.endsWith('==') ? 2 : (b64.endsWith('=') ? 1 : 0);
      var bytes = Math.floor(b64.length * 3 / 4) - pad;
      var candidate = { dataUrl: dataUrl, b64: b64, mime: mime, bytes: bytes };
      if (bytes <= maxBytes) { return candidate; }
      if (!best || bytes < best.bytes) { best = candidate; }
    }
    return best;
  }

  function applyProfileCrop() {
    var crop = state.profileCrop;
    if (!crop) { return false; }
    try {
      var isBanner = crop.kind === 'banner';
      var outW = isBanner ? 960 : 128;
      var outH = isBanner ? 300 : 128;
      var maxBytes = isBanner ? 512 * 1024 : 64 * 1024;
      var canvas = document.createElement('canvas');
      canvas.width = outW;
      canvas.height = outH;
      var ctx = canvas.getContext('2d');
      if (!ctx) { throw new Error('当前环境不支持图片裁剪'); }
      ctx.imageSmoothingEnabled = true;
      if ('imageSmoothingQuality' in ctx) { ctx.imageSmoothingQuality = 'high'; }
      var scaleX = outW / crop.stageW;
      var scaleY = outH / crop.stageH;
      var scale = crop.baseScale * crop.zoom;
      var drawW = crop.naturalWidth * scale * scaleX;
      var drawH = crop.naturalHeight * scale * scaleY;
      var centerX = outW / 2 + crop.offsetX * scaleX;
      var centerY = outH / 2 + crop.offsetY * scaleY;
      ctx.drawImage(crop.image, centerX - drawW / 2, centerY - drawH / 2, drawW, drawH);
      var encoded = encodeCanvasWithinBudget(canvas, maxBytes);
      if (!encoded) { throw new Error('当前环境无法编码裁剪后的图片'); }
      if (encoded.bytes > maxBytes) {
        throw new Error(isBanner ? '横幅压缩后仍超过 512 KiB，请换一张图片' : '头像压缩后仍超过 64 KiB');
      }
      if (isBanner) {
        state.profileDraftBannerB64 = encoded.b64;
        state.profileDraftBannerMime = encoded.mime;
        state.profileDraftBannerClear = false;
        state.profileDraftBannerUrl = encoded.dataUrl;
        if (el('btn-clear-banner')) { el('btn-clear-banner').hidden = false; }
        if (el('profile-banner-hint')) {
          el('profile-banner-hint').textContent =
            '已按横幅取景保存为 960×300（' + formatSize(encoded.bytes) + '）';
        }
        renderProfileEditBannerPreview();
      } else {
        state.profileDraftAvatarB64 = encoded.b64;
        state.profileDraftAvatarMime = encoded.mime;
        state.profileDraftAvatarClear = false;
        var nameVal = (el('profile-display-name') && el('profile-display-name').value) || '我';
        var myAcct = currentProfileAccount() || 'me';
        renderProfileEditPreview(nameVal, myAcct, encoded.dataUrl, '');
        if (el('profile-avatar-hint')) {
          el('profile-avatar-hint').textContent =
            '已按圆形取景保存为 128×128（' + formatSize(encoded.bytes) + '）';
        }
        if (el('btn-clear-avatar')) { el('btn-clear-avatar').hidden = false; }
      }
      releaseProfileCrop();
      setProfileEditorMode('form');
      return true;
    } catch (err) {
      showError(String(err && err.message ? err.message : err));
      return false;
    }
  }

  function renderProfileEditBannerPreview() {
    var preview = el('profile-banner-preview');
    if (!preview) { return; }
    var prof = getMemberProfileInfo(currentProfileAccount());
    var imageEl = el('profile-banner-preview-img');
    var emptyEl = el('profile-banner-empty');
    var url = '';
    if (!state.profileDraftBannerClear) {
      url = state.profileDraftBannerUrl || prof.banner_url || '';
    }
    if (!App.isSafeAvatarUrl(url)) { url = ''; }
    preview.style.setProperty('--gm-banner-c', prof.role_color || '#22d3ee');
    if (imageEl) {
      if (url) {
        imageEl.src = url;
        imageEl.hidden = false;
      } else {
        imageEl.removeAttribute('src');
        imageEl.hidden = true;
      }
    }
    if (emptyEl) { emptyEl.hidden = Boolean(url); }
    preview.classList.toggle('has-image', Boolean(url));
    var clearBtn = el('btn-clear-banner');
    if (clearBtn) {
      clearBtn.hidden = !(state.profileDraftBannerUrl ||
        (!state.profileDraftBannerClear && (prof.banner_url || prof.banner_sha256)));
    }
  }

  function bindProfileEditorControls() {
    if (profileEditorControlsBound) { return; }
    profileEditorControlsBound = true;

    var pickAvatarBtn = el('btn-pick-avatar');
    var avatarFileInput = el('profile-avatar-file');
    if (pickAvatarBtn && avatarFileInput) {
      pickAvatarBtn.addEventListener('click', function () { avatarFileInput.click(); });
      avatarFileInput.addEventListener('change', function () {
        var file = avatarFileInput.files && avatarFileInput.files[0];
        avatarFileInput.value = '';
        openProfileCrop(file, 'avatar');
      });
    }
    var clearAvatarBtn = el('btn-clear-avatar');
    if (clearAvatarBtn) {
      clearAvatarBtn.addEventListener('click', function () {
        state.profileDraftAvatarB64 = null;
        state.profileDraftAvatarMime = null;
        state.profileDraftAvatarClear = true;
        var nameVal = (el('profile-display-name') && el('profile-display-name').value) || '我';
        var myAcct = currentProfileAccount() || 'me';
        renderProfileEditPreview(nameVal, myAcct, '', '');
        clearAvatarBtn.hidden = true;
        if (el('profile-avatar-hint')) {
          el('profile-avatar-hint').textContent = '将还原为默认首字母头像';
        }
      });
    }

    var pickBannerBtn = el('btn-pick-banner');
    var bannerFileInput = el('profile-banner-file');
    if (pickBannerBtn && bannerFileInput) {
      pickBannerBtn.addEventListener('click', function () { bannerFileInput.click(); });
      bannerFileInput.addEventListener('change', function () {
        var file = bannerFileInput.files && bannerFileInput.files[0];
        bannerFileInput.value = '';
        openProfileCrop(file, 'banner');
      });
    }
    var clearBannerBtn = el('btn-clear-banner');
    if (clearBannerBtn) {
      clearBannerBtn.addEventListener('click', function () {
        state.profileDraftBannerB64 = null;
        state.profileDraftBannerMime = null;
        state.profileDraftBannerClear = true;
        state.profileDraftBannerUrl = '';
        renderProfileEditBannerPreview();
        clearBannerBtn.hidden = true;
        if (el('profile-banner-hint')) {
          el('profile-banner-hint').textContent = '将还原为角色底色渐变';
        }
      });
    }

    var stage = el('profile-image-crop-stage');
    if (stage) {
      stage.addEventListener('pointerdown', function (ev) {
        var crop = state.profileCrop;
        if (!crop || (typeof ev.button === 'number' && ev.button !== 0)) { return; }
        ev.preventDefault();
        try { stage.setPointerCapture(ev.pointerId); } catch (_e) { /* 忽略不支持 pointer capture */ }
        crop.drag = {
          pointerId: ev.pointerId,
          startX: ev.clientX,
          startY: ev.clientY,
          offsetX: crop.offsetX,
          offsetY: crop.offsetY
        };
        stage.classList.add('is-dragging');
      });
      stage.addEventListener('pointermove', function (ev) {
        var crop = state.profileCrop;
        if (!crop || !crop.drag || crop.drag.pointerId !== ev.pointerId) { return; }
        ev.preventDefault();
        crop.offsetX = crop.drag.offsetX + (ev.clientX - crop.drag.startX);
        crop.offsetY = crop.drag.offsetY + (ev.clientY - crop.drag.startY);
        updateProfileCropView();
      });
      function endCropDrag(ev) {
        var crop = state.profileCrop;
        if (!crop || !crop.drag) { return; }
        if (ev && ev.pointerId !== undefined && crop.drag.pointerId !== ev.pointerId) { return; }
        crop.drag = null;
        stage.classList.remove('is-dragging');
      }
      stage.addEventListener('pointerup', endCropDrag);
      stage.addEventListener('pointercancel', endCropDrag);
      stage.addEventListener('lostpointercapture', endCropDrag);
      stage.addEventListener('wheel', function (ev) {
        var crop = state.profileCrop;
        if (!crop) { return; }
        ev.preventDefault();
        var rect = stage.getBoundingClientRect();
        var anchorX = ev.clientX - (rect.left + rect.width / 2);
        var anchorY = ev.clientY - (rect.top + rect.height / 2);
        setProfileCropZoom(crop.zoom + (ev.deltaY < 0 ? 0.12 : -0.12), anchorX, anchorY);
      }, { passive: false });
      stage.addEventListener('keydown', function (ev) {
        var crop = state.profileCrop;
        if (!crop) { return; }
        var handled = true;
        if (ev.key === 'ArrowLeft') { crop.offsetX -= 8; }
        else if (ev.key === 'ArrowRight') { crop.offsetX += 8; }
        else if (ev.key === 'ArrowUp') { crop.offsetY -= 8; }
        else if (ev.key === 'ArrowDown') { crop.offsetY += 8; }
        else if (ev.key === '+' || ev.key === '=') { setProfileCropZoom(crop.zoom + 0.12); return; }
        else if (ev.key === '-' || ev.key === '_') { setProfileCropZoom(crop.zoom - 0.12); return; }
        else if (ev.key === 'Home' || ev.key === '0') { resetProfileCrop(); ev.preventDefault(); return; }
        else { handled = false; }
        if (!handled) { return; }
        ev.preventDefault();
        updateProfileCropView();
      });
    }
    var zoomInput = el('profile-image-crop-zoom');
    if (zoomInput) {
      zoomInput.addEventListener('input', function () {
        setProfileCropZoom(Number(zoomInput.value));
      });
    }
    var zoomOut = el('btn-profile-crop-zoom-out');
    if (zoomOut) {
      zoomOut.addEventListener('click', function () {
        var crop = state.profileCrop;
        if (crop) { setProfileCropZoom(crop.zoom - 0.12); }
      });
    }
    var zoomIn = el('btn-profile-crop-zoom-in');
    if (zoomIn) {
      zoomIn.addEventListener('click', function () {
        var crop = state.profileCrop;
        if (crop) { setProfileCropZoom(crop.zoom + 0.12); }
      });
    }
    var resetBtn = el('btn-profile-crop-reset');
    if (resetBtn) { resetBtn.addEventListener('click', resetProfileCrop); }
    var cancelBtn = el('btn-profile-crop-cancel');
    if (cancelBtn) { cancelBtn.addEventListener('click', cancelProfileCrop); }
    var applyBtn = el('btn-profile-crop-apply');
    if (applyBtn) { applyBtn.addEventListener('click', applyProfileCrop); }

    App.onBeforeModalClose = function (id) {
      if (id !== 'profile-modal') { return; }
      releaseProfileCrop();
      setProfileEditorMode('form');
    };
    var profileModal = el('profile-modal');
    if (profileModal) {
      profileModal.addEventListener('modal:close', function () {
        releaseProfileCrop();
        setProfileEditorMode('form');
      });
    }
  }

  App.hideProfilePopover = hideProfilePopover;
  App.renderProfilePopover = renderProfilePopover;
  App.openProfilePopover = openProfilePopover;
  App.renderProfileEditPreview = renderProfileEditPreview;
  App.openProfileEditModal = openProfileEditModal;
  App.saveProfileFromModal = saveProfileFromModal;
  App.renderProfileEditBannerPreview = renderProfileEditBannerPreview;
  App.bindProfileEditorControls = bindProfileEditorControls;
  App.openProfileCrop = openProfileCrop;
  App.cancelProfileCrop = cancelProfileCrop;
  App.applyProfileCrop = applyProfileCrop;
  App.resetProfileCrop = resetProfileCrop;
  App.setProfileCropZoom = setProfileCropZoom;
})();
