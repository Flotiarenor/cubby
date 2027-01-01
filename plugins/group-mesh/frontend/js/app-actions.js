/** group-mesh 弹窗动作、宿主动作分发、DOM 事件绑定与点击委托。 */

(function () {
  'use strict';

  var App = window.GroupMeshApp;
  var state = App.state;
  var el = App.el;
  var call = App.call;
  var toast = App.toast;
  var showError = App.showError;
  var copyText = App.copyText;
  var confirmAction = App.confirmAction;
  var openModal = App.openModal;
  var closeModal = App.closeModal;
  var syncModalOpen = App.syncModalOpen;
  var localVirtualIp = App.localVirtualIp;
  var formatSize = App.formatSize;
  var refresh = App.refresh;
  var freshnessChanged = App.freshnessChanged;
  var openRolesModal = App.openRolesModal;
  var resetRoleEditor = App.resetRoleEditor;
  var saveRoleFromEditor = App.saveRoleFromEditor;
  var findRoleById = App.findRoleById;
  var hideProfilePopover = App.hideProfilePopover;
  var openProfileEditModal = App.openProfileEditModal;
  var openProfilePopover = App.openProfilePopover;
  var renderProfilePopover = App.renderProfilePopover;
  var renderProfileEditPreview = App.renderProfileEditPreview;
  var toggleMemberRole = App.toggleMemberRole;
  var startEditRole = App.startEditRole;
  var loadSpaceRoles = App.loadSpaceRoles;
  var pushChrome = App.pushChrome;
  var renderMemberDrawer = App.renderMemberDrawer;
  var compressAvatarFile = App.compressAvatarFile;
  var saveProfileFromModal = App.saveProfileFromModal;
  var closeAllModals = App.closeAllModals;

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
        hideProfilePopover();
        renderMemberDrawer(state.status);
        pushChrome();
      });
    }
    var openRolesBtn = el('btn-open-roles-modal');
    if (openRolesBtn) {
      openRolesBtn.addEventListener('click', openRolesModal);
    }

    // 个人资料编辑表单
    var pickAvatarBtn = el('btn-pick-avatar');
    var avatarFileInput = el('profile-avatar-file');
    if (pickAvatarBtn && avatarFileInput) {
      pickAvatarBtn.addEventListener('click', function () { avatarFileInput.click(); });
      avatarFileInput.addEventListener('change', function () {
        var file = avatarFileInput.files && avatarFileInput.files[0];
        avatarFileInput.value = '';
        if (!file) { return; }
        compressAvatarFile(file).then(function (result) {
          state.profileDraftAvatarB64 = result.b64;
          state.profileDraftAvatarMime = result.mime;
          state.profileDraftAvatarClear = false;
          var nameVal = (el('profile-display-name') && el('profile-display-name').value) || '我';
          renderProfileEditPreview(nameVal, 'draft', result.dataUrl, '');
          if (el('profile-avatar-hint')) {
            el('profile-avatar-hint').textContent = '已裁切压缩为 128×128（' + formatSize(result.bytes) + '）';
          }
          if (el('btn-clear-avatar')) { el('btn-clear-avatar').hidden = false; }
        }).catch(function (err) {
          showError(String(err && err.message ? err.message : err));
        });
      });
    }
    var clearAvatarBtn = el('btn-clear-avatar');
    if (clearAvatarBtn) {
      clearAvatarBtn.addEventListener('click', function () {
        state.profileDraftAvatarB64 = null;
        state.profileDraftAvatarMime = null;
        state.profileDraftAvatarClear = true;
        var nameVal = (el('profile-display-name') && el('profile-display-name').value) || '我';
        var myAcct = (state.status && state.status.account && state.status.account.account_pub) || 'me';
        renderProfileEditPreview(nameVal, myAcct, '', '');
        clearAvatarBtn.hidden = true;
        if (el('profile-avatar-hint')) {
          el('profile-avatar-hint').textContent = '将还原为默认首字母头像';
        }
      });
    }
    var bioInput = el('profile-bio-input');
    if (bioInput) {
      bioInput.addEventListener('input', function () {
        if (el('profile-bio-counter')) {
          el('profile-bio-counter').textContent = Array.from(bioInput.value || '').length + ' / 200';
        }
      });
    }
    var saveProfileBtn = el('btn-save-profile');
    if (saveProfileBtn) {
      saveProfileBtn.addEventListener('click', saveProfileFromModal);
    }

    // 角色与标签编辑器事件
    var saveRoleBtn = el('btn-role-save');
    if (saveRoleBtn) {
      saveRoleBtn.addEventListener('click', saveRoleFromEditor);
    }
    var resetRoleBtn = el('btn-role-reset');
    if (resetRoleBtn) {
      resetRoleBtn.addEventListener('click', resetRoleEditor);
    }

    document.addEventListener('click', function (ev) {
      var pop = el('profile-popover');
      if (!pop || pop.hidden) { return; }
      if (ev.target && typeof ev.target.closest === 'function') {
        if (ev.target.closest('#profile-popover') || ev.target.closest('[data-open-profile]')) {
          return;
        }
      }
      hideProfilePopover();
    });
    document.addEventListener('keydown', function (ev) {
      if (ev.key === 'Escape') { hideProfilePopover(); }
    });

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
      copyText(copyBtn.getAttribute('data-copy-text'), '已复制');
      return;
    }

    var profileTrigger = target.closest('[data-open-profile]');
    if (profileTrigger) {
      ev.stopPropagation();
      openProfilePopover(profileTrigger.getAttribute('data-open-profile') || '', profileTrigger);
      return;
    }

    if (target.closest('#btn-close-profile-popover')) {
      hideProfilePopover();
      return;
    }

    if (target.closest('#btn-open-profile-edit')) {
      openProfileEditModal();
      return;
    }

    if (target.closest('#btn-toggle-profile-tags')) {
      state.profileTagPickerOpen = !state.profileTagPickerOpen;
      if (state.activeProfilePub) { renderProfilePopover(state.activeProfilePub); }
      return;
    }

    if (target.closest('#btn-profile-manage-roles')) {
      openRolesModal();
      return;
    }

    var toggleRoleBtn = target.closest('[data-toggle-member-role]');
    if (toggleRoleBtn) {
      toggleMemberRole(
        toggleRoleBtn.getAttribute('data-member-acct') || '',
        toggleRoleBtn.getAttribute('data-toggle-member-role') || ''
      );
      return;
    }

    var editRoleBtn = target.closest('[data-edit-role]');
    if (editRoleBtn) {
      startEditRole(editRoleBtn.getAttribute('data-edit-role') || '');
      return;
    }

    var deleteRoleBtn = target.closest('[data-delete-role]');
    if (deleteRoleBtn && state.activeSpaceId) {
      var delId = deleteRoleBtn.getAttribute('data-delete-role') || '';
      var targetRole = findRoleById(delId);
      confirmAction('确定删除自定义标签「' + ((targetRole && targetRole.name) || delId) + '」？', true).then(function (ok) {
        if (!ok) { return; }
        call('delete_space_role', { space_id: state.activeSpaceId, role_id: delId }).then(function (res) {
          if (!res || res.success === false) {
            if (res && res.code === 'unsupported') {
              toast('当前版本后端暂不支持删除自定义标签');
              return;
            }
            showError((res && res.error) || '删除标签失败');
            return;
          }
          if (state.editingRoleId === delId) { resetRoleEditor(); }
          toast('已删除自定义标签');
          loadSpaceRoles(state.activeSpaceId);
          refresh();
        }).catch(function (err) { showError(String(err)); });
      });
      return;
    }

    var iconPickBtn = target.closest('[data-pick-role-icon]');
    if (iconPickBtn && el('role-edit-icon')) {
      el('role-edit-icon').value = iconPickBtn.getAttribute('data-pick-role-icon') || '';
      return;
    }

    var colorPickBtn = target.closest('[data-pick-role-color]');
    if (colorPickBtn && el('role-edit-color')) {
      el('role-edit-color').value = colorPickBtn.getAttribute('data-pick-role-color') || '#22d3ee';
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

  App.openSpaceHub = openSpaceHub;
  App.openInviteDialog = openInviteDialog;
  App.generateInviteCode = generateInviteCode;
  App.toggleCurrentSpaceTun = toggleCurrentSpaceTun;
  App.handleHostAction = handleHostAction;
  App.bindDomEvents = bindDomEvents;
  App.handleDelegatedClick = handleDelegatedClick;
})();
