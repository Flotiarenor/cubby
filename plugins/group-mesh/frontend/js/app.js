/**
 * group-mesh v2 三侧栏内容页主控制器。
 *
 * 与壳 PluginChrome 的职责分工：
 *   - 壳渲染空间图标轨（Sidebar 2）、可折叠频道导航（Sidebar 3）、顶栏动作与底部多行动作状态栏；
 *   - 本页通过 ChromeClient 上报 rail、brand、nav 徽标、actions 与 statusItems，
 *     并响应频道切换、图标轨空间切换、状态栏快捷按钮及顶栏动作；
 *   - 状态同步采用 wait_changed 单调版本号长轮询，页面隐藏时暂停长轮询。
 */


(function () {
  'use strict';

  var App = window.GroupMeshApp = window.GroupMeshApp || {};
  var state = App.state;
  var call = App.call;
  var toast = App.toast;
  var showError = App.showError;
  var escapeHtml = App.escapeHtml;
  var iconHtml = App.iconHtml;
  var formatSize = App.formatSize;
  var formatTime = App.formatTime;
  var copyText = App.copyText;
  var confirmAction = App.confirmAction;
  var openModal = App.openModal;
  var closeModal = App.closeModal;
  var refresh = App.refresh;
  var freshnessChanged = App.freshnessChanged;
  var startWatchLoop = App.startWatchLoop;
  var stopWatchLoop = App.stopWatchLoop;
  var setPanel = App.setPanel;
  var baseHeadId = App.baseHeadId;
  var onChatChannelsChanged = App.onChatChannelsChanged;
  var getMemberProfileInfo = App.getMemberProfileInfo;
  var memberDisplayGroupRole = App.memberDisplayGroupRole;
  var sanitizeHexColor = App.sanitizeHexColor;
  var bindDomEvents = App.bindDomEvents;
  var pushChrome = App.pushChrome;
  var handleHostAction = App.handleHostAction;
  var startActivityPreview = App.startActivityPreview;
  var stopActivityPreview = App.stopActivityPreview;

  function postChrome(payload) {
    if (!window.ChromeClient || typeof window.ChromeClient.post !== 'function') { return; }
    window.ChromeClient.post(payload);
  }
  App.postChrome = postChrome;

  function bindLifecycle() {
    if (!window.PluginLifecycle) { return; }
    if (typeof window.PluginLifecycle.onShow === 'function') {
      window.PluginLifecycle.onShow(function () {
        state.visible = true;
        if (window.GroupMeshChat) { window.GroupMeshChat.setVisible(true); }
        if (window.Freshness && typeof window.Freshness.sync === 'function') {
          window.Freshness.sync('group-mesh', '').then(function (rep) {
            if (freshnessChanged(rep)) {
              refresh();
            }
          }).catch(function () {});
        }
        startWatchLoop();
        if (typeof startActivityPreview === 'function') { startActivityPreview(); }
      });
    }
    if (typeof window.PluginLifecycle.onHide === 'function') {
      window.PluginLifecycle.onHide(function () {
        state.visible = false;
        if (window.GroupMeshChat) { window.GroupMeshChat.setVisible(false); }
        stopWatchLoop();
        if (typeof stopActivityPreview === 'function') { stopActivityPreview(); }
        if (window.GroupMeshFiles) { window.GroupMeshFiles.stopPolling(); }
      });
    }
    if (typeof window.PluginLifecycle.onDispose === 'function') {
      window.PluginLifecycle.onDispose(function () {
        state.disposed = true;
        state.visible = false;
        stopWatchLoop();
        if (typeof stopActivityPreview === 'function') { stopActivityPreview(); }
        if (window.GroupMeshFiles) { window.GroupMeshFiles.stopPolling(); }
        if (window.GroupMeshChat) { window.GroupMeshChat.stopPolling(); }
        if (window.GroupMeshLan) { window.GroupMeshLan.stopPolling(); }
      });
    }
  }

  function init() {
    if (window.ChromeClient && typeof window.ChromeClient.create === 'function') {
      App.chromeClient = window.ChromeClient.create({
        onView: function (view) { setPanel(view); },
        onAction: handleHostAction,
        onMessage: function (data) {
          if (data && data.type === 'cubby:freshness' && freshnessChanged(data.report)) {
            refresh();
          }
        }
      }, { dedupeFreshness: true });
      App.chromeClient.bind();
    }

    if (window.GroupMeshFiles) {
      window.GroupMeshFiles.init({
        call: call,
        toast: toast,
        showError: showError,
        escapeHtml: escapeHtml,
        iconHtml: iconHtml,
        formatSize: formatSize,
        confirmAction: confirmAction,
        openModal: openModal,
        closeModal: closeModal,
        refresh: refresh,
        onPeersCount: function (count) {
          state.peersCount = count;
          pushChrome();
        }
      });
    }

    if (window.GroupMeshChat) {
      window.GroupMeshChat.init({
        call: call,
        toast: toast,
        showError: showError,
        escapeHtml: escapeHtml,
        iconHtml: iconHtml,
        formatSize: formatSize,
        formatTime: formatTime,
        copyText: copyText,
        confirmAction: confirmAction,
        openModal: openModal,
        closeModal: closeModal,
        refresh: refresh,
        getStatus: function () { return state.status; },
        getMemberProfile: getMemberProfileInfo,
        getMemberRoleColor: function (acct) {
          var r = memberDisplayGroupRole(acct);
          return r ? sanitizeHexColor(r.color) : '';
        },
        getBaseHeadId: baseHeadId,
        isChatActive: function () {
          return Boolean(state.visible && state.panel === 'chat' && state.status && state.status.space);
        },
        onChannelsChanged: onChatChannelsChanged,
        onRequestView: function (view) { setPanel(view); }
      });
    }

    if (window.GroupMeshLan) {
      window.GroupMeshLan.init({
        call: call,
        toast: toast,
        showError: showError,
        escapeHtml: escapeHtml,
        formatSize: formatSize,
        formatTime: formatTime,
        confirmAction: confirmAction,
        refresh: refresh,
        getStatus: function () { return state.status; },
        getBaseHeadId: baseHeadId
      });
    }

    bindDomEvents();
    bindLifecycle();
    setPanel('overview');
    if (typeof startActivityPreview === 'function') { startActivityPreview(); }
    refresh().then(function () {
      startWatchLoop();
    });
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }

  App.bindLifecycle = bindLifecycle;
  App.init = init;
})();
