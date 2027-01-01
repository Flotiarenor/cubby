/**
 * 视频播放器模块：播放器 HTML、控制条绑定、播放状态与全屏交互。
 *
 * 依赖 chat-core.js 提供的 window.GroupMeshChatInternal；跨模块调用统一经 Core，
 * 不再持有第二份状态或重复实现工具函数。
 */
(function () {
  'use strict';

  var Core = window.GroupMeshChatInternal;
  var R = Core.runtime;
  var state = Core.state;

  Core.renderVideoPlayerHtml = function renderVideoPlayerHtml(videoUrl, thumbUrl, name, sha, durationText) {
    var totalLabel = durationText || '00:00';
    var speedItems = Core.VIDEO_SPEEDS.map(function (spd) {
      var label = spd + 'x';
      var activeCls = spd === 1 ? ' is-active' : '';
      return '<button type="button" class="gm-vp-speed-opt' + activeCls + '"' +
        ' data-vp-speed="' + Core.escapeHtml(String(spd)) + '" role="menuitemradio"' +
        ' aria-checked="' + (spd === 1 ? 'true' : 'false') + '">' + Core.escapeHtml(label) + '</button>';
    }).join('');
    return (
      '<div class="gm-media-video-wrap gm-vplayer" data-vp-sha="' + Core.escapeHtml(sha) + '"' +
        ' aria-label="视频播放器：' + Core.escapeHtml(name) + '">' +
        '<video class="gm-chat-video gm-vplayer-video" playsinline preload="metadata"' +
          ' src="' + Core.escapeHtml(videoUrl) + '"' +
          (thumbUrl ? (' poster="' + Core.escapeHtml(thumbUrl) + '"') : '') + '></video>' +
        (sha
          ? '<div class="gm-vp-top-actions">' +
              '<button type="button" class="gm-vp-save-btn" data-chat-save="' + Core.escapeHtml(sha) + '"' +
                ' title="保存到本地" aria-label="保存到本地">' +
                Core.iconSvg('download') + '<span>保存</span>' +
              '</button>' +
            '</div>'
          : '') +
        '<button type="button" class="gm-vp-center-btn" data-vp-action="toggle"' +
          ' title="播放" aria-label="播放">' +
          '<span class="gm-vp-center-play">' + Core.iconSvg('play', 'gm-media-play-glyph') + '</span>' +
          '<span class="gm-vp-center-replay">' + Core.iconSvg('rotate-cw') + '</span>' +
        '</button>' +
        '<div class="gm-vp-controls">' +
          '<div class="gm-vp-seek" role="slider" tabindex="0" aria-label="播放进度"' +
            ' aria-valuemin="0" aria-valuemax="100" aria-valuenow="0">' +
            '<div class="gm-vp-seek-track">' +
              '<div class="gm-vp-buffered" style="width:0%"></div>' +
              '<div class="gm-vp-played" style="width:0%"></div>' +
            '</div>' +
            '<div class="gm-vp-seek-thumb" style="left:0%"></div>' +
          '</div>' +
          '<div class="gm-vp-bar-row">' +
            '<div class="gm-vp-left">' +
              '<button type="button" class="gm-vp-btn gm-vp-play-btn" data-vp-action="toggle"' +
                ' title="播放" aria-label="播放">' +
                '<span class="gm-vp-ic-play">' + Core.iconSvg('play') + '</span>' +
                '<span class="gm-vp-ic-pause">' + Core.iconSvg('pause') + '</span>' +
                '<span class="gm-vp-ic-replay">' + Core.iconSvg('rotate-cw') + '</span>' +
              '</button>' +
              '<span class="gm-vp-time">' +
                '<span class="gm-vp-cur">00:00</span>' +
                '<span class="gm-vp-sep">/</span>' +
                '<span class="gm-vp-dur">' + Core.escapeHtml(totalLabel) + '</span>' +
              '</span>' +
            '</div>' +
            '<div class="gm-vp-right">' +
              '<div class="gm-vp-vol-wrap">' +
                '<button type="button" class="gm-vp-btn gm-vp-mute-btn" data-vp-action="mute"' +
                  ' title="静音" aria-label="静音">' +
                  '<span class="gm-vp-ic-vol-high">' + Core.iconSvg('volume-2') + '</span>' +
                  '<span class="gm-vp-ic-vol-low">' + Core.iconSvg('volume-1') + '</span>' +
                  '<span class="gm-vp-ic-vol-mute">' + Core.iconSvg('volume-x') + '</span>' +
                '</button>' +
                '<input type="range" class="gm-vp-volume" min="0" max="1" step="0.05" value="1"' +
                  ' style="--range-val:100%" aria-label="音量">' +
              '</div>' +
              '<div class="gm-vp-speed-wrap">' +
                '<button type="button" class="gm-vp-btn gm-vp-speed-btn" data-vp-action="speed-menu"' +
                  ' title="播放倍速" aria-label="播放倍速" aria-haspopup="menu" aria-expanded="false">1x</button>' +
                '<div class="gm-vp-speed-menu" role="menu" aria-label="倍速选择" hidden>' +
                  speedItems +
                '</div>' +
              '</div>' +
              '<button type="button" class="gm-vp-btn gm-vp-fs-btn" data-vp-action="fullscreen"' +
                ' title="全屏" aria-label="全屏" aria-pressed="false">' +
                '<span class="gm-vp-ic-fs-enter">' + Core.iconSvg('maximize-2') + '</span>' +
                '<span class="gm-vp-ic-fs-exit">' + Core.minimizeIconSvg() + '</span>' +
              '</button>' +
            '</div>' +
          '</div>' +
        '</div>' +
      '</div>'
    );
  };

  Core.initVideoPlayers = function initVideoPlayers(root) {
    if (!root || typeof root.querySelectorAll !== 'function') { return; }
    var players = root.querySelectorAll('.gm-vplayer');
    Array.prototype.forEach.call(players, function (player) {
      if (player.getAttribute('data-vp-R.bound') === '1') { return; }
      player.setAttribute('data-vp-R.bound', '1');
      var video = player.querySelector('.gm-vplayer-video');
      if (!video) { return; }
      var seekEl = player.querySelector('.gm-vp-seek');
      var bufferedEl = player.querySelector('.gm-vp-buffered');
      var playedEl = player.querySelector('.gm-vp-played');
      var thumbEl = player.querySelector('.gm-vp-seek-thumb');
      var curEl = player.querySelector('.gm-vp-cur');
      var durEl = player.querySelector('.gm-vp-dur');
      var volEl = player.querySelector('.gm-vp-volume');
      var speedBtn = player.querySelector('.gm-vp-speed-btn');
      var speedMenu = player.querySelector('.gm-vp-speed-menu');
      var playBtn = player.querySelector('.gm-vp-play-btn');
      var centerBtn = player.querySelector('.gm-vp-center-btn');
      var hideTimer = null;
      var clickTimer = null;
      var seeking = false;

      function clearHideTimer() {
        if (hideTimer) {
          clearTimeout(hideTimer);
          hideTimer = null;
        }
      }

      function revealControls() {
        player.classList.remove('is-controls-hidden');
        clearHideTimer();
        if (!video.paused && !video.ended && (!speedMenu || speedMenu.hidden)) {
          hideTimer = setTimeout(function () {
            if (!player.isConnected) { return; }
            if (!video.paused && !video.ended && !seeking && (!speedMenu || speedMenu.hidden)) {
              player.classList.add('is-controls-hidden');
            }
          }, Core.VIDEO_CONTROLS_HIDE_MS);
        }
      }

      function closeSpeedMenu() {
        if (speedMenu) { speedMenu.hidden = true; }
        if (speedBtn) { speedBtn.setAttribute('aria-expanded', 'false'); }
      }

      function syncPlayState() {
        var ended = Boolean(video.ended);
        var playing = !video.paused && !ended;
        player.classList.toggle('is-playing', playing);
        player.classList.toggle('is-ended', ended);
        var label = ended ? '重播' : (playing ? '暂停' : '播放');
        if (playBtn) {
          playBtn.title = label;
          playBtn.setAttribute('aria-label', label);
        }
        if (centerBtn) {
          centerBtn.title = label;
          centerBtn.setAttribute('aria-label', label);
        }
        if (playing) {
          revealControls();
        } else {
          clearHideTimer();
          player.classList.remove('is-controls-hidden');
        }
      }

      function syncVolumeState() {
        var muted = Boolean(video.muted || video.volume <= 0);
        var low = !muted && video.volume < 0.5;
        player.classList.toggle('is-muted', muted);
        player.classList.toggle('is-vol-low', low);
        var pct = muted ? 0 : Math.round(Math.max(0, Math.min(1, Number(video.volume))) * 100);
        if (volEl) {
          volEl.value = muted ? '0' : String(video.volume);
          volEl.style.setProperty('--range-val', pct + '%');
        }
      }

      function syncTimeState() {
        var dur = Number(video.duration);
        var cur = Number(video.currentTime || 0);
        if (curEl) { curEl.textContent = Core.formatTimeSec(cur); }
        if (isFinite(dur) && dur > 0) {
          if (durEl) { durEl.textContent = Core.formatTimeSec(dur); }
          var pct = Math.max(0, Math.min(100, (cur / dur) * 100));
          if (playedEl) { playedEl.style.width = pct + '%'; }
          if (thumbEl) { thumbEl.style.left = pct + '%'; }
          if (seekEl) {
            seekEl.setAttribute('aria-valuemax', String(Math.round(dur)));
            seekEl.setAttribute('aria-valuenow', String(Math.round(cur)));
          }
        }
      }

      function syncBuffered() {
        var dur = Number(video.duration);
        if (!bufferedEl || !isFinite(dur) || dur <= 0 || !video.buffered || !video.buffered.length) {
          return;
        }
        var end = video.buffered.end(video.buffered.length - 1);
        var pct = Math.max(0, Math.min(100, (end / dur) * 100));
        bufferedEl.style.width = pct + '%';
      }

      function syncRateState() {
        var rate = Number(video.playbackRate || 1);
        if (speedBtn) { speedBtn.textContent = rate + 'x'; }
        if (speedMenu) {
          Array.prototype.forEach.call(speedMenu.querySelectorAll('[data-vp-speed]'), function (opt) {
            var active = Math.abs(Number(opt.getAttribute('data-vp-speed')) - rate) < 0.01;
            opt.classList.toggle('is-active', active);
            opt.setAttribute('aria-checked', active ? 'true' : 'false');
          });
        }
      }

      function togglePlay() {
        if (video.ended) {
          try { video.currentTime = 0; } catch (_e) { /* 忽略 seek 失败 */ }
        }
        if (video.paused || video.ended) {
          var p = video.play();
          if (p && typeof p.catch === 'function') { p.catch(function () {}); }
        } else {
          video.pause();
        }
        syncPlayState();
      }

      var localFsActive = false;
      var windowStateListener = null;
      var savedPlayerOffset = null;
      var fsExitResizeHandler = null;
      var fsExitSettleTimer = null;

      function setHostVideoFullscreen(enabled) {
        try {
          if (window.parent && window.parent !== window && window.parent.document) {
            if (enabled) {
              window.parent.document.documentElement.setAttribute('data-video-fullscreen', 'true');
            } else {
              window.parent.document.documentElement.removeAttribute('data-video-fullscreen');
            }
          }
        } catch (_e) { /* 忽略跨域或测试环境 */ }
        try {
          var api = window.parent && window.parent.pywebview && window.parent.pywebview.api;
          if (api && typeof api.system_set_window_fullscreen === 'function') {
            api.system_set_window_fullscreen(Boolean(enabled));
          }
        } catch (_e) { /* 忽略非桌面环境 */ }
      }

      function detachWindowStateListener() {
        if (!windowStateListener) { return; }
        try {
          if (window.parent && window.parent !== window) {
            window.parent.removeEventListener('cubby:window-state', windowStateListener);
          }
        } catch (_e) { /* 忽略跨域 */ }
        windowStateListener = null;
      }

      function clearFsExitRestoreHooks() {
        if (fsExitResizeHandler) {
          window.removeEventListener('resize', fsExitResizeHandler);
          fsExitResizeHandler = null;
        }
        if (fsExitSettleTimer) {
          clearTimeout(fsExitSettleTimer);
          fsExitSettleTimer = null;
        }
      }

      function restoreChatScrollPosition() {
        clearFsExitRestoreHooks();
        var targetOffset = savedPlayerOffset;
        savedPlayerOffset = null;
        var apply = function () {
          var box = Core.el('chat-messages');
          if (!box || !player.isConnected) { return; }
          var boxRect = box.getBoundingClientRect();
          var pRect = player.getBoundingClientRect();
          var desired = (typeof targetOffset === 'number' && isFinite(targetOffset))
            ? Math.max(16, Math.min(targetOffset, Math.max(16, boxRect.height - Math.min(pRect.height, boxRect.height * 0.6))))
            : Math.max(16, (boxRect.height - pRect.height) / 2);
          var delta = (pRect.top - boxRect.top) - desired;
          if (Math.abs(delta) >= 1) {
            Core.withSuppressedScrollTrack(function () {
              box.scrollTop = Math.max(0, box.scrollTop + delta);
            });
          }
        };
        apply();
        if (typeof window.requestAnimationFrame === 'function') {
          window.requestAnimationFrame(function () {
            apply();
            window.requestAnimationFrame(apply);
          });
        }
        // 等待桌面端 Win32 退出全屏异步缩回窗口尺寸后再对齐一次，避免被窗口尺寸回流顶偏
        fsExitResizeHandler = function () { apply(); };
        window.addEventListener('resize', fsExitResizeHandler);
        fsExitSettleTimer = setTimeout(function () {
          apply();
          clearFsExitRestoreHooks();
        }, 260);
      }

      function applyFullscreenUi(active) {
        localFsActive = Boolean(active);
        player.classList.toggle('is-fullscreen', localFsActive);
        var fsBtn = player.querySelector('.gm-vp-fs-btn');
        if (fsBtn) {
          var label = localFsActive ? '退出全屏' : '全屏';
          fsBtn.title = label;
          fsBtn.setAttribute('aria-label', label);
          fsBtn.setAttribute('aria-pressed', localFsActive ? 'true' : 'false');
        }
        revealControls();
      }

      function enterFullscreen() {
        clearFsExitRestoreHooks();
        var box = Core.el('chat-messages');
        if (box && savedPlayerOffset === null) {
          var boxRect = box.getBoundingClientRect();
          var pRect = player.getBoundingClientRect();
          savedPlayerOffset = pRect.top - boxRect.top;
          R.chatPinToBottom = false;
          var parentMsg = player.closest ? player.closest('.gm-chat-msg[data-msg-id]') : null;
          if (parentMsg) {
            R.activeScrollAnchor = {
              msgId: parentMsg.getAttribute('data-msg-id') || '',
              offsetTop: parentMsg.getBoundingClientRect().top - boxRect.top
            };
          }
        }
        applyFullscreenUi(true);
        setHostVideoFullscreen(true);
        detachWindowStateListener();
        windowStateListener = function (ev) {
          if (ev && ev.detail && ev.detail.fullscreen === false && localFsActive) {
            exitFullscreen();
          }
        };
        try {
          if (window.parent && window.parent !== window) {
            window.parent.addEventListener('cubby:window-state', windowStateListener);
          }
        } catch (_e) { /* 忽略跨域 */ }
        var req = player.requestFullscreen || player.webkitRequestFullscreen;
        if (typeof req === 'function') {
          try {
            var reqRes = req.call(player);
            if (reqRes && typeof reqRes.catch === 'function') { reqRes.catch(function () {}); }
          } catch (_e) { /* 忽略不支持原生全屏，已由宿主全屏接管 */ }
        }
      }

      function exitFullscreen() {
        detachWindowStateListener();
        var wasActive = localFsActive;
        applyFullscreenUi(false);
        if (wasActive) {
          setHostVideoFullscreen(false);
        }
        var fsEl = document.fullscreenElement || document.webkitFullscreenElement;
        if (fsEl === player) {
          var exit = document.exitFullscreen || document.webkitExitFullscreen;
          if (typeof exit === 'function') {
            try {
              var exitRes = exit.call(document);
              if (exitRes && typeof exitRes.catch === 'function') { exitRes.catch(function () {}); }
            } catch (_e) { /* 忽略退出全屏失败 */ }
          }
        }
        if (wasActive) {
          restoreChatScrollPosition();
        }
      }

      function toggleFullscreen() {
        var fsEl = document.fullscreenElement || document.webkitFullscreenElement;
        if (localFsActive || fsEl === player) {
          exitFullscreen();
        } else {
          enterFullscreen();
        }
      }

      function syncFullscreenState() {
        var fsEl = document.fullscreenElement || document.webkitFullscreenElement;
        if (fsEl === player) {
          applyFullscreenUi(true);
        } else if (localFsActive && !fsEl) {
          exitFullscreen();
        }
      }
      player._gmSyncFs = syncFullscreenState;
      player._gmExitFs = exitFullscreen;

      function seekFromClientX(clientX) {
        if (!seekEl || !isFinite(video.duration) || video.duration <= 0) { return; }
        var rect = seekEl.getBoundingClientRect();
        if (!rect.width) { return; }
        var ratio = Math.max(0, Math.min(1, (clientX - rect.left) / rect.width));
        video.currentTime = ratio * video.duration;
        syncTimeState();
      }

      video.addEventListener('loadedmetadata', function () { syncTimeState(); syncBuffered(); });
      video.addEventListener('durationchange', syncTimeState);
      video.addEventListener('timeupdate', syncTimeState);
      video.addEventListener('progress', syncBuffered);
      video.addEventListener('play', syncPlayState);
      video.addEventListener('pause', syncPlayState);
      video.addEventListener('ended', syncPlayState);
      video.addEventListener('volumechange', syncVolumeState);
      video.addEventListener('ratechange', syncRateState);

      video.addEventListener('click', function (ev) {
        ev.stopPropagation();
        closeSpeedMenu();
        if (clickTimer) {
          clearTimeout(clickTimer);
          clickTimer = null;
          return;
        }
        clickTimer = setTimeout(function () {
          clickTimer = null;
          togglePlay();
        }, 200);
      });
      video.addEventListener('dblclick', function (ev) {
        ev.stopPropagation();
        if (clickTimer) {
          clearTimeout(clickTimer);
          clickTimer = null;
        }
        toggleFullscreen();
      });

      player.addEventListener('mouseenter', revealControls);
      player.addEventListener('mousemove', revealControls);
      player.addEventListener('mouseleave', function () {
        closeSpeedMenu();
        if (!video.paused && !video.ended && !seeking) {
          clearHideTimer();
          player.classList.add('is-controls-hidden');
        }
      });
      player.addEventListener('fullscreenchange', syncFullscreenState);
      player.addEventListener('webkitfullscreenchange', syncFullscreenState);

      player.addEventListener('click', function (ev) {
        var target = ev.target;
        if (!target || typeof target.closest !== 'function') { return; }
        var speedOpt = target.closest('[data-vp-speed]');
        if (speedOpt) {
          ev.stopPropagation();
          var nextRate = Number(speedOpt.getAttribute('data-vp-speed'));
          if (isFinite(nextRate) && nextRate > 0) {
            video.playbackRate = nextRate;
            syncRateState();
          }
          closeSpeedMenu();
          revealControls();
          return;
        }
        var actBtn = target.closest('[data-vp-action]');
        if (!actBtn) { return; }
        ev.stopPropagation();
        var action = actBtn.getAttribute('data-vp-action');
        if (action === 'toggle') {
          closeSpeedMenu();
          togglePlay();
        } else if (action === 'mute') {
          if (video.muted || video.volume <= 0) {
            video.muted = false;
            if (video.volume <= 0) { video.volume = 1; }
          } else {
            video.muted = true;
          }
          syncVolumeState();
          revealControls();
        } else if (action === 'speed-menu') {
          if (speedMenu) {
            var willOpen = speedMenu.hidden;
            speedMenu.hidden = !willOpen;
            speedBtn.setAttribute('aria-expanded', willOpen ? 'true' : 'false');
            revealControls();
          }
        } else if (action === 'fullscreen') {
          closeSpeedMenu();
          toggleFullscreen();
        }
      });

      if (volEl) {
        volEl.addEventListener('input', function (ev) {
          ev.stopPropagation();
          var v = Number(volEl.value);
          video.volume = isFinite(v) ? Math.max(0, Math.min(1, v)) : 1;
          video.muted = video.volume <= 0;
          syncVolumeState();
          revealControls();
        });
        volEl.addEventListener('click', function (ev) { ev.stopPropagation(); });
      }

      if (seekEl) {
        seekEl.addEventListener('pointerdown', function (ev) {
          ev.stopPropagation();
          seeking = true;
          if (typeof seekEl.setPointerCapture === 'function') {
            try { seekEl.setPointerCapture(ev.pointerId); } catch (_e) { /* 忽略捕获失败 */ }
          }
          seekFromClientX(ev.clientX);
          revealControls();
        });
        seekEl.addEventListener('pointermove', function (ev) {
          if (!seeking) { return; }
          seekFromClientX(ev.clientX);
        });
        seekEl.addEventListener('pointerup', function (ev) {
          if (!seeking) { return; }
          seeking = false;
          seekFromClientX(ev.clientX);
          revealControls();
        });
        seekEl.addEventListener('pointercancel', function () {
          seeking = false;
          revealControls();
        });
        seekEl.addEventListener('keydown', function (ev) {
          if (!isFinite(video.duration) || video.duration <= 0) { return; }
          if (ev.key === 'ArrowLeft') {
            ev.preventDefault();
            video.currentTime = Math.max(0, video.currentTime - 5);
            syncTimeState();
          } else if (ev.key === 'ArrowRight') {
            ev.preventDefault();
            video.currentTime = Math.min(video.duration, video.currentTime + 5);
            syncTimeState();
          }
        });
        seekEl.addEventListener('click', function (ev) { ev.stopPropagation(); });
      }

      var saveBtn = player.querySelector('.gm-vp-save-btn');
      if (saveBtn) {
        saveBtn.addEventListener('click', function (ev) {
          ev.stopPropagation();
          var sha = saveBtn.getAttribute('data-chat-save') || '';
          if (sha) { Core.saveAttachment(sha); }
        });
      }

      syncVolumeState();
      syncRateState();
      syncPlayState();
    });
  };
})();
