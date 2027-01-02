/** group-mesh 全量渲染、get_status 刷新与 wait_changed 长轮询。 */

(function () {
  'use strict';

  var App = window.GroupMeshApp;
  var state = App.state;
  var call = App.call;
  var showError = App.showError;
  var syncProfilesAndRolesFromStatus = App.syncProfilesAndRolesFromStatus;
  var renderBanners = App.renderBanners;
  var renderOnboarding = App.renderOnboarding;
  var renderOverviewPanel = App.renderOverviewPanel;
  var renderDiagnosticsPanel = App.renderDiagnosticsPanel;
  var renderMemberDrawer = App.renderMemberDrawer;
  var renderProfilePopover = App.renderProfilePopover;
  var hideProfilePopover = App.hideProfilePopover;
  var loadSpaceRoles = App.loadSpaceRoles;
  var loadSpaceHistory = App.loadSpaceHistory;
  var pushChrome = App.pushChrome;

  function renderAll() {
    var st = state.status;
    if (!st) { return; }
    syncProfilesAndRolesFromStatus(st);
    renderBanners(st);
    var inOnboarding = renderOnboarding(st);
    if (!inOnboarding && st.space) {
      if (state.panel === 'governance' && typeof App.hasGovernanceAccess === 'function' && !App.hasGovernanceAccess()) {
        state.panel = 'overview';
        if (typeof App.applyPanelDom === 'function') { App.applyPanelDom('overview'); }
      }
      renderOverviewPanel(st);
      renderDiagnosticsPanel(st);
      if (typeof App.renderGovernancePanel === 'function') { App.renderGovernancePanel(st); }
      renderMemberDrawer(st);
      if (state.activeProfilePub) { renderProfilePopover(state.activeProfilePub); }
      if (window.GroupMeshFiles) {
        window.GroupMeshFiles.setSpaceContext(st.space.id, st.local_shares || []);
      }
      if (window.GroupMeshChat) {
        window.GroupMeshChat.setSpaceContext(st.space.id);
      }
      if (window.GroupMeshLan) {
        window.GroupMeshLan.setStatus(st);
      }
    } else {
      hideProfilePopover();
      renderMemberDrawer(null);
      if (window.GroupMeshChat) {
        window.GroupMeshChat.setSpaceContext('');
      }
      if (window.GroupMeshLan) {
        window.GroupMeshLan.setStatus(st);
      }
    }
    pushChrome();
  }

  // ── 状态刷新与单调版本号 `wait_changed` 长轮询 ─────────────────────────

  function refresh(explicitSpaceId) {
    var targetSid = typeof explicitSpaceId === 'string' ? explicitSpaceId : state.activeSpaceId;
    return call('get_status', targetSid ? { space_id: targetSid } : {}).then(function (res) {
      if (!res || res.success === false) {
        showError((res && res.error) || '读取组网状态失败');
        return;
      }
      state.status = res;
      state.activeSpaceId = (res.space && res.space.id) ? res.space.id : '';
      if (typeof res.revision === 'number') {
        state.revision = res.revision;
      }
      if (typeof res.epoch === 'string') {
        state.epoch = res.epoch;
      }
      renderAll();
      if (window.GroupMeshLan && typeof window.GroupMeshLan.refresh === 'function') {
        try { window.GroupMeshLan.refresh(); } catch (_e) { /* 局域网卡片刷新失败不阻塞状态刷新 */ }
      }
      if (state.activeSpaceId && state.activeSpaceId !== state.rolesFetchedSpaceId && state.rolesSupported) {
        state.rolesFetchedSpaceId = state.activeSpaceId;
        loadSpaceRoles(state.activeSpaceId);
      }
      if (state.panel === 'governance' && state.govSection === 'advanced' && state.activeSpaceId) {
        loadSpaceHistory(state.activeSpaceId);
      }
    }).catch(function (err) {
      showError(String(err));
    });
  }

  function startWatchLoop() {
    if (!state.visible || state.disposed) { return; }
    state.watchGeneration += 1;
    var gen = state.watchGeneration;

    function step() {
      if (!state.visible || state.disposed || gen !== state.watchGeneration) {
        return;
      }
      call('wait_changed', {
        since_revision: state.revision,
        epoch: state.epoch,
        timeout_s: 15
      }).then(function (res) {
        if (!state.visible || state.disposed || gen !== state.watchGeneration) {
          return;
        }
        if (res && res.closed) {
          return;
        }
        if (res && res.changed) {
          state.revision = res.revision;
          state.epoch = res.epoch;
          return refresh().then(function () {
            setTimeout(step, 80);
          });
        }
        setTimeout(step, 120);
      }).catch(function () {
        if (!state.visible || state.disposed || gen !== state.watchGeneration) {
          return;
        }
        setTimeout(step, 2500);
      });
    }

    setTimeout(step, 200);
  }

  function stopWatchLoop() {
    state.watchGeneration += 1;
  }

  function freshnessChanged(report) {
    if (!report || typeof report !== 'object') { return false; }
    if (report.action === 'skip') { return false; }
    if (report.action === 'verify') { return true; }
    var added = Number(report.added || 0);
    var changed = Number(report.changed || 0);
    var removed = Number(report.removed || 0);
    var newDirs = Array.isArray(report.new_dirs) ? report.new_dirs.length : Number(report.new_dirs || 0);
    var vanishedDirs = Array.isArray(report.vanished_dirs) ? report.vanished_dirs.length : Number(report.vanished_dirs || 0);
    return (added + changed + removed + newDirs + vanishedDirs) > 0;
  }

  App.renderAll = renderAll;
  App.refresh = refresh;
  App.startWatchLoop = startWatchLoop;
  App.stopWatchLoop = stopWatchLoop;
  App.freshnessChanged = freshnessChanged;
})();
