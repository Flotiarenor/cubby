/**
 * 媒体展示模块：文本只读预览、图片灯箱与 Bridge URL 兼容处理。
 *
 * 依赖 chat-core.js 提供的 window.GroupMeshChatInternal；跨模块调用统一经 Core，
 * 不再持有第二份状态或重复实现工具函数。
 */
(function () {
  'use strict';

  var Core = window.GroupMeshChatInternal;
  var R = Core.runtime;
  var state = Core.state;

  Core.resetTextPreviewState = function resetTextPreviewState() {
    R.textPreviewState.seq += 1;
    if (R.textPreviewState.controller) {
      try { R.textPreviewState.controller.abort(); } catch (_e) { /* 忽略中止异常 */ }
      R.textPreviewState.controller = null;
    }
    R.textPreviewState.sha = '';
    R.textPreviewState.text = '';
    R.textPreviewState.truncated = false;
    var preEl = Core.el('chat-text-preview-content');
    if (preEl) {
      preEl.textContent = '';
      preEl.hidden = true;
    }
    var noticeEl = Core.el('chat-text-preview-notice');
    if (noticeEl) {
      noticeEl.textContent = '';
      noticeEl.hidden = true;
    }
    var stateEl = Core.el('chat-text-preview-state');
    if (stateEl) {
      stateEl.textContent = '';
      stateEl.classList.remove('is-error');
      stateEl.hidden = true;
    }
    var copyBtn = Core.el('btn-text-preview-copy');
    if (copyBtn) { copyBtn.disabled = true; }
  };

  Core.showTextPreviewError = function showTextPreviewError(message) {
    var stateEl = Core.el('chat-text-preview-state');
    var preEl = Core.el('chat-text-preview-content');
    var noticeEl = Core.el('chat-text-preview-notice');
    var copyBtn = Core.el('btn-text-preview-copy');
    if (preEl) {
      preEl.textContent = '';
      preEl.hidden = true;
    }
    if (noticeEl) {
      noticeEl.textContent = '';
      noticeEl.hidden = true;
    }
    if (stateEl) {
      stateEl.textContent = String(message || '读取文件内容失败');
      stateEl.classList.add('is-error');
      stateEl.hidden = false;
    }
    if (copyBtn) { copyBtn.disabled = true; }
  };

  Core.tryDecodeStrict = function tryDecodeStrict(bytes, encoding, maxTailTrim) {
    if (typeof TextDecoder === 'undefined') { return null; }
    var decoder;
    try {
      decoder = new TextDecoder(encoding, { fatal: true });
    } catch (_e) {
      return null;
    }
    var trims = maxTailTrim > 0 ? maxTailTrim : 0;
    for (var trim = 0; trim <= trims; trim += 1) {
      if (trim > 0 && bytes.byteLength <= trim) { break; }
      var view = trim > 0 ? bytes.subarray(0, bytes.byteLength - trim) : bytes;
      try {
        return decoder.decode(view);
      } catch (_e2) {
        if (trim === trims) { return null; }
      }
    }
    return null;
  };

  Core.decodeTextBytes = function decodeTextBytes(bytes, isTruncated) {
    if (!bytes || !bytes.byteLength) { return { text: '', encoding: 'UTF-8' }; }
    if (typeof TextDecoder === 'undefined') {
      var fallback = '';
      for (var i = 0; i < bytes.length; i += 1) {
        fallback += String.fromCharCode(bytes[i]);
      }
      try { return { text: decodeURIComponent(escape(fallback)), encoding: 'UTF-8' }; }
      catch (_e) { return { text: fallback, encoding: 'UTF-8' }; }
    }
    if (bytes.byteLength >= 3 && bytes[0] === 0xEF && bytes[1] === 0xBB && bytes[2] === 0xBF) {
      return { text: new TextDecoder('utf-8', { fatal: false }).decode(bytes), encoding: 'UTF-8' };
    }
    if (bytes.byteLength >= 2 && bytes[0] === 0xFF && bytes[1] === 0xFE) {
      try {
        return { text: new TextDecoder('utf-16le', { fatal: false }).decode(bytes), encoding: 'UTF-16LE' };
      } catch (_e1) { /* 回退继续尝试 */ }
    }
    if (bytes.byteLength >= 2 && bytes[0] === 0xFE && bytes[1] === 0xFF) {
      try {
        return { text: new TextDecoder('utf-16be', { fatal: false }).decode(bytes), encoding: 'UTF-16BE' };
      } catch (_e2) { /* 回退继续尝试 */ }
    }
    var utf8Strict = Core.tryDecodeStrict(bytes, 'utf-8', isTruncated ? 3 : 0);
    if (utf8Strict !== null) {
      return { text: utf8Strict, encoding: 'UTF-8' };
    }
    var gbStrict = Core.tryDecodeStrict(bytes, 'gb18030', isTruncated ? 2 : 0);
    if (gbStrict !== null) {
      return { text: gbStrict, encoding: 'GB18030' };
    }
    return { text: new TextDecoder('utf-8', { fatal: false }).decode(bytes), encoding: 'UTF-8' };
  };

  Core.readResponseTextWithLimit = function readResponseTextWithLimit(response, limitBytes) {
    if (response.body && typeof response.body.getReader === 'function') {
      var reader = response.body.getReader();
      var chunks = [];
      var kept = 0;
      var truncated = false;
      var pump = function () {
        return reader.read().then(function (step) {
          if (step.done) {
            var merged = new Uint8Array(kept);
            var offset = 0;
            for (var i = 0; i < chunks.length; i += 1) {
              merged.set(chunks[i], offset);
              offset += chunks[i].byteLength;
            }
            var decoded = Core.decodeTextBytes(merged, truncated);
            return {
              text: decoded.text,
              encoding: decoded.encoding,
              truncated: truncated,
              byteLength: kept
            };
          }
          var val = step.value;
          if (!val || !val.byteLength) { return pump(); }
          var remaining = limitBytes - kept;
          if (val.byteLength > remaining) {
            if (remaining > 0) {
              chunks.push(val.subarray(0, remaining));
              kept += remaining;
            }
            truncated = true;
            try { reader.cancel().catch(function () {}); } catch (_e) { /* 忽略取消异常 */ }
            var mergedCut = new Uint8Array(kept);
            var off = 0;
            for (var j = 0; j < chunks.length; j += 1) {
              mergedCut.set(chunks[j], off);
              off += chunks[j].byteLength;
            }
            var decodedCut = Core.decodeTextBytes(mergedCut, true);
            return {
              text: decodedCut.text,
              encoding: decodedCut.encoding,
              truncated: true,
              byteLength: kept
            };
          }
          chunks.push(val);
          kept += val.byteLength;
          return pump();
        });
      };
      return pump();
    }
    return response.arrayBuffer().then(function (buf) {
      var bytes = new Uint8Array(buf);
      var isTruncated = bytes.byteLength > limitBytes;
      var view = isTruncated ? bytes.subarray(0, limitBytes) : bytes;
      var decoded = Core.decodeTextBytes(view, isTruncated);
      return {
        text: decoded.text,
        encoding: decoded.encoding,
        truncated: isTruncated,
        byteLength: view.byteLength
      };
    });
  };

  Core.openTextPreview = function openTextPreview(sha) {
    var target = String(sha || '');
    if (!target || !state.spaceId) { return; }
    var found = Core.findAttachmentAndState(target);
    if (!found || !found.attachment) { return; }
    var att = found.attachment;
    if (!Core.isTextPreviewableAttachment(att)) { return; }
    var entry = found.entry || { state: 'remote_only' };
    var modal = Core.el('chat-text-preview-modal');
    if (!modal) { return; }

    Core.resetTextPreviewState();
    R.textPreviewState.sha = target;
    var seq = R.textPreviewState.seq;
    var fileName = att.name ? String(att.name) : '文本文件';
    var fileSize = Number(att.size || entry.total_bytes || 0);
    var titleEl = Core.el('chat-text-preview-title');
    var metaEl = Core.el('chat-text-preview-meta');
    var stateEl = Core.el('chat-text-preview-state');
    var preEl = Core.el('chat-text-preview-content');
    var noticeEl = Core.el('chat-text-preview-notice');
    var copyBtn = Core.el('btn-text-preview-copy');
    var saveBtn = Core.el('btn-text-preview-save');

    if (titleEl) { titleEl.textContent = fileName; }
    if (metaEl) { metaEl.textContent = fileSize > 0 ? Core.formatSize(fileSize) : ''; }
    if (saveBtn) { saveBtn.disabled = false; }
    if (copyBtn) { copyBtn.disabled = true; }
    if (stateEl) {
      stateEl.textContent = '正在读取文件内容…';
      stateEl.classList.remove('is-error');
      stateEl.hidden = false;
    }
    if (preEl) {
      preEl.textContent = '';
      preEl.hidden = true;
    }
    if (noticeEl) {
      noticeEl.textContent = '';
      noticeEl.hidden = true;
    }
    if (R.deps && typeof R.deps.openModal === 'function') {
      R.deps.openModal('chat-text-preview-modal');
    } else {
      modal.classList.add('active');
    }

    if (entry.state !== 'cached') {
      Core.showTextPreviewError('文件当前未在本地缓存中（可能已被清理），请先下载后再预览。');
      return;
    }

    var blobUrl = Core.sanitizeTextBlobUrl(entry.url) || Core.buildChatBlobUrl(state.spaceId, target);
    var controller = typeof AbortController === 'function' ? new AbortController() : null;
    R.textPreviewState.controller = controller;
    var fetchOpts = { credentials: 'same-origin' };
    if (controller) { fetchOpts.signal = controller.signal; }

    fetch(blobUrl, fetchOpts).then(function (res) {
      if (R.textPreviewState.seq !== seq) { return null; }
      if (!res || !res.ok) {
        var status = res ? Number(res.status || 0) : 0;
        if (status === 404) {
          Core.showTextPreviewError('缓存中未找到该文件（可能已被清理或淘汰），请重新下载后再试。');
        } else if (status === 403) {
          Core.showTextPreviewError('无权读取该附件，请检查当前空间成员状态。');
        } else {
          Core.showTextPreviewError('读取文件内容失败' + (status ? ('（HTTP ' + status + '）') : '') + '。');
        }
        return null;
      }
      return Core.readResponseTextWithLimit(res, Core.TEXT_PREVIEW_MAX_BYTES);
    }).then(function (result) {
      if (!result || R.textPreviewState.seq !== seq) { return; }
      R.textPreviewState.controller = null;
      R.textPreviewState.text = result.text;
      R.textPreviewState.truncated = Boolean(result.truncated);
      var lineCount = Core.countTextLines(result.text);
      var sizeLabel = fileSize > 0 ? Core.formatSize(fileSize) : Core.formatSize(result.byteLength);
      if (metaEl) {
        var encSuffix = (result.encoding && result.encoding !== 'UTF-8')
          ? (' · ' + result.encoding)
          : '';
        metaEl.textContent = sizeLabel + ' · ' +
          (result.truncated ? ('前 512 KiB 共 ' + lineCount + ' 行') : (lineCount + ' 行')) +
          encSuffix;
      }
      if (noticeEl) {
        if (result.truncated) {
          noticeEl.textContent = '文件较大，当前仅预览前 512 KiB，可点击「保存到本地」查看完整内容';
          noticeEl.hidden = false;
        } else {
          noticeEl.textContent = '';
          noticeEl.hidden = true;
        }
      }
      if (stateEl) {
        stateEl.textContent = '';
        stateEl.classList.remove('is-error');
        stateEl.hidden = true;
      }
      if (preEl) {
        // 严禁 innerHTML：仅通过 textContent 渲染纯文本以彻底防范 XSS
        preEl.textContent = result.text;
        preEl.hidden = false;
      }
      if (copyBtn) { copyBtn.disabled = false; }
    }).catch(function (err) {
      if (R.textPreviewState.seq !== seq) { return; }
      if (err && err.name === 'AbortError') { return; }
      R.textPreviewState.controller = null;
      Core.showTextPreviewError('读取文件内容失败：文件可能已从缓存淘汰或网络连接中断。');
    });
  };

  Core.collectChannelImages = function collectChannelImages() {
    var items = [];
    var seen = {};
    state.messages.forEach(function (msg) {
      if (!msg || !Array.isArray(msg.attachments)) { return; }
      msg.attachments.forEach(function (att) {
        if (!att || !att.sha256) { return; }
        var sha = String(att.sha256);
        if (seen[sha]) { return; }
        var info = Core.classifyAttachment(att);
        if (info.category !== 'image' && info.category !== 'large-image') { return; }
        var entry = Core.attachmentStateOf(msg, att, state.attachmentStates);
        if (!entry || entry.state !== 'cached') { return; }
        var url = Core.sanitizePreviewUrl(entry.url);
        if (!url) { return; }
        seen[sha] = true;
        items.push({
          sha256: sha,
          name: att.name ? String(att.name) : '图片',
          size: Number(att.size || 0),
          url: url
        });
      });
    });
    return items;
  };

  Core.isDirectPreviewUrl = function isDirectPreviewUrl(raw) {
    var value = String(raw || '');
    if (/^data:image\/(png|jpeg|webp|gif);base64,/i.test(value)) { return true; }
    if (/^https?:\/\//i.test(value) || /^blob:/i.test(value)) { return true; }
    if (value.charAt(0) === '/' && value.charAt(1) !== '/' && value.indexOf('/file?') !== 0) {
      return true;
    }
    return false;
  };

  Core.installBridgeUrlPassthrough = function installBridgeUrlPassthrough() {
    if (typeof window === 'undefined' || !window.Bridge || R.origBridgeOriginalUrl !== null) {
      return;
    }
    R.origBridgeOriginalUrl = typeof window.Bridge.originalUrl === 'function'
      ? window.Bridge.originalUrl
      : false;
    window.Bridge.originalUrl = function (path) {
      if (Core.isDirectPreviewUrl(path)) { return String(path); }
      if (R.origBridgeOriginalUrl) {
        return R.origBridgeOriginalUrl.call(window.Bridge, path);
      }
      return String(path || '');
    };
  };

  Core.restoreBridgeUrlPassthrough = function restoreBridgeUrlPassthrough() {
    if (R.origBridgeOriginalUrl === null) { return; }
    if (typeof window !== 'undefined' && window.Bridge) {
      if (R.origBridgeOriginalUrl) {
        window.Bridge.originalUrl = R.origBridgeOriginalUrl;
      } else {
        delete window.Bridge.originalUrl;
      }
    }
    R.origBridgeOriginalUrl = null;
  };

  Core.syncLightboxSaveBtn = function syncLightboxSaveBtn() {
    if (!R.sharedLightboxSaveBtn || !R.sharedLightbox) { return; }
    var idx = R.sharedLightbox.getIndex();
    var item = R.sharedLightboxItems[idx];
    var sha = item ? item.sha256 : '';
    R.sharedLightboxSaveBtn.setAttribute('data-chat-save', sha);
    R.sharedLightboxSaveBtn.hidden = !sha;
  };

  Core.ensureSharedLightbox = function ensureSharedLightbox() {
    if (R.sharedLightbox) { return R.sharedLightbox; }
    if (typeof window === 'undefined' || typeof window.createLightbox !== 'function') {
      return null;
    }
    try {
      var prevCount = document.body.querySelectorAll('.lightbox').length;
      R.sharedLightbox = window.createLightbox({
        counter: true,
        labels: {
          dialog: '聊天图片查看器',
          image: '聊天图片',
          previous: '上一张',
          next: '下一张',
          close: '关闭',
          counter: '{current} / {total}'
        },
        getImageUrl: function (item) { return item ? item.url : ''; },
        infoProvider: function (item) {
          if (!item) { return ''; }
          Core.syncLightboxSaveBtn();
          R.lightboxSha = item.sha256 || '';
          var parts = [item.name || '图片'];
          if (item.size > 0) { parts.push(Core.formatSize(item.size)); }
          return parts;
        },
        onClose: function () {
          R.lightboxSha = '';
          R.sharedLightboxItems = [];
          Core.restoreBridgeUrlPassthrough();
        }
      });
      var overlays = document.body.querySelectorAll('.lightbox');
      R.sharedLightboxOverlay = overlays.length > prevCount
        ? overlays[overlays.length - 1]
        : (overlays[0] || null);
      if (R.sharedLightboxOverlay) {
        R.sharedLightboxOverlay.classList.add('gm-chat-lightbox');
        var saveBtn = document.createElement('button');
        saveBtn.type = 'button';
        saveBtn.className = 'gm-lightbox-save-btn';
        saveBtn.title = '保存原图到本地';
        saveBtn.setAttribute('aria-label', '保存原图');
        saveBtn.innerHTML = Core.iconSvg('download') + '<span>保存原图</span>';
        saveBtn.addEventListener('click', function (ev) {
          ev.stopPropagation();
          var sha = saveBtn.getAttribute('data-chat-save') || R.lightboxSha;
          if (sha) { Core.saveAttachment(sha); }
        });
        R.sharedLightboxOverlay.appendChild(saveBtn);
        R.sharedLightboxSaveBtn = saveBtn;
      }
      return R.sharedLightbox;
    } catch (_e) {
      R.sharedLightbox = null;
      R.sharedLightboxOverlay = null;
      R.sharedLightboxSaveBtn = null;
      return null;
    }
  };

  Core.ensureFallbackLightbox = function ensureFallbackLightbox() {
    if (R.fallbackLightboxEl) { return R.fallbackLightboxEl; }
    var box = document.createElement('div');
    box.id = 'chat-lightbox';
    box.className = 'gm-lightbox';
    box.setAttribute('role', 'dialog');
    box.setAttribute('aria-modal', 'true');
    box.setAttribute('aria-label', '图片预览');
    box.hidden = true;
    box.innerHTML =
      '<div class="gm-lightbox-backdrop" data-lightbox-close="true"></div>' +
      '<div class="gm-lightbox-toolbar">' +
        '<div class="gm-lightbox-meta">' +
          '<span id="chat-lightbox-name" class="gm-lightbox-name"></span>' +
          '<span id="chat-lightbox-size" class="gm-lightbox-size"></span>' +
        '</div>' +
        '<div class="gm-lightbox-actions">' +
          '<button type="button" class="gm-lightbox-btn" id="btn-chat-lightbox-save" title="保存到本地" aria-label="保存到本地">' +
            Core.iconSvg('download') + '<span>保存原图</span>' +
          '</button>' +
          '<button type="button" class="gm-lightbox-btn gm-lightbox-close" id="btn-chat-lightbox-close" title="关闭 (Esc)" aria-label="关闭">' +
            Core.iconSvg('x') +
          '</button>' +
        '</div>' +
      '</div>' +
      '<div class="gm-lightbox-stage" data-lightbox-close="true">' +
        '<img id="chat-lightbox-img" class="gm-lightbox-img" src="" alt="">' +
      '</div>';
    box.addEventListener('click', function (ev) {
      var target = ev.target;
      if (!target || typeof target.closest !== 'function') { return; }
      if (target.closest('#btn-chat-lightbox-save')) {
        if (R.lightboxSha) { Core.saveAttachment(R.lightboxSha); }
        return;
      }
      if (target.closest('#btn-chat-lightbox-close') || target.getAttribute('data-lightbox-close') === 'true') {
        Core.closeLightbox();
      }
    });
    document.body.appendChild(box);
    R.fallbackLightboxEl = box;
    return box;
  };

  Core.openLightbox = function openLightbox(sha) {
    var target = String(sha || '');
    if (!target) { return; }
    var items = Core.collectChannelImages();
    var idx = -1;
    for (var i = 0; i < items.length; i += 1) {
      if (items[i].sha256 === target) { idx = i; break; }
    }
    if (idx < 0) {
      var entry = state.attachmentStates[target];
      var fallbackUrl = entry ? Core.sanitizePreviewUrl(entry.url) : '';
      if (!fallbackUrl) { return; }
      var att = Core.findAttachmentMeta(target);
      items = [{
        sha256: target,
        name: att && att.name ? String(att.name) : '图片',
        size: att && att.size ? Number(att.size) : 0,
        url: fallbackUrl
      }];
      idx = 0;
    }
    var lb = Core.ensureSharedLightbox();
    if (lb) {
      R.sharedLightboxItems = items;
      R.lightboxSha = items[idx].sha256;
      Core.installBridgeUrlPassthrough();
      lb.show(items, idx);
      Core.syncLightboxSaveBtn();
      return;
    }
    var cur = items[idx];
    var box = Core.ensureFallbackLightbox();
    var img = box.querySelector('#chat-lightbox-img');
    var nameEl = box.querySelector('#chat-lightbox-name');
    var sizeEl = box.querySelector('#chat-lightbox-size');
    if (!img) { return; }
    R.lightboxSha = cur.sha256;
    img.src = cur.url;
    img.alt = cur.name || '图片预览';
    if (nameEl) { nameEl.textContent = cur.name || '图片'; }
    if (sizeEl) { sizeEl.textContent = cur.size > 0 ? Core.formatSize(cur.size) : ''; }
    box.hidden = false;
  };

  Core.closeLightbox = function closeLightbox() {
    R.lightboxSha = '';
    if (R.sharedLightbox && typeof R.sharedLightbox.isOpen === 'function' && R.sharedLightbox.isOpen()) {
      R.sharedLightbox.hide();
    } else {
      Core.restoreBridgeUrlPassthrough();
    }
    if (R.fallbackLightboxEl) {
      R.fallbackLightboxEl.hidden = true;
      var img = R.fallbackLightboxEl.querySelector('#chat-lightbox-img');
      if (img) { img.removeAttribute('src'); }
    }
  };
})();
