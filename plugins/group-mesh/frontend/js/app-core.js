/** group-mesh 前端共享状态、通用工具、弹窗与 Bridge 调用。 */

(function () {
  'use strict';

  var App = window.GroupMeshApp = window.GroupMeshApp || {};
  App.chromeClient = null;

  function isWideViewport() {
    return typeof window !== 'undefined' && Number(window.innerWidth || 0) >= 780;
  }

  var state = {
    status: null,
    activeSpaceId: '',
    panel: 'overview',
    membersOpen: isWideViewport(),
    spaceHubTab: 'create',
    activePairOfferId: '',
    legacyDismissed: false,
    peersCount: 0,
    revision: null,
    epoch: null,
    visible: true,
    disposed: false,
    watchGeneration: 0,
    historyItems: [],
    profiles: {},
    roles: [],
    roleAssignments: {},
    rolesSpaceId: '',
    rolesFetchedSpaceId: '',
    rolesSupported: true,
    rolesHeadId: '',
    memberRolesAccount: '',
    memberRolesQuery: '',
    govSection: 'roles',
    govRoleId: '',
    govRoleTab: 'display',
    govRoleDraft: null,
    govRoleMemberQuery: '',
    govMemberQuery: '',
    govMemberRoleFilter: '',
    govSelectedMember: '',
    govSettingsDraft: null,
    activeProfilePub: '',
    profileTagPickerOpen: false,
    profileDraftAvatarB64: null,
    profileDraftAvatarMime: null,
    profileDraftAvatarClear: false,
    profileDraftBannerB64: null,
    profileDraftBannerMime: null,
    profileDraftBannerClear: false,
    profileDraftBannerUrl: '',
    profileCrop: null,
    editingRoleId: ''
  };

  function el(id) {
    return document.getElementById(id);
  }

  function escapeHtml(text) {
    return String(text === null || text === undefined ? '' : text)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  function iconHtml(name) {
    if (window.Icons && typeof window.Icons.html === 'function') {
      var full = name.indexOf('icon:') === 0 ? name : ('icon:' + name);
      return window.Icons.html(full);
    }
    return '';
  }

  function formatSize(bytes) {
    var value = Number(bytes);
    if (!isFinite(value) || value <= 0) { return '0 B'; }
    var units = ['B', 'KiB', 'MiB', 'GiB', 'TiB'];
    var index = 0;
    while (value >= 1024 && index < units.length - 1) {
      value /= 1024;
      index += 1;
    }
    return (index === 0 ? String(Math.round(value)) : value.toFixed(1)) + ' ' + units[index];
  }

  function pad2(n) {
    return n < 10 ? ('0' + n) : String(n);
  }

  function formatTime(unixSec) {
    if (!unixSec) { return '-'; }
    try {
      var d = new Date(Number(unixSec) * 1000);
      if (isNaN(d.getTime())) { return String(unixSec); }
      var now = new Date();
      var hhmm = pad2(d.getHours()) + ':' + pad2(d.getMinutes());
      if (d.getFullYear() === now.getFullYear()
          && d.getMonth() === now.getMonth()
          && d.getDate() === now.getDate()) {
        return '今天 ' + hhmm;
      }
      var mmdd = pad2(d.getMonth() + 1) + '-' + pad2(d.getDate());
      if (d.getFullYear() === now.getFullYear()) {
        return mmdd + ' ' + hhmm;
      }
      return d.getFullYear() + '-' + mmdd + ' ' + hhmm;
    } catch (_e) {
      return String(unixSec);
    }
  }

  function formatChannelName(channelId, rawName) {
    var cid = String(channelId || '');
    var name = String(rawName || '');
    if (cid === 'general' && (!name || name === 'general')) {
      return '综合';
    }
    return name || cid || '文字频道';
  }

  function shortKey(key) {
    var s = String(key || '');
    if (s.length <= 16) { return s; }
    return s.slice(0, 10) + '…' + s.slice(-6);
  }

  function sanitizeHexColor(raw) {
    var val = String(raw || '').trim();
    return /^#[0-9a-fA-F]{3,8}$/.test(val) ? val : '';
  }

  function toast(message) {
    if (window.Toast && typeof window.Toast.success === 'function') {
      window.Toast.success(message);
    }
  }

  function showError(message) {
    var banner = el('error-banner');
    var textNode = el('error-banner-text');
    if (!banner || !textNode) { return; }
    if (!message) {
      banner.hidden = true;
      textNode.textContent = '';
      return;
    }
    textNode.textContent = String(message);
    banner.hidden = false;
  }

  function confirmAction(message, isDanger) {
    if (typeof window.confirmDialog === 'function') {
      return window.confirmDialog(message, { danger: Boolean(isDanger) });
    }
    return Promise.resolve(true);
  }

  var lastModalOpen = false;

  function currentModalOpen() {
    return Boolean(document.querySelector('.modal.active'));
  }

  function syncModalOpen() {
    var open = currentModalOpen();
    if (open === lastModalOpen) { return; }
    lastModalOpen = open;
    if (App.chromeClient && typeof App.chromeClient.chrome === 'function') {
      App.chromeClient.chrome({ modalOpen: open });
    } else if (typeof App.postChrome === 'function') {
      App.postChrome({ type: 'cubby:chrome', modalOpen: open });
    } else if (window.ChromeClient && typeof window.ChromeClient.post === 'function') {
      window.ChromeClient.post({ type: 'cubby:chrome', modalOpen: open });
    }
  }

  function closeAllModals() {
    var activeModals = document.querySelectorAll('.modal.active');
    for (var i = 0; i < activeModals.length; i += 1) {
      var node = activeModals[i];
      if (node.id) {
        closeModal(node.id);
      } else if (window.Shell && window.Shell.dialog && typeof window.Shell.dialog.close === 'function') {
        window.Shell.dialog.close(node);
        node.classList.remove('active');
      } else {
        node.classList.remove('active');
      }
    }
    syncModalOpen();
  }

  function openModal(id) {
    var node = el(id);
    if (!node) { return; }
    node.classList.add('active');
    if (window.Shell && window.Shell.dialog && typeof window.Shell.dialog.open === 'function') {
      window.Shell.dialog.open(node);
    }
    syncModalOpen();
  }

  function closeModal(id) {
    var node = el(id);
    if (!node) { return; }
    if (typeof App.onBeforeModalClose === 'function') {
      try { App.onBeforeModalClose(id); } catch (_e) { /* 清理失败不阻塞关闭 */ }
    }
    if (window.Shell && window.Shell.dialog && typeof window.Shell.dialog.close === 'function') {
      window.Shell.dialog.close(node);
    } else {
      node.classList.remove('active');
    }
    syncModalOpen();
  }

  function copyText(value, okLabel) {
    if (!value) { return; }
    if (navigator.clipboard && typeof navigator.clipboard.writeText === 'function') {
      navigator.clipboard.writeText(String(value)).then(function () {
        toast(okLabel || '已复制到剪贴板');
      }).catch(function () {
        toast(okLabel || '已复制');
      });
      return;
    }
    toast(okLabel || '已复制');
  }

  function call(method, args) {
    if (!window.Bridge || typeof window.Bridge.call !== 'function') {
      return Promise.reject(new Error('Bridge 不可用：请在格子铺主窗口中打开插件'));
    }
    return window.Bridge.call(method, args || {});
  }

  function localVirtualIp(st) {
    if (!st || !st.account || !st.roster || !Array.isArray(st.roster.members)) {
      return '';
    }
    var myDevKey = st.account.device_key || '';
    for (var i = 0; i < st.roster.members.length; i += 1) {
      var devs = st.roster.members[i].devices || [];
      for (var j = 0; j < devs.length; j += 1) {
        if (devs[j].device_key === myDevKey && devs[j].vip) {
          return String(devs[j].vip);
        }
      }
    }
    return '';
  }

  App.state = state;
  App.el = el;
  App.escapeHtml = escapeHtml;
  App.iconHtml = iconHtml;
  App.formatSize = formatSize;
  App.formatTime = formatTime;
  App.formatChannelName = formatChannelName;
  App.shortKey = shortKey;
  App.sanitizeHexColor = sanitizeHexColor;
  App.toast = toast;
  App.showError = showError;
  App.confirmAction = confirmAction;
  App.currentModalOpen = currentModalOpen;
  App.syncModalOpen = syncModalOpen;
  App.closeAllModals = closeAllModals;
  App.openModal = openModal;
  App.closeModal = closeModal;
  App.copyText = copyText;
  App.call = call;
  App.localVirtualIp = localVirtualIp;
})();
