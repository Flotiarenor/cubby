/**
 * 附件状态机模块：分块上传、后台拉取、轮询、下载保存与草稿附件卡片。
 *
 * 依赖 chat-core.js 提供的 window.GroupMeshChatInternal；跨模块调用统一经 Core，
 * 不再持有第二份状态或重复实现工具函数。
 */
(function () {
  'use strict';

  var Core = window.GroupMeshChatInternal;
  var R = Core.runtime;
  var state = Core.state;

  Core.uploadPercent = function uploadPercent(task) {
    if (!task || !task.size) { return 0; }
    var total = task.state === 'uploading' || task.state === 'reading'
      ? Number(task.size)
      : (task.total || Number(task.size));
    if (total <= 0) { return 0; }
    var done = task.state === 'done' ? total : Number(task.progress || 0);
    return Math.max(0, Math.min(100, Math.round(done * 100 / total)));
  };

  Core.revokeUrlSafe = function revokeUrlSafe(url) {
    if (!url || typeof url !== 'string' || !/^blob:/i.test(url)) { return; }
    try {
      if (typeof URL !== 'undefined' && typeof URL.revokeObjectURL === 'function') {
        URL.revokeObjectURL(url);
      }
    } catch (_e) { /* 忽略已释放对象 URL */ }
  };

  Core.revokeItemUrls = function revokeItemUrls(item) {
    if (!item) { return; }
    if (item.previewUrl) {
      Core.revokeUrlSafe(item.previewUrl);
      item.previewUrl = '';
    }
  };

  Core.syncSendButtonState = function syncSendButtonState() {
    var btn = Core.el('btn-chat-send');
    if (!btn) { return; }
    var input = Core.el('chat-input');
    var hasText = Boolean(input && String(input.value || '').trim());
    var hasAtts = state.pendingAttachments.length > 0;
    btn.classList.toggle('has-content', hasText || hasAtts);
  };

  Core.renderPendingCard = function renderPendingCard(item, opts) {
    var isUpload = Boolean(opts && opts.isUpload);
    var name = String(item.name || '附件');
    var size = Number(item.size || 0);
    var sizeText = Core.formatSize(size);
    var info = Core.classifyAttachment({ name: name, mime: item.mime, size: size });
    var pct = isUpload ? Core.uploadPercent(item) : 100;
    var failed = isUpload && item.state === 'failed';
    var reading = isUpload && item.state === 'reading';
    var removeAttr = isUpload
      ? ('data-chat-cancel-upload="' + Core.escapeHtml(item.id) + '"')
      : ('data-chat-remove-attachment="' + Core.escapeHtml(String(opts.index)) + '"');
    var removeLabel = isUpload ? (failed ? '移除上传' : '取消上传') : '移除附件';
    var titleAttr = name + (size > 0 ? (' (' + sizeText + ')') : '');
    var durationText = Core.formatDuration(item.durationMs || item.duration_ms);
    var thumbSrc = Core.sanitizeLocalObjectUrl(item.thumbDataUrl || item.previewUrl || '');

    // 图片 / GIF：72×72 圆角缩略图卡
    if (info.category === 'image' || info.category === 'large-image') {
      return (
        '<div class="gm-pending-card gm-pending-card--image' + (failed ? ' is-failed' : '') + '"' +
          ' data-pending-kind="image" title="' + Core.escapeHtml(titleAttr) + '">' +
          (thumbSrc
            ? '<img class="gm-pending-thumb" src="' + Core.escapeHtml(thumbSrc) + '" alt="' + Core.escapeHtml(name) + '">'
            : '<div class="gm-pending-thumb-ph">' + Core.iconSvg('images') + '</div>') +
          (info.category === 'large-image'
            ? '<span class="gm-pending-badge">' + Core.escapeHtml(sizeText) + '</span>'
            : '') +
          (isUpload && !failed
            ? '<div class="gm-pending-progress"><div class="gm-pending-progress-fill" style="width:' + (reading ? 18 : pct) + '%"></div></div>'
            : '') +
          (failed
            ? '<span class="gm-pending-err-tag">失败</span>'
            : '') +
          '<button type="button" class="gm-pending-remove" ' + removeAttr + ' aria-label="' + Core.escapeHtml(removeLabel) + '">' +
            Core.iconSvg('x') +
          '</button>' +
        '</div>'
      );
    }

    // 视频：首帧缩略图 + 左下角时长小标
    if (info.category === 'video') {
      var videoThumb = Core.sanitizeLocalObjectUrl(item.thumbDataUrl || '');
      return (
        '<div class="gm-pending-card gm-pending-card--video' + (failed ? ' is-failed' : '') + '"' +
          ' data-pending-kind="video" title="' + Core.escapeHtml(titleAttr) + '">' +
          (videoThumb
            ? '<img class="gm-pending-thumb" src="' + Core.escapeHtml(videoThumb) + '" alt="' + Core.escapeHtml(name) + '">'
            : '<div class="gm-pending-thumb-ph">' + Core.iconSvg('film') + '</div>') +
          '<span class="gm-pending-badge">' +
            Core.iconSvg('film') +
            '<span>' + Core.escapeHtml(durationText || sizeText) + '</span>' +
          '</span>' +
          (isUpload && !failed
            ? '<div class="gm-pending-progress"><div class="gm-pending-progress-fill" style="width:' + (reading ? 18 : pct) + '%"></div></div>'
            : '') +
          (failed
            ? '<span class="gm-pending-err-tag">失败</span>'
            : '') +
          '<button type="button" class="gm-pending-remove" ' + removeAttr + ' aria-label="' + Core.escapeHtml(removeLabel) + '">' +
            Core.iconSvg('x') +
          '</button>' +
        '</div>'
      );
    }

    // 压缩包 / 文档 / 音频 / 通用文件：紧凑文件预览卡
    var metaText = failed
      ? ('失败：' + (item.error || '未知错误'))
      : (reading
        ? '校验中…'
        : (isUpload ? ('上传 ' + pct + '%') : sizeText));
    return (
      '<div class="gm-pending-card gm-pending-card--file gm-pending-card--' + Core.escapeHtml(info.category) +
        (failed ? ' is-failed' : '') + '" data-pending-kind="' + Core.escapeHtml(info.category) + '"' +
        ' title="' + Core.escapeHtml(titleAttr) + '">' +
        '<div class="gm-pending-file-icon" aria-hidden="true">' + Core.iconSvg(info.icon) + '</div>' +
        '<div class="gm-pending-file-meta">' +
          '<span class="gm-pending-file-name">' + Core.escapeHtml(name) + '</span>' +
          '<span class="gm-pending-file-sub">' + Core.escapeHtml(metaText) + '</span>' +
        '</div>' +
        (isUpload && !failed
          ? '<div class="gm-pending-progress"><div class="gm-pending-progress-fill" style="width:' + (reading ? 18 : pct) + '%"></div></div>'
          : '') +
        '<button type="button" class="gm-pending-remove" ' + removeAttr + ' aria-label="' + Core.escapeHtml(removeLabel) + '">' +
          Core.iconSvg('x') +
        '</button>' +
      '</div>'
    );
  };

  Core.renderAttachmentBar = function renderAttachmentBar() {
    var bar = Core.el('chat-attachment-bar');
    if (!bar) { return; }
    Core.syncSendButtonState();
    if (!state.pendingAttachments.length && !state.uploads.length) {
      bar.hidden = true;
      bar.innerHTML = '';
      return;
    }
    bar.hidden = false;
    var parts = [];
    state.pendingAttachments.forEach(function (ref, index) {
      parts.push(Core.renderPendingCard(ref, { isUpload: false, index: index }));
    });
    state.uploads.forEach(function (task) {
      parts.push(Core.renderPendingCard(task, { isUpload: true }));
    });
    bar.innerHTML = parts.join('');
  };

  Core.randomHex32 = function randomHex32() {
    var bytes = new Uint8Array(16);
    var cryptoObj = (typeof window !== 'undefined' && window.crypto) ? window.crypto : null;
    if (cryptoObj && typeof cryptoObj.getRandomValues === 'function') {
      cryptoObj.getRandomValues(bytes);
    } else {
      for (var i = 0; i < 16; i += 1) { bytes[i] = Math.floor(Math.random() * 256); }
    }
    var hex = '';
    for (var j = 0; j < 16; j += 1) {
      hex += (bytes[j] < 16 ? '0' : '') + bytes[j].toString(16);
    }
    return hex;
  };

  Core.bytesToBase64 = function bytesToBase64(bytes) {
    var binary = '';
    var chunk = 0x8000;
    for (var i = 0; i < bytes.length; i += chunk) {
      binary += String.fromCharCode.apply(null, bytes.subarray(i, Math.min(i + chunk, bytes.length)));
    }
    return btoa(binary);
  };

  Core.digestSha256Hex = function digestSha256Hex(buffer) {
    var cryptoObj = (typeof window !== 'undefined' && window.crypto) ? window.crypto : null;
    if (!cryptoObj || !cryptoObj.subtle || typeof cryptoObj.subtle.digest !== 'function') {
      return Promise.reject(new Error('当前环境不支持本地 SHA-256 校验，无法上传附件'));
    }
    return cryptoObj.subtle.digest('SHA-256', buffer).then(function (hash) {
      var bytes = new Uint8Array(hash);
      var hex = '';
      for (var i = 0; i < bytes.length; i += 1) {
        hex += (bytes[i] < 16 ? '0' : '') + bytes[i].toString(16);
      }
      return hex;
    });
  };

  Core.readFileBuffer = function readFileBuffer(file) {
    if (file && typeof file.arrayBuffer === 'function') {
      return file.arrayBuffer();
    }
    return new Promise(function (resolve, reject) {
      var reader = new FileReader();
      reader.onload = function () { resolve(reader.result); };
      reader.onerror = function () { reject(reader.error || new Error('读取文件失败')); };
      reader.readAsArrayBuffer(file);
    });
  };

  Core.stopAllFetchTimers = function stopAllFetchTimers() {
    R.fetchEpoch += 1;
    Object.keys(state.fetchTimers).forEach(function (sha) {
      clearTimeout(state.fetchTimers[sha]);
      delete state.fetchTimers[sha];
    });
  };

  Core.resumeAttachmentPolls = function resumeAttachmentPolls() {
    if (!state.visible || state.disposed || !state.spaceId) { return; }
    Core.seedAttachmentStates();
    Object.keys(state.attachmentStates).forEach(function (sha) {
      var entry = state.attachmentStates[sha];
      if (entry && entry.state === 'fetching') { Core.startAttachmentPoll(sha); }
    });
  };

  Core.abortServerUpload = function abortServerUpload(task) {
    if (!task || !task.upload_id || task.serverAborted) { return; }
    task.serverAborted = true;
    var sid = task.spaceId || state.spaceId;
    if (!sid) { return; }
    Core.call('chat_abort_attachment_upload', {
      space_id: sid,
      upload_id: task.upload_id
    }).catch(function () {});
  };

  Core.startAttachmentPoll = function startAttachmentPoll(sha) {
    if (state.fetchTimers[sha] || state.disposed || !state.visible || !state.spaceId) { return; }
    var sid = state.spaceId;
    var epoch = R.fetchEpoch;
    var isActive = function () {
      return !state.disposed && state.visible && state.spaceId === sid && R.fetchEpoch === epoch;
    };
    function tick() {
      if (!isActive()) { delete state.fetchTimers[sha]; return; }
      Core.call('get_chat_attachment_status', { space_id: sid, sha256: sha }).then(function (res) {
        if (!isActive()) { delete state.fetchTimers[sha]; return; }
        if (!res || res.success === false) {
          state.attachmentStates[sha] = {
            state: 'failed',
            bytes_done: 0,
            total_bytes: 0,
            error: Core.errorText(res, '查询附件拉取状态失败')
          };
          delete state.fetchTimers[sha];
          Core.refreshAttachmentView(sha);
          return;
        }
        Core.updateAttachmentFromApi(sha, res);
        Core.refreshAttachmentView(sha);
        if (res.state === 'fetching') {
          state.fetchTimers[sha] = setTimeout(tick, 600);
        } else {
          delete state.fetchTimers[sha];
          if (res.state === 'cached') { Core.toast('附件已拉取到本地缓存'); }
        }
      }).catch(function () {
        if (!isActive()) { delete state.fetchTimers[sha]; return; }
        state.fetchTimers[sha] = setTimeout(tick, 1500);
      });
    }
    state.fetchTimers[sha] = setTimeout(tick, 600);
  };

  Core.extractThumbUrlFromApi = function extractThumbUrlFromApi(res) {
    if (!res || res.success === false) { return ''; }
    if (res.data_url) {
      var safeData = Core.sanitizePreviewUrl(String(res.data_url));
      if (safeData) { return safeData; }
    }
    if (res.url) {
      var safeUrl = Core.sanitizePreviewUrl(String(res.url));
      if (safeUrl) { return safeUrl; }
    }
    var b64 = String(res.thumb_b64 || res.data_b64 || '').trim();
    var mime = String(res.thumb_mime || res.mime || 'image/webp').toLowerCase().trim();
    if (!b64 || !Core.isImagePreviewMime(mime)) { return ''; }
    return Core.sanitizePreviewUrl('data:' + mime + ';base64,' + b64.replace(/\s+/g, ''));
  };

  Core.requestAttachmentThumb = function requestAttachmentThumb(sha) {
    var target = String(sha || '');
    if (!state.spaceId || !target || state.thumbRequested[target] || state.thumbUrls[target]) { return; }
    state.thumbRequested[target] = true;
    var sid = state.spaceId;
    Core.call('get_chat_attachment_thumb', { space_id: sid, sha256: target }).then(function (res) {
      if (state.disposed || state.spaceId !== sid) { return; }
      var url = Core.extractThumbUrlFromApi(res);
      if (!url) { return; }
      state.thumbUrls[target] = url;
      Core.refreshAttachmentView(target);
    }).catch(function () {
      /* 缩略图拉取失败时保留优雅占位，不阻断交互 */
    });
  };

  Core.scheduleMediaTasks = function scheduleMediaTasks() {
    if (!state.spaceId || state.disposed) { return; }
    state.messages.forEach(function (msg) {
      if (!msg || !Array.isArray(msg.attachments)) { return; }
      msg.attachments.forEach(function (att) {
        if (!att || !att.sha256) { return; }
        var sha = String(att.sha256);
        var info = Core.classifyAttachment(att);
        var entry = Core.attachmentStateOf(msg, att, state.attachmentStates);
        var code = entry && entry.state ? String(entry.state) : 'remote_only';
        if (info.tier === 1 && code === 'remote_only' && !state.autoFetchedShas[sha]) {
          state.autoFetchedShas[sha] = true;
          Core.fetchAttachment(sha, { silent: true });
        } else if (info.tier === 2 && att.has_thumb && !state.thumbUrls[sha] && !state.thumbRequested[sha]) {
          Core.requestAttachmentThumb(sha);
        }
      });
    });
  };

  Core.updateAttachmentFromApi = function updateAttachmentFromApi(sha, res) {
    var prev = state.attachmentStates[sha] || {};
    var safeImgUrl = Core.sanitizePreviewUrl(res.url || '');
    var safeVidUrl = Core.sanitizeMediaUrl(res.url || '');
    var safeThumb = Core.sanitizePreviewUrl(res.thumb_url || '');
    if (!safeThumb && res.thumb_b64) {
      safeThumb = Core.extractThumbUrlFromApi(res);
    }
    if (safeThumb && !state.thumbUrls[sha]) {
      state.thumbUrls[sha] = safeThumb;
    }
    state.attachmentStates[sha] = {
      state: String(res.state || 'fetching'),
      bytes_done: Number(res.bytes_done || 0),
      total_bytes: Number(res.total_bytes || prev.total_bytes || 0),
      url: safeImgUrl || safeVidUrl || '',
      thumb_url: safeThumb || state.thumbUrls[sha] || '',
      error: res.error ? String(res.error) : ''
    };
  };

  Core.fetchAttachment = function fetchAttachment(sha, options) {
    var target = String(sha || '');
    var opts = options || {};
    if (!state.spaceId || !target) { return; }
    var sid = state.spaceId;
    var att = Core.findAttachmentMeta(target);
    state.attachmentStates[target] = {
      state: 'fetching',
      bytes_done: 0,
      total_bytes: Number(att && att.size ? att.size : 0),
      url: '',
      thumb_url: state.thumbUrls[target] || '',
      error: ''
    };
    if (!opts.silent) { Core.refreshAttachmentView(target); }
    Core.call('fetch_chat_attachment', { space_id: sid, sha256: target }).then(function (res) {
      if (state.disposed || state.spaceId !== sid) { return; }
      if (!res || res.success === false) {
        state.attachmentStates[target] = {
          state: 'failed',
          bytes_done: 0,
          total_bytes: Number(att && att.size ? att.size : 0),
          url: '',
          thumb_url: state.thumbUrls[target] || '',
          error: Core.errorText(res, '下载附件失败')
        };
        Core.refreshAttachmentView(target);
        return;
      }
      Core.updateAttachmentFromApi(target, res);
      Core.refreshAttachmentView(target);
      if (res.state === 'fetching') { Core.startAttachmentPoll(target); }
    }).catch(function (err) {
      if (state.disposed || state.spaceId !== sid) { return; }
      state.attachmentStates[target] = {
        state: 'failed',
        bytes_done: 0,
        total_bytes: Number(att && att.size ? att.size : 0),
        url: '',
        thumb_url: state.thumbUrls[target] || '',
        error: String(err && err.message ? err.message : err)
      };
      Core.refreshAttachmentView(target);
    });
  };

  Core.saveAttachment = function saveAttachment(sha) {
    var target = String(sha || '');
    if (!state.spaceId || !target) { return; }
    var sid = state.spaceId;
    Core.call('save_chat_attachment', {
      space_id: sid,
      sha256: target,
      overwrite: false
    }).then(function (res) {
      if (state.disposed || state.spaceId !== sid) { return; }
      if (!res || res.success === false) {
        Core.showError(Core.errorText(res, '保存附件失败'));
        return;
      }
      state.savedPaths[target] = String(res.local_path || '');
      Core.refreshAttachmentView(target);
      Core.toast('已保存附件：' + (res.local_path || target.slice(0, 8)));
    }).catch(function (err) {
      if (state.disposed || state.spaceId !== sid) { return; }
      Core.showError('保存附件失败：' + String(err && err.message ? err.message : err));
    });
  };

  function uploadTaskActive(task) {
    return Boolean(
      task && !task.aborted && !state.disposed &&
      task.spaceId && state.spaceId === task.spaceId
    );
  }

  Core.appendNextChunk = function appendNextChunk(task, buffer, offset, chunkSize) {
    if (!uploadTaskActive(task)) {
      return Promise.reject({ code: 'aborted', error: '已取消' });
    }
    if (offset >= buffer.byteLength) {
      return Core.call('chat_finish_attachment_upload', {
        space_id: task.spaceId,
        upload_id: task.upload_id
      });
    }
    var end = Math.min(offset + chunkSize, buffer.byteLength);
    var slice = new Uint8Array(buffer, offset, end - offset);
    return Core.call('chat_append_attachment_chunk', {
      space_id: task.spaceId,
      upload_id: task.upload_id,
      offset: offset,
      data_b64: Core.bytesToBase64(slice)
    }).then(function (res) {
      if (!uploadTaskActive(task)) {
        throw { code: 'aborted', error: '已取消' };
      }
      if (!res || res.success === false) { throw res; }
      task.progress = end;
      Core.renderAttachmentBar();
      return Core.appendNextChunk(task, buffer, end, chunkSize);
    });
  };

  Core.dataUrlByteSize = function dataUrlByteSize(dataUrl) {
    var idx = String(dataUrl || '').indexOf(',');
    if (idx < 0) { return Infinity; }
    var b64 = dataUrl.slice(idx + 1);
    var padding = b64.endsWith('==') ? 2 : (b64.endsWith('=') ? 1 : 0);
    return Math.floor(b64.length * 3 / 4) - padding;
  };

  Core.splitDataUrl = function splitDataUrl(dataUrl) {
    var match = /^data:(image\/(?:webp|jpeg));base64,([A-Za-z0-9+/=]+)$/i.exec(String(dataUrl || ''));
    if (!match) { return null; }
    return {
      thumb_mime: match[1].toLowerCase(),
      thumb_b64: match[2],
      data_url: dataUrl
    };
  };

  Core.encodeCanvasThumb = function encodeCanvasThumb(canvas) {
    var mimes = ['image/webp', 'image/jpeg'];
    var qualities = [0.78, 0.62, 0.46, 0.34, 0.24];
    for (var m = 0; m < mimes.length; m += 1) {
      var mime = mimes[m];
      for (var q = 0; q < qualities.length; q += 1) {
        try {
          var url = canvas.toDataURL(mime, qualities[q]);
          if (url && url.indexOf('data:' + mime + ';base64,') === 0 && Core.dataUrlByteSize(url) < Core.THUMB_MAX_BYTES) {
            return Core.splitDataUrl(url);
          }
        } catch (_e) { /* 该格式不可用时回退 */ }
      }
    }
    return null;
  };

  Core.drawScaledToCanvas = function drawScaledToCanvas(source, width, height) {
    var w = Number(width || 0);
    var h = Number(height || 0);
    if (w <= 0 || h <= 0 || typeof document === 'undefined') { return null; }
    var scale = Math.min(1, Core.THUMB_MAX_DIM / Math.max(w, h));
    var tw = Math.max(1, Math.round(w * scale));
    var th = Math.max(1, Math.round(h * scale));
    var canvas = document.createElement('canvas');
    canvas.width = tw;
    canvas.height = th;
    var ctx = canvas.getContext && canvas.getContext('2d');
    if (!ctx) { return null; }
    ctx.drawImage(source, 0, 0, tw, th);
    return canvas;
  };

  Core.generateImageThumb = function generateImageThumb(objectUrl) {
    return new Promise(function (resolve) {
      if (!objectUrl || typeof Image === 'undefined') { resolve(null); return; }
      var img = new Image();
      var done = false;
      var finish = function (val) {
        if (done) { return; }
        done = true;
        resolve(val);
      };
      var timer = setTimeout(function () { finish(null); }, Core.VIDEO_META_TIMEOUT_MS);
      img.onload = function () {
        clearTimeout(timer);
        try {
          var canvas = Core.drawScaledToCanvas(img, img.naturalWidth || img.width, img.naturalHeight || img.height);
          finish(canvas ? Core.encodeCanvasThumb(canvas) : null);
        } catch (_e) {
          finish(null);
        }
      };
      img.onerror = function () {
        clearTimeout(timer);
        finish(null);
      };
      img.src = objectUrl;
    });
  };

  Core.generateVideoThumbAndDuration = function generateVideoThumbAndDuration(objectUrl) {
    return new Promise(function (resolve) {
      if (!objectUrl || typeof document === 'undefined') { resolve(null); return; }
      var video = document.createElement('video');
      video.muted = true;
      video.playsInline = true;
      video.preload = 'metadata';
      var done = false;
      var durationMs = 0;
      var timer = null;
      var cleanup = function () {
        if (timer) { clearTimeout(timer); timer = null; }
        video.onloadedmetadata = null;
        video.onseeked = null;
        video.onerror = null;
        try {
          video.pause();
          video.removeAttribute('src');
          video.load();
        } catch (_e) { /* 忽略清理失败 */ }
      };
      var finish = function (result) {
        if (done) { return; }
        done = true;
        cleanup();
        resolve(result);
      };
      timer = setTimeout(function () {
        finish(durationMs > 0 ? { duration_ms: durationMs, thumb: null } : null);
      }, Core.VIDEO_META_TIMEOUT_MS);
      var capture = function () {
        var thumb = null;
        try {
          var canvas = Core.drawScaledToCanvas(video, video.videoWidth, video.videoHeight);
          if (canvas) { thumb = Core.encodeCanvasThumb(canvas); }
        } catch (_e) {
          thumb = null;
        }
        finish({ duration_ms: durationMs, thumb: thumb });
      };
      video.onloadedmetadata = function () {
        if (isFinite(video.duration) && video.duration > 0) {
          durationMs = Math.round(video.duration * 1000);
        }
        try {
          var targetSec = (isFinite(video.duration) && video.duration > 0.2)
            ? Math.min(0.1, video.duration / 2)
            : 0;
          video.currentTime = targetSec;
        } catch (_e) {
          capture();
        }
      };
      video.onseeked = capture;
      video.onerror = function () {
        finish(durationMs > 0 ? { duration_ms: durationMs, thumb: null } : null);
      };
      video.src = objectUrl;
    });
  };

  Core.extractUploadMetadata = function extractUploadMetadata(file, previewUrl) {
    var mime = String(file && file.type ? file.type : '').toLowerCase().split(';')[0].trim();
    var size = Number(file && file.size ? file.size : 0);
    if (Core.isVideoPreviewMime(mime) && previewUrl) {
      return Core.generateVideoThumbAndDuration(previewUrl);
    }
    if (Core.isImagePreviewMime(mime) && size > Core.TIER1_IMAGE_MAX_BYTES && previewUrl) {
      return Core.generateImageThumb(previewUrl).then(function (thumb) {
        return thumb ? { duration_ms: 0, thumb: thumb } : null;
      });
    }
    return Promise.resolve(null);
  };

  Core.startUpload = function startUpload(file) {
    if (!state.spaceId || !file) { return; }
    var uploadSpaceId = state.spaceId;
    if (state.pendingAttachments.length + state.uploads.length >= Core.MAX_ATTACHMENTS) {
      Core.showError('每条消息最多 4 个附件。');
      return;
    }
    if (!file.size) {
      Core.showError('不能上传空文件：' + (file.name || ''));
      return;
    }
    var mime = String(file.type || 'application/octet-stream');
    var previewUrl = '';
    if ((Core.isImagePreviewMime(mime) || Core.isVideoPreviewMime(mime)) &&
        typeof URL !== 'undefined' && typeof URL.createObjectURL === 'function') {
      try { previewUrl = URL.createObjectURL(file); } catch (_e) { previewUrl = ''; }
    }
    var task = {
      id: 'u' + Date.now() + Math.floor(Math.random() * 100000),
      spaceId: uploadSpaceId,
      file: file,
      name: String(file.name || '附件'),
      mime: mime,
      size: Number(file.size || 0),
      previewUrl: previewUrl,
      thumbDataUrl: '',
      thumbB64: '',
      thumbMime: '',
      durationMs: 0,
      sha256: '',
      upload_id: '',
      chunk_size: Core.DEFAULT_CHUNK_SIZE,
      progress: 0,
      total: Number(file.size || 0),
      state: 'reading',
      error: '',
      aborted: false,
      serverAborted: false
    };
    state.uploads.push(task);
    Core.renderAttachmentBar();
    var metaPromise = Core.extractUploadMetadata(file, previewUrl).then(function (meta) {
      if (!meta || task.aborted) { return meta; }
      if (meta.duration_ms > 0) { task.durationMs = meta.duration_ms; }
      if (meta.thumb) {
        task.thumbB64 = meta.thumb.thumb_b64;
        task.thumbMime = meta.thumb.thumb_mime;
        task.thumbDataUrl = meta.thumb.data_url;
      }
      Core.renderAttachmentBar();
      return meta;
    }).catch(function () { return null; });
    Promise.all([Core.readFileBuffer(file), metaPromise]).then(function (pair) {
      if (!uploadTaskActive(task)) {
        throw { code: 'aborted', error: '已取消' };
      }
      var buffer = pair[0];
      return Core.digestSha256Hex(buffer).then(function (sha) {
        if (!uploadTaskActive(task)) {
          throw { code: 'aborted', error: '已取消' };
        }
        task.sha256 = sha;
        var beginArgs = {
          space_id: uploadSpaceId,
          name: task.name,
          mime: task.mime,
          total_size: task.size,
          expected_sha256: sha
        };
        if (task.thumbB64 && task.thumbMime) {
          beginArgs.thumb_b64 = task.thumbB64;
          beginArgs.thumb_mime = task.thumbMime;
        }
        if (task.durationMs > 0) {
          beginArgs.duration_ms = task.durationMs;
        }
        return Core.call('chat_begin_attachment_upload', beginArgs).then(function (res) {
          if (!uploadTaskActive(task)) {
            if (res && res.upload_id) {
              task.upload_id = String(res.upload_id || '');
              Core.abortServerUpload(task);
            }
            throw { code: 'aborted', error: '已取消' };
          }
          if (!res || res.success === false) { throw res; }
          task.upload_id = String(res.upload_id || '');
          task.chunk_size = Number(res.chunk_size || Core.DEFAULT_CHUNK_SIZE);
          task.state = 'uploading';
          Core.renderAttachmentBar();
          return Core.appendNextChunk(task, buffer, 0, task.chunk_size);
        });
      });
    }).then(function (res) {
      if (!res || res.success === false) { throw res; }
      if (!uploadTaskActive(task)) {
        Core.abortServerUpload(task);
        throw { code: 'aborted', error: '已取消' };
      }
      var ref = res.attachment_ref || {};
      ref.upload_id = ref.upload_id || task.upload_id;
      ref.sha256 = ref.sha256 || task.sha256;
      ref.name = ref.name || task.name;
      ref.mime = ref.mime || task.mime;
      ref.size = ref.size || task.size;
      if (task.previewUrl) { ref.previewUrl = task.previewUrl; }
      if (task.thumbDataUrl) { ref.thumbDataUrl = task.thumbDataUrl; }
      if (task.durationMs > 0 && !ref.duration_ms) { ref.duration_ms = task.durationMs; }
      if (task.thumbB64 && ref.has_thumb === undefined) { ref.has_thumb = true; }
      if (!ref.kind) {
        ref.kind = Core.isImagePreviewMime(ref.mime)
          ? 'image'
          : (Core.isVideoPreviewMime(ref.mime) ? 'video' : 'file');
      }
      state.uploads = state.uploads.filter(function (item) { return item.id !== task.id; });
      state.pendingAttachments.push(ref);
      Core.renderAttachmentBar();
    }).catch(function (err) {
      if (task.aborted || (err && err.code === 'aborted') ||
          state.disposed || state.spaceId !== uploadSpaceId) {
        Core.abortServerUpload(task);
        Core.revokeItemUrls(task);
        state.uploads = state.uploads.filter(function (item) { return item.id !== task.id; });
        Core.renderAttachmentBar();
        return;
      }
      task.state = 'failed';
      task.error = Core.errorText(err, '附件上传失败');
      Core.abortServerUpload(task);
      Core.showError('附件上传失败：' + task.error);
      Core.renderAttachmentBar();
    });
  };

  Core.cancelUpload = function cancelUpload(taskId) {
    for (var i = 0; i < state.uploads.length; i += 1) {
      var task = state.uploads[i];
      if (task.id !== taskId) { continue; }
      task.aborted = true;
      Core.revokeItemUrls(task);
      state.uploads.splice(i, 1);
      Core.abortServerUpload(task);
      Core.renderAttachmentBar();
      return;
    }
  };

  Core.handleFiles = function handleFiles(fileList) {
    var files = Array.prototype.slice.call(fileList || []);
    files.forEach(function (file) { Core.startUpload(file); });
    ['chat-file-input', 'chat-media-input', 'chat-doc-input'].forEach(function (id) {
      var input = Core.el(id);
      if (input) { input.value = ''; }
    });
  };

  Core.findAttachmentMeta = function findAttachmentMeta(sha) {
    var target = String(sha || '');
    if (!target) { return null; }
    for (var i = 0; i < state.messages.length; i += 1) {
      var atts = state.messages[i] && state.messages[i].attachments;
      if (!Array.isArray(atts)) { continue; }
      for (var j = 0; j < atts.length; j += 1) {
        if (atts[j] && String(atts[j].sha256 || '') === target) {
          return atts[j];
        }
      }
    }
    return null;
  };

  Core.findAttachmentAndState = function findAttachmentAndState(sha) {
    var target = String(sha || '');
    if (!target) { return null; }
    for (var i = 0; i < state.messages.length; i += 1) {
      var msg = state.messages[i];
      var atts = msg && msg.attachments;
      if (!Array.isArray(atts)) { continue; }
      for (var j = 0; j < atts.length; j += 1) {
        if (atts[j] && String(atts[j].sha256 || '') === target) {
          return {
            message: msg,
            attachment: atts[j],
            entry: Core.attachmentStateOf(msg, atts[j], state.attachmentStates)
          };
        }
      }
    }
    return null;
  };
})();
