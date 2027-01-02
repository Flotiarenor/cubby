/** group-mesh 活动展示：轮询本机自动展示快照（当前只含识别到的 Steam 游戏），
 *  更新成员列表与个人资料浮卡里的展示；不在空间大厅单独占位。 */

(function () {
  'use strict';

  var App = window.GroupMeshApp;
  var state = App.state;
  var call = App.call;

  var POLL_MS = 5000;
  var timer = null;
  var inflight = false;
  var lastSignature = null;

  function formatElapsed(totalSeconds) {
    var s = Math.max(0, Math.floor(Number(totalSeconds) || 0));
    var h = Math.floor(s / 3600);
    var m = Math.floor((s % 3600) / 60);
    var sec = s % 60;
    if (h > 0) { return h + ' 小时 ' + m + ' 分'; }
    if (m > 0) { return m + ' 分 ' + sec + ' 秒'; }
    return sec + ' 秒';
  }

  function safeIcon(icon) {
    return typeof icon === 'string' && /^data:image\/png;base64,[A-Za-z0-9+/=]+$/.test(icon) ? icon : '';
  }

  function activitySummary(activity) {
    if (!activity) { return ''; }
    if (activity.outer) { return String(activity.outer); }
    if (activity.kind === 'music') {
      var song = activity.title
        ? String(activity.title) + (activity.artist ? ' - ' + String(activity.artist) : '')
        : '';
      return '正在听 ' + (song || String(activity.name || ''));
    }
    var prefix = activity.kind === 'game' ? '正在玩 ' : (activity.kind === 'music' ? '正在听 ' : '正在用 ');
    if (activity.kind === 'custom') { prefix = ''; }
    return prefix + String(activity.name || '');
  }

  function apply(res) {
    var failed = !res || res.success === false;
    var enabled = !(res && res.enabled === false);
    var activity = (!failed && enabled && res.activity) ? res.activity : null;
    state.activityEnabled = enabled;
    state.selfActivity = activity;
    var sig = activity
      ? [enabled ? '1' : '0', activity.kind || '', activity.app_id || '', activity.name || '',
         activity.outer || '', activity.title || '', activity.artist || '',
         Math.floor(Number(activity.elapsed_seconds || 0) / 60)].join('|')
      : (enabled ? 'none' : 'off');
    if (sig === lastSignature) { return; }
    lastSignature = sig;
    if (App.renderMemberDrawer) { App.renderMemberDrawer(state.status); }
    if (state.activeProfilePub && App.renderProfilePopover) {
      App.renderProfilePopover(state.activeProfilePub);
    }
  }

  function tick() {
    if (!state.visible || state.disposed) { return; }
    if (inflight) { return; }
    inflight = true;
    call('get_self_activity', {}).then(function (res) {
      inflight = false;
      apply(res);
    }).catch(function () {
      inflight = false;
      apply({ success: false });
    });
  }

  function startActivityPreview() {
    if (!timer) { timer = window.setInterval(tick, POLL_MS); }
    tick();
  }

  function stopActivityPreview() {
    if (timer) { window.clearInterval(timer); timer = null; }
  }

  function refreshActivityPreview() { tick(); }

  App.formatActivityElapsed = formatElapsed;
  App.activitySummaryText = activitySummary;
  App.activityIconUrl = safeIcon;
  App.refreshActivityPreview = refreshActivityPreview;
  App.startActivityPreview = startActivityPreview;
  App.stopActivityPreview = stopActivityPreview;
})();
