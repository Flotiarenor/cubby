/** group-mesh 前端头像缓存、安全校验与头像 DOM 渲染。 */

(function () {
  'use strict';

  var App = window.GroupMeshApp;
  var state = App.state;
  var call = App.call;
  var escapeHtml = App.escapeHtml;

  var AVATAR_STORAGE_PREFIX = 'gm_avatar_v1:';
  var AVATAR_CACHE_LIMIT = 64;
  var AVATAR_MIME_WHITELIST = {
    'image/png': true,
    'image/jpeg': true,
    'image/webp': true,
    'image/gif': true
  };

  var avatarMemory = {};
  var avatarInFlight = {};

  function avatarInitial(name) {
    var chars = Array.from(String(name || '').trim());
    return chars.length ? chars[0].toUpperCase() : '?';
  }

  function avatarHue(seed) {
    var text = String(seed || 'cubby');
    var hash = 0;
    for (var i = 0; i < text.length; i += 1) {
      hash = ((hash << 5) - hash + text.charCodeAt(i)) | 0;
    }
    return Math.abs(hash) % 360;
  }

  function isSafeAvatarMime(mime) {
    return Object.prototype.hasOwnProperty.call(AVATAR_MIME_WHITELIST, String(mime || '').toLowerCase());
  }

  function isSafeAvatarUrl(url) {
    var val = String(url || '').trim();
    if (!val || /[\u0000-\u001f\u007f]/.test(val)) { return false; }
    if (/^data:image\/(png|jpeg|webp|gif);base64,[A-Za-z0-9+/=]+$/i.test(val)) { return true; }
    if (val.charAt(0) === '/' && val.charAt(1) !== '/') { return true; }
    return /^https?:\/\//i.test(val);
  }

  function readAvatarFromStorage(sha) {
    if (!sha) { return ''; }
    try {
      var raw = window.localStorage.getItem(AVATAR_STORAGE_PREFIX + sha);
      if (!raw) { return ''; }
      if (isSafeAvatarUrl(raw)) { return raw; }
    } catch (_e) { /* localStorage 不可用时仅使用内存缓存 */ }
    return '';
  }

  function writeAvatarToStorage(sha, dataUrl) {
    if (!sha || !isSafeAvatarUrl(dataUrl)) { return; }
    try {
      var keys = [];
      for (var i = 0; i < window.localStorage.length; i += 1) {
        var k = window.localStorage.key(i);
        if (k && k.indexOf(AVATAR_STORAGE_PREFIX) === 0) {
          keys.push(k);
        }
      }
      if (keys.length >= AVATAR_CACHE_LIMIT) {
        window.localStorage.removeItem(keys[0]);
      }
      window.localStorage.setItem(AVATAR_STORAGE_PREFIX + sha, dataUrl);
    } catch (_e) {
      try {
        for (var j = window.localStorage.length - 1; j >= 0; j -= 1) {
          var key = window.localStorage.key(j);
          if (key && key.indexOf(AVATAR_STORAGE_PREFIX) === 0) {
            window.localStorage.removeItem(key);
            break;
          }
        }
        window.localStorage.setItem(AVATAR_STORAGE_PREFIX + sha, dataUrl);
      } catch (_e2) { /* 忽略配额限制 */ }
    }
  }

  function extractAvatarUrl(res) {
    if (!res || res.success === false) { return ''; }
    if (res.data_url && isSafeAvatarUrl(res.data_url)) { return String(res.data_url); }
    if (res.url && isSafeAvatarUrl(res.url)) { return String(res.url); }
    var b64 = String(res.avatar_b64 || res.data_b64 || '').trim();
    var mime = String(res.avatar_mime || res.mime || 'image/webp').toLowerCase().trim();
    if (!b64 || !isSafeAvatarMime(mime)) { return ''; }
    var candidate = 'data:' + mime + ';base64,' + b64.replace(/\s+/g, '');
    return isSafeAvatarUrl(candidate) ? candidate : '';
  }

  function getCachedAvatarUrl(sha) {
    var key = String(sha || '').trim();
    if (!key) { return ''; }
    if (Object.prototype.hasOwnProperty.call(avatarMemory, key)) {
      return avatarMemory[key];
    }
    var stored = readAvatarFromStorage(key);
    if (stored) {
      avatarMemory[key] = stored;
      return stored;
    }
    return '';
  }

  function requestAvatar(sha) {
    var key = String(sha || '').trim();
    if (!key || getCachedAvatarUrl(key) || avatarInFlight[key]) { return; }
    avatarInFlight[key] = true;
    call('get_avatar', { avatar_sha256: key }).then(function (res) {
      delete avatarInFlight[key];
      var url = extractAvatarUrl(res);
      if (!url) { return; }
      avatarMemory[key] = url;
      writeAvatarToStorage(key, url);
      if (state.status) {
        App.renderMemberDrawer(state.status);
        if (state.activeProfilePub) { App.renderProfilePopover(state.activeProfilePub); }
      }
      if (window.GroupMeshChat && typeof window.GroupMeshChat.rerenderMessages === 'function') {
        window.GroupMeshChat.rerenderMessages();
      }
    }).catch(function () {
      delete avatarInFlight[key];
    });
  }

  function avatarCircleHtml(name, seed, sizeClass, avatarUrl, avatarSha) {
    var hue = avatarHue(seed || name);
    var safeUrl = isSafeAvatarUrl(avatarUrl) ? avatarUrl : '';
    var inner = safeUrl
      ? ('<img class="gm-avatar-img" src="' + escapeHtml(safeUrl) + '" alt=""' +
          (avatarSha ? (' data-avatar-sha="' + escapeHtml(avatarSha) + '"') : '') + '>')
      : escapeHtml(avatarInitial(name));
    return '<span class="' + sizeClass + '" aria-hidden="true" style="--gm-hue:' + hue + '">' + inner + '</span>';
  }

  App.avatarMemory = avatarMemory;
  App.avatarInFlight = avatarInFlight;
  App.avatarInitial = avatarInitial;
  App.avatarHue = avatarHue;
  App.isSafeAvatarMime = isSafeAvatarMime;
  App.isSafeAvatarUrl = isSafeAvatarUrl;
  App.readAvatarFromStorage = readAvatarFromStorage;
  App.writeAvatarToStorage = writeAvatarToStorage;
  App.extractAvatarUrl = extractAvatarUrl;
  App.getCachedAvatarUrl = getCachedAvatarUrl;
  App.requestAvatar = requestAvatar;
  App.avatarCircleHtml = avatarCircleHtml;
})();
