/**
 * group-mesh v3「文字频道」分片：签名安全文字消息、回复引用、四步附件上传、
 * 后台附件拉取状态、内联栅格图片预览、频道管理与归档、未读同步与缺口/冲突提示。
 *
 * 装载期只在 window 上注册 GroupMeshChat，不直接访问 DOM；由 js/app.js 在
 * DOMContentLoaded 时注入依赖并驱动当前空间上下文切换。
 *
 * 安全边界：
 *   - 所有消息正文、频道名/主题、附件文件名与 MOTD 等外部字符串一律转义后渲染，
 *     不把任何远端文本当 HTML 插入；
 *   - 正文中的链接只允许 http: / https:，javascript: / data: 等协议原样作为纯文本；
 *   - 内联图片预览只接受 image/png、image/jpeg、image/webp、image/gif 且仅在
 *     附件已完成缓存（cached）时按受控 URL 渲染。
 */
(function () {
  'use strict';

  var IMAGE_MIME_WHITELIST = {
    'image/png': true,
    'image/jpeg': true,
    'image/webp': true,
    'image/gif': true
  };
  var VIDEO_MIME_WHITELIST = {
    'video/mp4': true,
    'video/webm': true
  };
  var ARCHIVE_EXTS = {
    '.zip': true, '.7z': true, '.rar': true, '.tar': true, '.gz': true,
    '.bz2': true, '.xz': true, '.tgz': true, '.tbz2': true, '.txz': true
  };
  var DOC_EXTS = {
    '.pdf': true, '.doc': true, '.docx': true, '.xls': true, '.xlsx': true,
    '.ppt': true, '.pptx': true, '.md': true, '.txt': true, '.csv': true,
    '.json': true, '.rtf': true, '.odt': true
  };
  var AUDIO_EXTS = {
    '.mp3': true, '.wav': true, '.flac': true, '.ogg': true, '.m4a': true,
    '.opus': true, '.aac': true, '.wma': true
  };
  var TIER1_IMAGE_MAX_BYTES = 10 * 1024 * 1024;
  var THUMB_MAX_DIM = 320;
  var THUMB_MAX_BYTES = 24 * 1024;
  var VIDEO_META_TIMEOUT_MS = 6000;
  var MAX_ATTACHMENTS = 4;
  var MAX_BODY_CHARS = 4000;
  var MAX_BODY_BYTES = 16384;
  var DEFAULT_CHUNK_SIZE = 262144;
  var GROUP_WINDOW_SECONDS = 300;
  var QUICK_REACTIONS = [
    [0x1F44D], [0x2764, 0xFE0F], [0x1F602], [0x1F525], [0x1F440]
  ].map(function (cps) { return String.fromCodePoint.apply(null, cps); });
  var EMOJI_PALETTE = [
    [0x1F44D], [0x2764, 0xFE0F], [0x1F602], [0x1F525], [0x1F440], [0x1F389],
    [0x1F44F], [0x1F62E], [0x1F622], [0x1F914], [0x1F4AF], [0x2705],
    [0x2728], [0x1F64F], [0x1F923], [0x1F973], [0x1F60E], [0x1F91D],
    [0x1F64C], [0x1F480], [0x1FAE1], [0x1F3AE], [0x26A1], [0x1F319]
  ].map(function (cps) { return String.fromCodePoint.apply(null, cps); });

  var deps = null;
  var bound = false;
  var emojiPopoverMsgId = '';
  var emojiPopoverMode = 'react';
  var dragCounter = 0;
  var lightboxSha = '';
  var state = {
    spaceId: '',
    channels: [],
    channelsLoaded: false,
    channelsUnsupported: false,
    canManage: false,
    activeChannelId: '',
    messages: [],
    hasMore: false,
    nextCursor: null,
    loadedKey: '',
    loading: false,
    sending: false,
    replyTo: '',
    inputNonce: '',
    inputNonceKey: '',
    pendingAttachments: [],
    uploads: [],
    attachmentStates: {},
    thumbUrls: {},
    thumbRequested: {},
    autoFetchedShas: {},
    savedPaths: {},
    fetchTimers: {},
    noticeItems: [],
    equivocations: [],
    visible: true,
    disposed: false,
    isComposing: false,
    lastMarkedArrival: {},
    channelsSeq: 0,
    messagesSeq: 0,
    channelModalMode: 'create',
    channelModalChannelId: ''
  };

  // ── 纯渲染辅助（不依赖 DOM，供浏览器与无头门禁直接调用）──────────────

  function escapeHtml(text) {
    return String(text === null || text === undefined ? '' : text)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  function sanitizeUrl(raw) {
    if (typeof raw !== 'string') { return ''; }
    var value = raw.trim();
    if (!/^https?:\/\//i.test(value)) { return ''; }
    if (/[\u0000-\u001f\u007f]/.test(value)) { return ''; }
    return value;
  }

  function iconSvg(name, extraClass) {
    var clean = String(name || '').replace(/^icon:/, '');
    if (!clean) { return ''; }
    var cls = extraClass ? ('obx-icon ' + escapeHtml(extraClass)) : 'obx-icon';
    return '<svg class="' + cls + '" aria-hidden="true"><use href="#' + escapeHtml(clean) + '"></use></svg>';
  }

  function sanitizePreviewUrl(raw) {
    if (typeof raw !== 'string') { return ''; }
    var value = raw.trim();
    if (!value) { return ''; }
    if (/[\u0000-\u001f\u007f]/.test(value)) { return ''; }
    if (/^data:image\/(png|jpeg|webp|gif);base64,[A-Za-z0-9+/=]+$/i.test(value)) {
      return value;
    }
    if (value.charAt(0) === '/') {
      return value.charAt(1) === '/' ? '' : value;
    }
    if (/^https?:\/\//i.test(value)) { return value; }
    return '';
  }

  function sanitizeMediaUrl(raw) {
    if (typeof raw !== 'string') { return ''; }
    var value = raw.trim();
    if (!value) { return ''; }
    if (/[\u0000-\u001f\u007f]/.test(value)) { return ''; }
    if (/^data:video\/(mp4|webm);base64,[A-Za-z0-9+/=]+$/i.test(value)) {
      return value;
    }
    if (value.charAt(0) === '/') {
      return value.charAt(1) === '/' ? '' : value;
    }
    if (/^https?:\/\//i.test(value)) { return value; }
    return '';
  }

  function sanitizeLocalObjectUrl(raw) {
    if (typeof raw !== 'string') { return ''; }
    var value = raw.trim();
    if (!value || /[\u0000-\u001f\u007f]/.test(value)) { return ''; }
    if (/^blob:/i.test(value)) { return value; }
    return sanitizePreviewUrl(value);
  }

  function sanitizeColor(raw) {
    var val = String(raw || '').trim();
    return /^#[0-9a-fA-F]{3,8}$/.test(val) ? val : '';
  }

  function formatDateDivider(unixSec) {
    if (!unixSec) { return ''; }
    var d = new Date(Number(unixSec) * 1000);
    if (isNaN(d.getTime())) { return ''; }
    return d.getFullYear() + '年' + (d.getMonth() + 1) + '月' + d.getDate() + '日';
  }

  function formatClockTime(unixSec) {
    if (!unixSec) { return ''; }
    var d = new Date(Number(unixSec) * 1000);
    if (isNaN(d.getTime())) { return ''; }
    return pad2(d.getHours()) + ':' + pad2(d.getMinutes());
  }

  function dayKey(unixSec) {
    if (!unixSec) { return ''; }
    var d = new Date(Number(unixSec) * 1000);
    if (isNaN(d.getTime())) { return ''; }
    return d.getFullYear() + '-' + pad2(d.getMonth() + 1) + '-' + pad2(d.getDate());
  }

  function normalizeReactions(raw, myAccount) {
    var out = [];
    if (!raw) { return out; }
    if (Array.isArray(raw)) {
      raw.forEach(function (item) {
        if (!item || typeof item !== 'object') { return; }
        var emoji = String(item.emoji || '').trim();
        var count = Number(item.count || 0);
        if (!emoji || count <= 0) { return; }
        var me = Boolean(item.reacted_by_me);
        if (!me && myAccount && Array.isArray(item.accounts)) {
          me = item.accounts.indexOf(myAccount) >= 0;
        }
        out.push({ emoji: emoji, count: count, reacted_by_me: me });
      });
      return out;
    }
    if (typeof raw === 'object') {
      Object.keys(raw).forEach(function (emoji) {
        var entry = raw[emoji];
        if (!emoji) { return; }
        if (Array.isArray(entry)) {
          if (!entry.length) { return; }
          out.push({
            emoji: emoji,
            count: entry.length,
            reacted_by_me: Boolean(myAccount && entry.indexOf(myAccount) >= 0)
          });
        } else if (entry && typeof entry === 'object') {
          var count = Number(entry.count || 0);
          if (count <= 0) { return; }
          out.push({
            emoji: emoji,
            count: count,
            reacted_by_me: Boolean(entry.reacted_by_me)
          });
        } else if (typeof entry === 'number' && entry > 0) {
          out.push({ emoji: emoji, count: entry, reacted_by_me: false });
        }
      });
    }
    return out;
  }

  function renderReactionsBar(msgId, reactions) {
    if (!reactions || !reactions.length) { return ''; }
    var pills = reactions.map(function (r) {
      var cls = 'gm-reaction-pill' + (r.reacted_by_me ? ' is-active' : '');
      return '<button type="button" class="' + cls + '"' +
        ' data-chat-react="' + escapeHtml(r.emoji) + '"' +
        ' data-chat-react-msg="' + escapeHtml(msgId) + '"' +
        ' aria-pressed="' + (r.reacted_by_me ? 'true' : 'false') + '">' +
        '<span class="gm-reaction-emoji">' + escapeHtml(r.emoji) + '</span>' +
        '<span class="gm-reaction-count">' + escapeHtml(String(r.count)) + '</span>' +
      '</button>';
    }).join('');
    return '<div class="gm-chat-reactions">' + pills +
      '<button type="button" class="gm-reaction-pill gm-reaction-add"' +
        ' data-chat-emoji-menu="' + escapeHtml(msgId) + '"' +
        ' title="添加表情回应" aria-label="添加表情回应">+</button>' +
    '</div>';
  }

  function renderQuickActionsBar(msgId, hasBody) {
    var reacts = QUICK_REACTIONS.map(function (emoji) {
      return '<button type="button" class="gm-chat-quick-emoji"' +
        ' data-chat-react="' + escapeHtml(emoji) + '"' +
        ' data-chat-react-msg="' + escapeHtml(msgId) + '"' +
        ' title="回应 ' + escapeHtml(emoji) + '" aria-label="回应 ' + escapeHtml(emoji) + '">' +
        escapeHtml(emoji) +
      '</button>';
    }).join('');
    return '<div class="gm-chat-msg-actions">' +
      reacts +
      '<button type="button" class="gm-chat-action-btn" data-chat-emoji-menu="' + escapeHtml(msgId) +
        '" title="更多表情" aria-label="更多表情">+表情</button>' +
      '<span class="gm-chat-action-sep" aria-hidden="true"></span>' +
      '<button type="button" class="gm-chat-action-btn" data-chat-reply="' + escapeHtml(msgId) +
        '" title="回复" aria-label="回复">回复</button>' +
      (hasBody
        ? '<button type="button" class="gm-chat-action-btn" data-chat-copy-msg="' + escapeHtml(msgId) +
            '" title="复制消息" aria-label="复制消息">复制</button>'
        : '') +
    '</div>';
  }

  function renderEscapedTextWithLinks(text) {
    var source = String(text === null || text === undefined ? '' : text);
    var out = '';
    var last = 0;
    var re = /https?:\/\/[^\s<>"']+/gi;
    var match;
    while ((match = re.exec(source)) !== null) {
      out += escapeHtml(source.slice(last, match.index));
      var url = match[0];
      var trailing = '';
      while (/[.,;:!?)\]}]+$/.test(url)) {
        trailing = url.slice(-1) + trailing;
        url = url.slice(0, -1);
      }
      var safe = sanitizeUrl(url);
      if (safe) {
        out += '<a class="gm-chat-link" href="' + escapeHtml(safe) +
          '" target="_blank" rel="noopener noreferrer">' + escapeHtml(url) + '</a>';
      } else {
        out += escapeHtml(url);
      }
      out += escapeHtml(trailing);
      last = match.index + match[0].length;
    }
    out += escapeHtml(source.slice(last));
    return out;
  }

  function renderPlainSegment(text) {
    if (!text) { return ''; }
    return renderEscapedTextWithLinks(text).replace(/\r\n|\r|\n/g, '<br>');
  }

  /**
   * 渲染消息正文为安全 HTML：所有字符先转义，只有显式 http/https 链接变成 <a>；
   * ``` 代码块只按纯文本放进 <pre>，不解析其中的任何标记。
   */
  function renderMessageBody(text) {
    var raw = String(text === null || text === undefined ? '' : text);
    var out = '';
    var last = 0;
    var re = /```([\s\S]*?)```/g;
    var match;
    while ((match = re.exec(raw)) !== null) {
      out += renderPlainSegment(raw.slice(last, match.index));
      out += '<pre class="gm-chat-code">' + escapeHtml(match[1].replace(/^\r?\n/, '')) + '</pre>';
      last = match.index + match[0].length;
    }
    out += renderPlainSegment(raw.slice(last));
    return out;
  }

  function pad2(n) {
    return n < 10 ? ('0' + n) : String(n);
  }

  function fallbackFormatTime(unixSec) {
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

  function formatTime(unixSec) {
    if (deps && typeof deps.formatTime === 'function') {
      return deps.formatTime(unixSec);
    }
    return fallbackFormatTime(unixSec);
  }

  function formatSize(bytes) {
    if (deps && typeof deps.formatSize === 'function') {
      return deps.formatSize(bytes);
    }
    var value = Number(bytes);
    if (!isFinite(value) || value <= 0) { return '0 B'; }
    var units = ['B', 'KiB', 'MiB', 'GiB'];
    var index = 0;
    while (value >= 1024 && index < units.length - 1) {
      value /= 1024;
      index += 1;
    }
    return (index === 0 ? String(Math.round(value)) : value.toFixed(1)) + ' ' + units[index];
  }

  function shortKey(key) {
    var text = String(key || '');
    if (text.length <= 16) { return text; }
    return text.slice(0, 10) + '…' + text.slice(-6);
  }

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

  function isImagePreviewMime(mime) {
    return Object.prototype.hasOwnProperty.call(IMAGE_MIME_WHITELIST, String(mime || '').toLowerCase());
  }

  function isVideoPreviewMime(mime) {
    return Object.prototype.hasOwnProperty.call(VIDEO_MIME_WHITELIST, String(mime || '').toLowerCase());
  }

  function extractFileExt(name) {
    var base = String(name || '').trim().toLowerCase();
    var slash = Math.max(base.lastIndexOf('/'), base.lastIndexOf('\\'));
    if (slash >= 0) { base = base.slice(slash + 1); }
    var dot = base.lastIndexOf('.');
    if (dot <= 0 || dot === base.length - 1) { return ''; }
    return base.slice(dot);
  }

  function formatDuration(ms) {
    var value = Number(ms);
    if (!isFinite(value) || value <= 0) { return ''; }
    var totalSec = Math.max(1, Math.round(value / 1000));
    var hours = Math.floor(totalSec / 3600);
    var mins = Math.floor((totalSec % 3600) / 60);
    var secs = totalSec % 60;
    if (hours > 0) {
      return hours + ':' + pad2(mins) + ':' + pad2(secs);
    }
    return pad2(mins) + ':' + pad2(secs);
  }

  function classifyAttachment(att) {
    var mime = String(att && att.mime ? att.mime : '').toLowerCase().split(';')[0].trim();
    var name = String(att && att.name ? att.name : '');
    var ext = extractFileExt(name);
    var size = Number(att && att.size ? att.size : 0);
    if (isImagePreviewMime(mime)) {
      if (size > TIER1_IMAGE_MAX_BYTES) {
        return { tier: 2, category: 'large-image', ext: ext, icon: 'images', badge: '大图' };
      }
      return { tier: 1, category: 'image', ext: ext, icon: 'images', badge: '' };
    }
    if (isVideoPreviewMime(mime)) {
      return { tier: 2, category: 'video', ext: ext, icon: 'film', badge: '视频' };
    }
    if (ARCHIVE_EXTS[ext] || /(zip|x-rar|x-7z|x-tar|gzip|x-bzip|x-xz|compressed)/.test(mime)) {
      return { tier: 3, category: 'archive', ext: ext, icon: 'file-archive', badge: '压缩包' };
    }
    if (AUDIO_EXTS[ext] || /^audio\//.test(mime)) {
      return { tier: 3, category: 'audio', ext: ext, icon: 'music', badge: '音频' };
    }
    if (DOC_EXTS[ext] || (mime !== 'text/html' && /^text\//.test(mime)) || mime === 'application/pdf' || mime === 'application/json') {
      return { tier: 3, category: 'doc', ext: ext, icon: 'file-text', badge: ext ? ext.slice(1).toUpperCase() : '文档' };
    }
    return { tier: 3, category: 'file', ext: ext, icon: 'file', badge: ext ? ext.slice(1).toUpperCase() : '文件' };
  }

  function normalizeAttachmentStateEntry(entry) {
    if (!entry) { return { state: 'remote_only' }; }
    var out = typeof entry === 'string' ? { state: entry } : Object.assign({}, entry);
    if (out.state === 'pinned') { out.state = 'cached'; }
    if (out.state === 'missing') { out.state = 'remote_only'; }
    return out;
  }

  function attachmentStateOf(message, attachment, stateMap) {
    var sha = attachment && attachment.sha256 ? String(attachment.sha256) : '';
    if (sha && stateMap && stateMap[sha]) {
      return normalizeAttachmentStateEntry(stateMap[sha]);
    }
    var local = message && message.local;
    if (local && local.attachment_states && typeof local.attachment_states === 'object' && sha && local.attachment_states[sha]) {
      return normalizeAttachmentStateEntry(local.attachment_states[sha]);
    }
    if (local && local.attachment_state) {
      if (typeof local.attachment_state === 'string') {
        return normalizeAttachmentStateEntry({ state: local.attachment_state });
      }
      if (typeof local.attachment_state === 'object' && sha && local.attachment_state[sha]) {
        return normalizeAttachmentStateEntry(local.attachment_state[sha]);
      }
    }
    return { state: 'remote_only' };
  }

  function attachmentProgressPct(entry, fallbackTotal) {
    var done = Number(entry && entry.bytes_done ? entry.bytes_done : 0);
    var total = Number(entry && entry.total_bytes ? entry.total_bytes : fallbackTotal || 0);
    if (total <= 0) { return -1; }
    return Math.max(0, Math.min(100, Math.round(done * 100 / total)));
  }

  function attachmentStateLabel(entry, fallbackTotal) {
    var code = entry && entry.state ? String(entry.state) : 'remote_only';
    if (code === 'cached') { return '已缓存'; }
    if (code === 'fetching') {
      var pct = attachmentProgressPct(entry, fallbackTotal);
      if (pct >= 0) {
        return '已下载 ' + pct + '%';
      }
      return '下载中…';
    }
    if (code === 'failed') { return '下载失败'; }
    if (code === 'evicted') { return '缓存已清理'; }
    if (code === 'ready') { return '待发送'; }
    if (code === 'uploading') { return '上传中'; }
    return '未缓存';
  }

  function renderAttachmentHtml(message, attachment, options) {
    var opts = options || {};
    var sha = attachment && attachment.sha256 ? String(attachment.sha256) : '';
    var name = attachment && attachment.name ? String(attachment.name) : '附件';
    var size = Number(attachment && attachment.size ? attachment.size : 0);
    var sizeText = formatSize(size);
    var durationText = formatDuration(attachment && attachment.duration_ms);
    var info = classifyAttachment(attachment);
    var entry = attachmentStateOf(message, attachment, opts.stateMap);
    var code = entry && entry.state ? String(entry.state) : 'remote_only';
    var saved = sha && opts.savedPaths ? opts.savedPaths[sha] : '';
    var thumbUrl = (sha && opts.thumbMap && opts.thumbMap[sha])
      ? sanitizePreviewUrl(opts.thumbMap[sha])
      : sanitizePreviewUrl(entry && entry.thumb_url);
    var pct = attachmentProgressPct(entry, size);

    // Tier 1：小图片 / GIF（<= 10 MiB）
    if (info.tier === 1) {
      var inlineUrl = code === 'cached' ? sanitizePreviewUrl(entry && entry.url) : '';
      if (inlineUrl) {
        return (
          '<div class="gm-media-tier1" data-attachment-sha="' + escapeHtml(sha) + '" data-tier="1">' +
            '<button type="button" class="gm-media-img-btn" data-chat-lightbox="' + escapeHtml(sha) + '"' +
              ' title="查看大图：' + escapeHtml(name) + '">' +
              '<img class="gm-chat-preview gm-media-img" src="' + escapeHtml(inlineUrl) +
                '" alt="' + escapeHtml(name) + '" loading="lazy">' +
            '</button>' +
            (saved
              ? '<div class="gm-chat-saved-path">已保存到：<code>' + escapeHtml(saved) + '</code></div>'
              : '') +
          '</div>'
        );
      }
      if (code === 'failed') {
        return (
          '<div class="gm-media-tier1 gm-media-placeholder is-failed" data-attachment-sha="' + escapeHtml(sha) + '" data-tier="1">' +
            '<div class="gm-media-ph-icon">' + iconSvg('images') + '</div>' +
            '<div class="gm-media-ph-text">' +
              '<span class="gm-chat-attachment-name">' + escapeHtml(name) + '</span>' +
              '<span class="gm-chat-att-error">' + escapeHtml(String(entry.error || '图片加载失败')) + '</span>' +
            '</div>' +
            (sha
              ? '<button type="button" class="btn btn-sm" data-chat-fetch="' + escapeHtml(sha) + '">重试</button>'
              : '') +
          '</div>'
        );
      }
      return (
        '<div class="gm-media-tier1 gm-media-placeholder" data-attachment-sha="' + escapeHtml(sha) + '" data-tier="1">' +
          '<div class="gm-media-ph-icon">' + iconSvg('images') + '</div>' +
          '<div class="gm-media-ph-text">' +
            '<span class="gm-chat-attachment-name">' + escapeHtml(name) + '</span>' +
            '<span class="gm-hint-inline">' + escapeHtml(sizeText) + ' · ' +
              '<span class="gm-chat-att-state" data-state="' + escapeHtml(code) + '">' +
                escapeHtml(code === 'fetching' ? attachmentStateLabel(entry, size) : '正在加载图片…') +
              '</span></span>' +
          '</div>' +
          (code === 'fetching' && pct >= 0
            ? '<div class="gm-media-bar"><div class="gm-media-bar-fill" style="width:' + pct + '%"></div></div>'
            : '') +
        '</div>'
      );
    }

    // Tier 2：大图（> 10 MiB）与视频（mp4 / webm）
    if (info.tier === 2) {
      if (code === 'cached') {
        if (info.category === 'video') {
          var videoUrl = sanitizeMediaUrl(entry && entry.url);
          if (videoUrl) {
            return (
              '<div class="gm-media-tier2 is-cached" data-attachment-sha="' + escapeHtml(sha) + '" data-tier="2">' +
                '<div class="gm-media-video-wrap">' +
                  '<video class="gm-chat-video" controls playsinline preload="metadata"' +
                    ' src="' + escapeHtml(videoUrl) + '"' +
                    (thumbUrl ? (' poster="' + escapeHtml(thumbUrl) + '"') : '') + '></video>' +
                '</div>' +
                '<div class="gm-media-caption">' +
                  '<span class="gm-media-caption-name">' + escapeHtml(name) + '</span>' +
                  '<span class="gm-hint-inline">' +
                    (durationText ? (escapeHtml(durationText) + ' · ') : '') +
                    escapeHtml(sizeText) +
                  '</span>' +
                  (sha
                    ? '<button type="button" class="gm-media-save-btn" data-chat-save="' + escapeHtml(sha) + '">' +
                        iconSvg('download') + '<span>保存到本地</span></button>'
                    : '') +
                '</div>' +
                (saved ? '<div class="gm-chat-saved-path">已保存到：<code>' + escapeHtml(saved) + '</code></div>' : '') +
              '</div>'
            );
          }
        } else {
          var largeImgUrl = sanitizePreviewUrl(entry && entry.url);
          if (largeImgUrl) {
            return (
              '<div class="gm-media-tier2 is-cached" data-attachment-sha="' + escapeHtml(sha) + '" data-tier="2">' +
                '<button type="button" class="gm-media-img-btn" data-chat-lightbox="' + escapeHtml(sha) + '"' +
                  ' title="查看大图：' + escapeHtml(name) + '">' +
                  '<img class="gm-chat-preview gm-media-img" src="' + escapeHtml(largeImgUrl) +
                    '" alt="' + escapeHtml(name) + '" loading="lazy">' +
                '</button>' +
                '<div class="gm-media-caption">' +
                  '<span class="gm-media-caption-name">' + escapeHtml(name) + '</span>' +
                  '<span class="gm-hint-inline">' + escapeHtml(sizeText) + '</span>' +
                  (sha
                    ? '<button type="button" class="gm-media-save-btn" data-chat-save="' + escapeHtml(sha) + '">' +
                        iconSvg('download') + '<span>保存到本地</span></button>'
                    : '') +
                '</div>' +
                (saved ? '<div class="gm-chat-saved-path">已保存到：<code>' + escapeHtml(saved) + '</code></div>' : '') +
              '</div>'
            );
          }
        }
      }

      var isFetching = code === 'fetching';
      var isFailed = code === 'failed';
      var centerIcon = isFetching
        ? iconSvg('loader', 'gm-spin')
        : (info.category === 'video' ? iconSvg('play', 'gm-media-play-glyph') : iconSvg('download'));
      var topLine = isFetching
        ? (pct >= 0 ? ('已下载 ' + pct + '%') : '下载中…')
        : (durationText || info.badge);
      var subLine = isFailed ? '点击重试' : sizeText;
      var cardClasses = 'gm-media-card' +
        (isFetching ? ' is-fetching' : '') +
        (isFailed ? ' is-failed' : '') +
        (thumbUrl ? ' has-thumb' : '');

      return (
        '<div class="gm-media-tier2" data-attachment-sha="' + escapeHtml(sha) + '" data-tier="2">' +
          '<button type="button" class="' + cardClasses + '"' +
            (sha && !isFetching ? (' data-chat-fetch="' + escapeHtml(sha) + '"') : '') +
            (isFetching ? ' disabled' : '') +
            ' aria-label="' + escapeHtml((info.category === 'video' ? '下载视频：' : '下载大图：') + name + ' ' + sizeText) + '">' +
            (thumbUrl
              ? '<img class="gm-media-thumb-bg" src="' + escapeHtml(thumbUrl) + '" alt="" loading="lazy">'
              : '<span class="gm-media-thumb-fallback" aria-hidden="true">' + iconSvg(info.icon) + '</span>') +
            '<span class="gm-media-pill-tl">' +
              iconSvg(isFetching ? 'loader' : 'download', isFetching ? 'gm-spin' : '') +
              '<span class="gm-media-pill-lines">' +
                '<span class="gm-media-pill-top">' + escapeHtml(topLine) + '</span>' +
                '<span class="gm-media-pill-sub">' + escapeHtml(subLine) + '</span>' +
              '</span>' +
            '</span>' +
            '<span class="gm-media-center-btn">' + centerIcon + '</span>' +
            '<span class="gm-media-pill-bl">' +
              '<span class="gm-media-pill-name">' + escapeHtml(name) + '</span>' +
              (isFailed && entry.error
                ? '<span class="gm-media-pill-err">' + escapeHtml(String(entry.error)) + '</span>'
                : '') +
            '</span>' +
            (isFetching && pct >= 0
              ? '<span class="gm-media-bar"><span class="gm-media-bar-fill" style="width:' + pct + '%"></span></span>'
              : '') +
          '</button>' +
        '</div>'
      );
    }

    // Tier 3：压缩包 / 文档 / 音频 / 通用文件（含 SVG / HTML，绝不自动下载或内联渲染）
    var actionHtml = '';
    if (sha) {
      if (code === 'cached') {
        actionHtml = '<button type="button" class="btn btn-sm gm-file-action-btn" data-chat-save="' +
          escapeHtml(sha) + '">' + iconSvg('download') + '<span>保存到本地</span></button>';
      } else if (code === 'fetching') {
        actionHtml = '<span class="gm-file-pct-pill">' +
          escapeHtml(pct >= 0 ? (pct + '%') : '下载中…') + '</span>';
      } else if (code === 'failed') {
        actionHtml = '<button type="button" class="btn btn-sm gm-file-action-btn" data-chat-fetch="' +
          escapeHtml(sha) + '">重试</button>';
      } else {
        actionHtml = '<button type="button" class="btn btn-sm gm-file-action-btn" data-chat-fetch="' +
          escapeHtml(sha) + '">' + iconSvg('download') + '<span>下载</span></button>';
      }
    }

    return (
      '<div class="gm-chat-attachment gm-file-card gm-file-card--' + escapeHtml(info.category) + '"' +
        ' data-attachment-sha="' + escapeHtml(sha) + '" data-tier="3">' +
        '<div class="gm-file-card-main">' +
          '<div class="gm-file-card-icon" aria-hidden="true">' + iconSvg(info.icon) + '</div>' +
          '<div class="gm-file-card-body">' +
            '<div class="gm-file-card-name" title="' + escapeHtml(name) + '">' + escapeHtml(name) + '</div>' +
            '<div class="gm-file-card-meta">' +
              (info.badge ? '<span class="gm-file-badge">' + escapeHtml(info.badge) + '</span>' : '') +
              '<span>' + escapeHtml(sizeText) + '</span>' +
              '<span class="gm-chat-att-state" data-state="' + escapeHtml(code) + '">' +
                escapeHtml(attachmentStateLabel(entry, size)) +
              '</span>' +
            '</div>' +
          '</div>' +
          '<div class="gm-file-card-actions">' + actionHtml + '</div>' +
        '</div>' +
        (code === 'fetching' && pct >= 0
          ? '<div class="gm-file-progress"><div class="gm-file-progress-fill" style="width:' + pct + '%"></div></div>'
          : '') +
        (entry && entry.error
          ? '<div class="gm-chat-att-error">' + escapeHtml(String(entry.error)) + '</div>'
          : '') +
        (saved
          ? '<div class="gm-chat-saved-path">已保存到：<code>' + escapeHtml(saved) + '</code></div>'
          : '') +
      '</div>'
    );
  }

  /**
   * 渲染一条消息为安全 HTML。message 为后端 wire 字段（已验签）+ local；
   * options: { authorName, authorColor, avatarUrl, avatarSha, stateMap, savedPaths, replyText, replyAuthor, grouped, myAccount }。
   */
  function renderMessage(message, options) {
    var msg = message || {};
    var opts = options || {};
    var msgId = String(msg.msg_id || '');
    var body = String(msg.body === null || msg.body === undefined ? '' : msg.body);
    var authorAccount = String(msg.author_account || '');
    var authorName = opts.authorName
      ? String(opts.authorName)
      : shortKey(msg.author_device || authorAccount || '成员');
    var safeColor = sanitizeColor(opts.authorColor);
    var safeAvatar = sanitizePreviewUrl(opts.avatarUrl);
    var equivocation = Boolean(
      (msg.local && msg.local.equivocation) || msg.equivocation
    );
    var attachments = Array.isArray(msg.attachments) ? msg.attachments : [];
    var grouped = Boolean(opts.grouped && !msg.reply_to && !equivocation);
    var hue = avatarHue(authorAccount || msg.author_device || authorName);
    var reactions = normalizeReactions(
      msg.reactions || (msg.local && msg.local.reactions),
      opts.myAccount || ''
    );
    var authorAttr = authorAccount
      ? (' data-open-profile="' + escapeHtml(authorAccount) + '"')
      : '';
    var avatarInner = safeAvatar
      ? ('<img class="gm-chat-avatar-img" src="' + escapeHtml(safeAvatar) +
          '" alt=""' + (opts.avatarSha ? (' data-avatar-sha="' + escapeHtml(opts.avatarSha) + '"') : '') + '>')
      : escapeHtml(avatarInitial(authorName));
    var html = '';

    if (grouped) {
      html +=
        '<article class="gm-chat-msg gm-chat-msg--grouped" data-msg-id="' + escapeHtml(msgId) + '">' +
          '<span class="gm-chat-gutter-time" aria-hidden="true">' + escapeHtml(formatClockTime(msg.created_at)) + '</span>' +
          '<div class="gm-chat-msg-content">' +
            (body ? '<div class="gm-chat-msg-body">' + renderMessageBody(body) + '</div>' : '') +
            (attachments.length
              ? '<div class="gm-chat-attachments">' + attachments.map(function (att) {
                  return renderAttachmentHtml(msg, att, opts);
                }).join('') + '</div>'
              : '') +
            renderReactionsBar(msgId, reactions) +
          '</div>' +
          renderQuickActionsBar(msgId, Boolean(body.trim())) +
        '</article>';
      return html;
    }

    var replyBlock = '';
    if (msg.reply_to) {
      var replyAuthor = opts.replyAuthor ? String(opts.replyAuthor) : '';
      var replySnippet = opts.replyText ? String(opts.replyText).replace(/\s+/g, ' ').trim() : '';
      replyBlock =
        '<div class="gm-chat-reply-row">' +
          '<span class="gm-chat-reply-spine" aria-hidden="true"></span>' +
          '<button type="button" class="gm-chat-reply-ref" data-chat-jump="' + escapeHtml(String(msg.reply_to)) + '"' +
            ' title="跳转到原消息">' +
            (replyAuthor
              ? '<span class="gm-chat-reply-author">@' + escapeHtml(replyAuthor) + '</span>'
              : '<span class="gm-chat-reply-author gm-mono">' + escapeHtml(shortKey(msg.reply_to)) + '</span>') +
            (replySnippet
              ? '<span class="gm-chat-reply-snippet">' + escapeHtml(replySnippet) + '</span>'
              : '<span class="gm-chat-reply-snippet is-muted">查看原消息</span>') +
          '</button>' +
        '</div>';
    }

    var avatarHtml = authorAccount
      ? ('<button type="button" class="gm-chat-avatar gm-chat-avatar-btn" style="--gm-hue:' + hue + '"' +
          authorAttr + ' aria-label="查看 ' + escapeHtml(authorName) + ' 的资料">' + avatarInner + '</button>')
      : ('<div class="gm-chat-avatar" aria-hidden="true" style="--gm-hue:' + hue + '">' + avatarInner + '</div>');

    var authorHtml = authorAccount
      ? ('<button type="button" class="gm-chat-author gm-chat-author-btn"' +
          (safeColor ? (' style="color:' + escapeHtml(safeColor) + '"') : '') +
          authorAttr + '>' + escapeHtml(authorName) + '</button>')
      : ('<strong class="gm-chat-author"' +
          (safeColor ? (' style="color:' + escapeHtml(safeColor) + '"') : '') +
          '>' + escapeHtml(authorName) + '</strong>');

    html +=
      '<article class="gm-chat-msg' + (msg.reply_to ? ' gm-chat-msg--has-reply' : '') + '"' +
        ' data-msg-id="' + escapeHtml(msgId) + '">' +
        replyBlock +
        '<div class="gm-chat-msg-main">' +
          avatarHtml +
          '<div class="gm-chat-msg-content">' +
            '<header class="gm-chat-msg-head">' +
              authorHtml +
              '<span class="gm-chat-time">' + escapeHtml(formatTime(msg.created_at)) + '</span>' +
              (equivocation
                ? '<span class="gm-badge gm-badge-danger">消息记录存在冲突</span>'
                : '') +
            '</header>' +
            (body ? '<div class="gm-chat-msg-body">' + renderMessageBody(body) + '</div>' : '') +
            (attachments.length
              ? '<div class="gm-chat-attachments">' + attachments.map(function (att) {
                  return renderAttachmentHtml(msg, att, opts);
                }).join('') + '</div>'
              : '') +
            renderReactionsBar(msgId, reactions) +
          '</div>' +
        '</div>' +
        renderQuickActionsBar(msgId, Boolean(body.trim())) +
      '</article>';
    return html;
  }

  // ── DOM 与状态辅助 ────────────────────────────────────────────────────

  function el(id) {
    return document.getElementById(id);
  }

  function toast(message) {
    if (deps && typeof deps.toast === 'function') { deps.toast(message); }
  }

  function showError(message) {
    if (deps && typeof deps.showError === 'function') { deps.showError(message); }
  }

  function errorText(result, fallback) {
    var code = result && result.code ? String(result.code) : '';
    var map = {
      channel_archived: '该频道已归档，不能发送消息（历史仍可阅读）。',
      channel_limit: '频道数量已达上限。',
      rate_limited: '操作过于频繁，请稍后再试。',
      message_too_large: '消息内容过长，请精简后再试。',
      clock_skew: '本机时间与空间时间偏差过大，请校准系统时钟后重试。',
      nonce_conflict: '消息重试编号冲突，请重新发送。',
      chat_storage_full: '聊天存储空间已满，无法继续操作。',
      forbidden: '当前账号没有此操作的权限。',
      policy_permission_denied: '当前账号没有此操作的权限。',
      stale_head: '空间名单已更新，请重试。',
      space_conflicted: '空间名单正在分叉冲突，暂时不能写入。',
      unsupported: '当前版本尚未接入该功能。',
      invalid_offset: '上传分块顺序不正确，请重新上传。',
      upload_not_found: '上传任务已不存在，请重新选择附件。',
      blob_mismatch: '附件校验失败（内容与摘要不一致），请重新上传。',
      size_exceeded: '附件超过大小限制。',
      not_found: '未找到对应内容。',
      file_exists: '目标位置已有同名文件，请改名后重试。',
      bad_request: '请求参数不正确。',
      invalid_cursor: '分页游标无效，请刷新消息列表。'
    };
    if (code && map[code]) { return map[code]; }
    if (result && result.error) { return String(result.error); }
    return fallback || '操作失败';
  }

  function call(method, args) {
    if (!deps || typeof deps.call !== 'function') {
      return Promise.reject(new Error('Bridge 不可用'));
    }
    return deps.call(method, args || {});
  }

  function findChannel(channelId) {
    for (var i = 0; i < state.channels.length; i += 1) {
      if (state.channels[i].channel_id === channelId) { return state.channels[i]; }
    }
    return null;
  }

  function isUsableChannel(channelId) {
    var ch = findChannel(channelId);
    return Boolean(ch && !ch.archived);
  }

  function displayChannelName(channelId, rawName) {
    var cid = String(channelId || '');
    var name = String(rawName || '');
    if (cid === 'general' && (!name || name === 'general')) {
      return '综合';
    }
    return name || cid || '文字频道';
  }

  function normalizeChannel(raw) {
    var item = raw && typeof raw === 'object' ? raw : {};
    var cid = String(item.channel_id || '');
    return {
      channel_id: cid,
      kind: String(item.kind || 'text'),
      name: displayChannelName(cid, item.name),
      topic: String(item.topic || ''),
      archived: Boolean(item.archived),
      created_at: item.created_at || 0,
      unread_count: Number(item.unread_count || 0)
    };
  }

  function deriveCanManage() {
    var st = deps && typeof deps.getStatus === 'function' ? deps.getStatus() : null;
    var caps = (st && st.capabilities) || {};
    if (typeof caps.can_manage_channels === 'boolean') { return caps.can_manage_channels; }
    return Boolean(st && st.space && st.space.role === 'owner');
  }

  function baseHeadId() {
    if (deps && typeof deps.getBaseHeadId === 'function') {
      return String(deps.getBaseHeadId() || '');
    }
    return '';
  }

  function notifyChannelsChanged() {
    if (deps && typeof deps.onChannelsChanged === 'function') {
      deps.onChannelsChanged(state.channels.slice(), state.canManage);
    }
  }

  function renderHeader() {
    var nameEl = el('chat-channel-name');
    var topicEl = el('chat-channel-topic');
    var manageBtn = el('btn-chat-manage');
    var archivedBtn = el('btn-chat-archived');
    var input = el('chat-input');
    var sendBtn = el('btn-chat-send');
    var emojiBtn = el('btn-chat-emoji');
    var attachBtn = el('btn-chat-attach');
    var ch = findChannel(state.activeChannelId);
    var displayName = ch
      ? displayChannelName(ch.channel_id, ch.name)
      : displayChannelName(state.activeChannelId, '');
    var subtitle = ch && ch.topic
      ? ch.topic
      : '私密频道';
    if (nameEl) { nameEl.textContent = displayName; }
    if (topicEl) { topicEl.textContent = subtitle; }
    var archived = Boolean(ch && ch.archived);
    var archivedCount = state.channels.filter(function (item) { return item.archived; }).length;
    if (manageBtn) {
      manageBtn.hidden = !state.canManage || !ch;
      manageBtn.disabled = !ch;
    }
    if (archivedBtn) {
      archivedBtn.hidden = !state.canManage || archivedCount <= 0;
      archivedBtn.textContent = '已归档（' + archivedCount + '）';
    }
    if (input) {
      input.disabled = archived || state.channelsUnsupported;
      input.placeholder = archived
        ? '该频道已归档，历史可读但不可发送'
        : (state.channelsUnsupported
          ? '当前版本尚未接入文字频道'
          : '输入消息，Enter 发送，Shift+Enter 换行');
    }
    if (sendBtn) { sendBtn.disabled = archived || state.channelsUnsupported; }
    if (emojiBtn) { emojiBtn.disabled = archived || state.channelsUnsupported; }
    if (attachBtn) { attachBtn.disabled = archived || state.channelsUnsupported; }
    syncSendButtonState();
    var panel = el('panel-chat');
    if (panel) {
      panel.setAttribute('data-title', displayName || '文字频道');
      panel.setAttribute('data-sub', subtitle);
    }
  }

  function renderNotices() {
    var box = el('chat-notices');
    if (!box) { return; }
    if (!state.noticeItems.length) {
      box.hidden = true;
      box.innerHTML = '';
      return;
    }
    box.hidden = false;
    box.innerHTML = state.noticeItems.map(function (item) {
      var level = item.level === 'danger' ? ' danger' : (item.level === 'muted' ? ' muted' : '');
      return '<div class="gm-chat-notice' + level + '">' + escapeHtml(item.text) + '</div>';
    }).join('');
  }

  function replyTextFor(message, byId) {
    if (!message || !message.reply_to) { return ''; }
    var target = byId[message.reply_to];
    if (!target) { return ''; }
    var body = String(target.body || '');
    if (body.length > 80) { return body.slice(0, 80) + '…'; }
    return body;
  }

  function authorMetaFor(account) {
    var acct = String(account || '');
    var profile = (deps && typeof deps.getMemberProfile === 'function')
      ? deps.getMemberProfile(acct)
      : null;
    if (profile && profile.display_name) {
      return {
        name: String(profile.display_name),
        color: profile.role_color || '',
        avatarUrl: profile.avatar_url || '',
        avatarSha: profile.avatar_sha256 || ''
      };
    }
    var st = deps && typeof deps.getStatus === 'function' ? deps.getStatus() : null;
    var roster = st && st.roster;
    if (roster && Array.isArray(roster.members) && acct) {
      for (var i = 0; i < roster.members.length; i += 1) {
        var member = roster.members[i];
        if (member && member.account_pub === acct) {
          return {
            name: String(member.name || '成员'),
            color: (deps && typeof deps.getMemberRoleColor === 'function')
              ? deps.getMemberRoleColor(acct)
              : '',
            avatarUrl: '',
            avatarSha: ''
          };
        }
      }
    }
    return { name: '', color: '', avatarUrl: '', avatarSha: '' };
  }

  function authorNameFor(message) {
    return authorMetaFor(message && message.author_account).name;
  }

  function myAccountPub() {
    var st = deps && typeof deps.getStatus === 'function' ? deps.getStatus() : null;
    return (st && st.account && st.account.account_pub) ? String(st.account.account_pub) : '';
  }

  function renderWelcomeHeader() {
    var ch = findChannel(state.activeChannelId);
    var displayName = ch
      ? displayChannelName(ch.channel_id, ch.name)
      : displayChannelName(state.activeChannelId, '');
    var topic = ch && ch.topic ? ch.topic : '这里是空间的私密文字频道，消息仅在成员设备间加密同步。';
    return (
      '<div class="gm-chat-welcome">' +
        '<div class="gm-chat-welcome-icon" aria-hidden="true">#</div>' +
        '<h3 class="gm-chat-welcome-title">欢迎来到 #' + escapeHtml(displayName) + '</h3>' +
        '<p class="gm-chat-welcome-sub">' + escapeHtml(topic) + '</p>' +
      '</div>'
    );
  }

  function renderMessages() {
    var box = el('chat-messages');
    if (!box) { return; }
    if (!state.messages.length) {
      var emptyText = state.channelsUnsupported
        ? '当前版本尚未接入文字频道功能。'
        : '还没有消息，发送第一条消息开始聊天吧。';
      box.innerHTML =
        '<div class="gm-chat-feed">' +
          renderWelcomeHeader() +
          '<div class="empty-state empty-state--inline"><div class="empty-state-text">' +
            escapeHtml(emptyText) +
          '</div></div>' +
        '</div>';
      return;
    }
    var byId = {};
    state.messages.forEach(function (msg) {
      if (msg && msg.msg_id) { byId[msg.msg_id] = msg; }
    });
    var me = myAccountPub();
    var parts = ['<div class="gm-chat-feed">'];
    if (state.hasMore) {
      parts.push(
        '<div class="gm-chat-load-more">' +
          '<button type="button" class="btn btn-sm" id="btn-chat-load-earlier">加载更早消息</button>' +
        '</div>'
      );
    } else {
      parts.push(renderWelcomeHeader());
    }
    var prevDay = '';
    var prevMsg = null;
    state.messages.forEach(function (msg) {
      if (!msg) { return; }
      var curDay = dayKey(msg.created_at);
      if (curDay && curDay !== prevDay) {
        var label = formatDateDivider(msg.created_at);
        if (label) {
          parts.push('<div class="gm-chat-date-divider"><span>' + escapeHtml(label) + '</span></div>');
        }
        prevDay = curDay;
      }
      var sameDay = Boolean(prevMsg && dayKey(prevMsg.created_at) === curDay);
      var sameAuthor = Boolean(
        prevMsg &&
        ((msg.author_account && prevMsg.author_account && msg.author_account === prevMsg.author_account) ||
         (!msg.author_account && msg.author_device && prevMsg.author_device === msg.author_device))
      );
      var gap = prevMsg ? (Number(msg.created_at || 0) - Number(prevMsg.created_at || 0)) : Infinity;
      var prevEquiv = Boolean(prevMsg && ((prevMsg.local && prevMsg.local.equivocation) || prevMsg.equivocation));
      var curEquiv = Boolean((msg.local && msg.local.equivocation) || msg.equivocation);
      var grouped = Boolean(
        sameDay && sameAuthor && isFinite(gap) && gap >= 0 && gap <= GROUP_WINDOW_SECONDS &&
        !msg.reply_to && !prevEquiv && !curEquiv
      );
      var meta = authorMetaFor(msg.author_account);
      var replyTarget = msg.reply_to ? byId[msg.reply_to] : null;
      var replyAuthor = replyTarget ? authorMetaFor(replyTarget.author_account).name : '';
      parts.push(renderMessage(msg, {
        authorName: meta.name,
        authorColor: meta.color,
        avatarUrl: meta.avatarUrl,
        avatarSha: meta.avatarSha,
        stateMap: state.attachmentStates,
        thumbMap: state.thumbUrls,
        savedPaths: state.savedPaths,
        replyText: replyTextFor(msg, byId),
        replyAuthor: replyAuthor,
        grouped: grouped,
        myAccount: me
      }));
      prevMsg = msg;
    });
    parts.push('</div>');
    box.innerHTML = parts.join('');
    scheduleMediaTasks();
  }

  function scrollToBottom() {
    var box = el('chat-messages');
    if (box) { box.scrollTop = box.scrollHeight; }
  }

  function renderReplyBar() {
    var bar = el('chat-reply-bar');
    if (!bar) { return; }
    if (!state.replyTo) {
      bar.hidden = true;
      bar.innerHTML = '';
      return;
    }
    bar.hidden = false;
    var target = null;
    for (var i = 0; i < state.messages.length; i += 1) {
      if (state.messages[i].msg_id === state.replyTo) { target = state.messages[i]; break; }
    }
    var snippet = target ? String(target.body || '').slice(0, 80) : shortKey(state.replyTo);
    bar.innerHTML =
      '<span>正在回复 <span class="gm-mono">' + escapeHtml(shortKey(state.replyTo)) + '</span>' +
        (snippet ? ('：' + escapeHtml(snippet)) : '') + '</span>' +
      '<button type="button" class="btn btn-sm" id="btn-chat-cancel-reply">取消回复</button>';
  }

  function uploadPercent(task) {
    if (!task || !task.size) { return 0; }
    var total = task.state === 'uploading' || task.state === 'reading'
      ? Number(task.size)
      : (task.total || Number(task.size));
    if (total <= 0) { return 0; }
    var done = task.state === 'done' ? total : Number(task.progress || 0);
    return Math.max(0, Math.min(100, Math.round(done * 100 / total)));
  }

  function revokeUrlSafe(url) {
    if (!url || typeof url !== 'string' || !/^blob:/i.test(url)) { return; }
    try {
      if (typeof URL !== 'undefined' && typeof URL.revokeObjectURL === 'function') {
        URL.revokeObjectURL(url);
      }
    } catch (_e) { /* 忽略已释放对象 URL */ }
  }

  function revokeItemUrls(item) {
    if (!item) { return; }
    if (item.previewUrl) {
      revokeUrlSafe(item.previewUrl);
      item.previewUrl = '';
    }
  }

  function syncSendButtonState() {
    var btn = el('btn-chat-send');
    if (!btn) { return; }
    var input = el('chat-input');
    var hasText = Boolean(input && String(input.value || '').trim());
    var hasAtts = state.pendingAttachments.length > 0;
    btn.classList.toggle('has-content', hasText || hasAtts);
  }

  function renderPendingCard(item, opts) {
    var isUpload = Boolean(opts && opts.isUpload);
    var name = String(item.name || '附件');
    var size = Number(item.size || 0);
    var sizeText = formatSize(size);
    var info = classifyAttachment({ name: name, mime: item.mime, size: size });
    var pct = isUpload ? uploadPercent(item) : 100;
    var failed = isUpload && item.state === 'failed';
    var reading = isUpload && item.state === 'reading';
    var removeAttr = isUpload
      ? ('data-chat-cancel-upload="' + escapeHtml(item.id) + '"')
      : ('data-chat-remove-attachment="' + escapeHtml(String(opts.index)) + '"');
    var removeLabel = isUpload ? (failed ? '移除上传' : '取消上传') : '移除附件';
    var titleAttr = name + (size > 0 ? (' (' + sizeText + ')') : '');
    var durationText = formatDuration(item.durationMs || item.duration_ms);
    var thumbSrc = sanitizeLocalObjectUrl(item.thumbDataUrl || item.previewUrl || '');

    // 图片 / GIF：72×72 圆角缩略图卡
    if (info.category === 'image' || info.category === 'large-image') {
      return (
        '<div class="gm-pending-card gm-pending-card--image' + (failed ? ' is-failed' : '') + '"' +
          ' data-pending-kind="image" title="' + escapeHtml(titleAttr) + '">' +
          (thumbSrc
            ? '<img class="gm-pending-thumb" src="' + escapeHtml(thumbSrc) + '" alt="' + escapeHtml(name) + '">'
            : '<div class="gm-pending-thumb-ph">' + iconSvg('images') + '</div>') +
          (info.category === 'large-image'
            ? '<span class="gm-pending-badge">' + escapeHtml(sizeText) + '</span>'
            : '') +
          (isUpload && !failed
            ? '<div class="gm-pending-progress"><div class="gm-pending-progress-fill" style="width:' + (reading ? 18 : pct) + '%"></div></div>'
            : '') +
          (failed
            ? '<span class="gm-pending-err-tag">失败</span>'
            : '') +
          '<button type="button" class="gm-pending-remove" ' + removeAttr + ' aria-label="' + escapeHtml(removeLabel) + '">' +
            iconSvg('x') +
          '</button>' +
        '</div>'
      );
    }

    // 视频：首帧缩略图 + 左下角时长小标
    if (info.category === 'video') {
      var videoThumb = sanitizeLocalObjectUrl(item.thumbDataUrl || '');
      return (
        '<div class="gm-pending-card gm-pending-card--video' + (failed ? ' is-failed' : '') + '"' +
          ' data-pending-kind="video" title="' + escapeHtml(titleAttr) + '">' +
          (videoThumb
            ? '<img class="gm-pending-thumb" src="' + escapeHtml(videoThumb) + '" alt="' + escapeHtml(name) + '">'
            : '<div class="gm-pending-thumb-ph">' + iconSvg('film') + '</div>') +
          '<span class="gm-pending-badge">' +
            iconSvg('film') +
            '<span>' + escapeHtml(durationText || sizeText) + '</span>' +
          '</span>' +
          (isUpload && !failed
            ? '<div class="gm-pending-progress"><div class="gm-pending-progress-fill" style="width:' + (reading ? 18 : pct) + '%"></div></div>'
            : '') +
          (failed
            ? '<span class="gm-pending-err-tag">失败</span>'
            : '') +
          '<button type="button" class="gm-pending-remove" ' + removeAttr + ' aria-label="' + escapeHtml(removeLabel) + '">' +
            iconSvg('x') +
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
      '<div class="gm-pending-card gm-pending-card--file gm-pending-card--' + escapeHtml(info.category) +
        (failed ? ' is-failed' : '') + '" data-pending-kind="' + escapeHtml(info.category) + '"' +
        ' title="' + escapeHtml(titleAttr) + '">' +
        '<div class="gm-pending-file-icon" aria-hidden="true">' + iconSvg(info.icon) + '</div>' +
        '<div class="gm-pending-file-meta">' +
          '<span class="gm-pending-file-name">' + escapeHtml(name) + '</span>' +
          '<span class="gm-pending-file-sub">' + escapeHtml(metaText) + '</span>' +
        '</div>' +
        (isUpload && !failed
          ? '<div class="gm-pending-progress"><div class="gm-pending-progress-fill" style="width:' + (reading ? 18 : pct) + '%"></div></div>'
          : '') +
        '<button type="button" class="gm-pending-remove" ' + removeAttr + ' aria-label="' + escapeHtml(removeLabel) + '">' +
          iconSvg('x') +
        '</button>' +
      '</div>'
    );
  }

  function renderAttachmentBar() {
    var bar = el('chat-attachment-bar');
    if (!bar) { return; }
    syncSendButtonState();
    if (!state.pendingAttachments.length && !state.uploads.length) {
      bar.hidden = true;
      bar.innerHTML = '';
      return;
    }
    bar.hidden = false;
    var parts = [];
    state.pendingAttachments.forEach(function (ref, index) {
      parts.push(renderPendingCard(ref, { isUpload: false, index: index }));
    });
    state.uploads.forEach(function (task) {
      parts.push(renderPendingCard(task, { isUpload: true }));
    });
    bar.innerHTML = parts.join('');
  }

  function randomHex32() {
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
  }

  function bytesToBase64(bytes) {
    var binary = '';
    var chunk = 0x8000;
    for (var i = 0; i < bytes.length; i += chunk) {
      binary += String.fromCharCode.apply(null, bytes.subarray(i, Math.min(i + chunk, bytes.length)));
    }
    return btoa(binary);
  }

  function digestSha256Hex(buffer) {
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
  }

  function readFileBuffer(file) {
    if (file && typeof file.arrayBuffer === 'function') {
      return file.arrayBuffer();
    }
    return new Promise(function (resolve, reject) {
      var reader = new FileReader();
      reader.onload = function () { resolve(reader.result); };
      reader.onerror = function () { reject(reader.error || new Error('读取文件失败')); };
      reader.readAsArrayBuffer(file);
    });
  }

  // ── 频道与消息加载 ────────────────────────────────────────────────────

  function stopAllFetchTimers() {
    Object.keys(state.fetchTimers).forEach(function (sha) {
      clearTimeout(state.fetchTimers[sha]);
      delete state.fetchTimers[sha];
    });
  }

  function resetSpaceState(spaceId) {
    stopAllFetchTimers();
    closeLightbox();
    closeAttachMenu();
    hideEmojiPopover();
    state.pendingAttachments.forEach(revokeItemUrls);
    state.uploads.forEach(function (task) {
      task.aborted = true;
      revokeItemUrls(task);
    });
    // 切空间时保留当前频道 id 作为候选，由新空间的频道目录决定沿用还是回退。
    var keepActiveChannel = spaceId ? state.activeChannelId : '';
    state.spaceId = spaceId || '';
    state.channels = [];
    state.channelsLoaded = false;
    state.channelsUnsupported = false;
    state.canManage = false;
    state.activeChannelId = keepActiveChannel;
    state.messages = [];
    state.hasMore = false;
    state.nextCursor = null;
    state.loadedKey = '';
    state.loading = false;
    state.sending = false;
    state.replyTo = '';
    state.inputNonce = '';
    state.inputNonceKey = '';
    state.pendingAttachments = [];
    state.uploads = [];
    state.attachmentStates = {};
    state.thumbUrls = {};
    state.thumbRequested = {};
    state.autoFetchedShas = {};
    state.savedPaths = {};
    state.noticeItems = [];
    state.equivocations = [];
    state.lastMarkedArrival = {};
  }

  function setSpaceContext(spaceId) {
    var next = spaceId || '';
    if (!next) {
      resetSpaceState('');
      renderHeader();
      renderMessages();
      renderReplyBar();
      renderAttachmentBar();
      renderNotices();
      notifyChannelsChanged();
      return Promise.resolve();
    }
    if (state.spaceId === next) {
      return loadChannels({ reloadMessages: true });
    }
    resetSpaceState(next);
    renderHeader();
    renderMessages();
    renderReplyBar();
    renderAttachmentBar();
    renderNotices();
    return loadChannels({ reloadMessages: false });
  }

  function pickFallbackChannelId() {
    var general = findChannel('general');
    if (general && !general.archived) { return 'general'; }
    return '';
  }

  function reconcileActiveChannel() {
    if (state.activeChannelId && isUsableChannel(state.activeChannelId)) {
      return false;
    }
    var fallback = pickFallbackChannelId();
    var changed = state.activeChannelId !== fallback;
    state.activeChannelId = fallback;
    if (changed) {
      state.messages = [];
      state.hasMore = false;
      state.nextCursor = null;
      state.loadedKey = '';
      state.replyTo = '';
      renderReplyBar();
    }
    return changed;
  }

  function loadChannels(options) {
    var opts = options || {};
    var sid = state.spaceId;
    if (!sid || !deps) { return Promise.resolve(); }
    var seq = state.channelsSeq + 1;
    state.channelsSeq = seq;
    return call('list_channels', { space_id: sid }).then(function (res) {
      if (state.spaceId !== sid || state.channelsSeq !== seq) { return; }
      if (!res || res.success === false) {
        var code = res && res.code ? String(res.code) : '';
        state.channelsLoaded = true;
        state.channelsUnsupported = code === 'unsupported';
        state.channels = [{
          channel_id: 'general',
          kind: 'text',
          name: '综合',
          topic: '',
          archived: false,
          created_at: 0,
          unread_count: 0
        }];
        state.canManage = false;
        reconcileActiveChannel();
        if (!state.channelsUnsupported) {
          state.noticeItems = [{ level: 'warn', text: errorText(res, '读取文字频道失败') }];
        } else {
          state.noticeItems = [{ level: 'muted', text: '当前版本尚未接入文字频道功能。' }];
        }
        renderHeader();
        renderMessages();
        renderNotices();
        notifyChannelsChanged();
        if (deps.isChatActive && deps.isChatActive() && !state.loading) {
          return loadMessages({ reset: true });
        }
        return;
      }
      state.channelsUnsupported = false;
      var rawChannels = Array.isArray(res.channels) ? res.channels : [];
      state.channels = rawChannels.map(normalizeChannel).filter(function (item) {
        return Boolean(item.channel_id);
      });
      state.canManage = typeof res.can_manage === 'boolean'
        ? res.can_manage
        : deriveCanManage();
      state.channelsLoaded = true;
      reconcileActiveChannel();
      renderHeader();
      renderMessages();
      notifyChannelsChanged();
      if (opts.reloadMessages !== false && state.activeChannelId && deps.isChatActive && deps.isChatActive()) {
        if (isUsableChannel(state.activeChannelId) && !state.loading) {
          return loadMessages({ reset: true });
        }
      }
    }).catch(function (err) {
      if (state.spaceId !== sid || state.channelsSeq !== seq) { return; }
      state.channelsLoaded = true;
      state.channelsUnsupported = true;
      if (!state.channels.length) {
        state.channels = [{
          channel_id: 'general',
          kind: 'text',
          name: '综合',
          topic: '',
          archived: false,
          created_at: 0,
          unread_count: 0
        }];
      }
      state.canManage = false;
      if (!state.activeChannelId) { state.activeChannelId = 'general'; }
      state.noticeItems = [{ level: 'warn', text: '读取文字频道失败：' + String(err && err.message ? err.message : err) }];
      renderHeader();
      renderNotices();
      notifyChannelsChanged();
    });
  }

  function loadMessages(options) {
    var opts = options || {};
    var sid = state.spaceId;
    var cid = state.activeChannelId;
    if (!sid || !cid || !deps) { return Promise.resolve(); }
    var args = { space_id: sid, channel_id: cid, limit: 50 };
    if (!opts.reset && state.nextCursor) {
      args.before_cursor = state.nextCursor;
    }
    var seq = state.messagesSeq + 1;
    state.messagesSeq = seq;
    state.loading = true;
    return call('list_messages', args).then(function (res) {
      state.loading = false;
      if (state.spaceId !== sid || state.activeChannelId !== cid || state.messagesSeq !== seq) { return; }
      if (!res || res.success === false) {
        var code = res && res.code ? String(res.code) : '';
        state.noticeItems = [{
          level: code === 'unsupported' ? 'muted' : 'warn',
          text: code === 'unsupported'
            ? '当前版本尚未接入文字频道功能。'
            : errorText(res, '读取消息失败')
        }];
        state.loadedKey = sid + ':' + cid;
        renderNotices();
        renderMessages();
        return;
      }
      var incoming = Array.isArray(res.messages) ? res.messages : [];
      var notices = [];
      if (res.floor_notice) {
        notices.push({ level: 'warn', text: String(res.floor_notice) });
      }
      if (res.missing_history) {
        if (Array.isArray(res.missing_history)) {
          notices.push({ level: 'warn', text: '部分历史消息缺失：' + res.missing_history.map(String).join('、') });
        } else {
          notices.push({ level: 'warn', text: String(res.missing_history) });
        }
      }
      if (res.truncated_notice) {
        notices.push({ level: 'warn', text: String(res.truncated_notice) });
      }
      if (res.gaps && (Array.isArray(res.gaps) ? res.gaps.length : true)) {
        notices.push({ level: 'warn', text: '部分消息流存在未补齐的缺口，已保留可用消息。' });
      }
      if (Array.isArray(res.equivocations) && res.equivocations.length) {
        notices.push({
          level: 'danger',
          text: '检测到同一序号出现两份不同内容的消息，已保留双方记录，请核实对方设备状态。'
        });
      }
      if (res.stream_states && typeof res.stream_states === 'object') {
        var unrecoverable = false;
        var removed = false;
        Object.keys(res.stream_states).forEach(function (key) {
          var streamState = res.stream_states[key];
          if (!streamState) { return; }
          if (streamState.gap_status === 'unrecoverable') { unrecoverable = true; }
          if (streamState.removed) { removed = true; }
        });
        if (unrecoverable) {
          notices.push({ level: 'warn', text: '部分历史消息无法补齐：其他成员设备上也没有该消息，已停止重试。' });
        }
        if (removed) {
          notices.push({ level: 'warn', text: '部分消息作者已被移出空间：旧历史保留只读，不再继续同步。' });
        }
      }
      state.noticeItems = notices;
      state.equivocations = Array.isArray(res.equivocations) ? res.equivocations : [];
      if (opts.reset) {
        state.messages = incoming;
        state.hasMore = Boolean(res.has_more);
        state.nextCursor = res.next_cursor || null;
        state.loadedKey = sid + ':' + cid;
        renderNotices();
        renderMessages();
        scrollToBottom();
      } else {
        var box = el('chat-messages');
        var oldHeight = box ? box.scrollHeight : 0;
        var oldTop = box ? box.scrollTop : 0;
        var seen = {};
        state.messages.forEach(function (msg) { if (msg && msg.msg_id) { seen[msg.msg_id] = true; } });
        var older = incoming.filter(function (msg) {
          return msg && msg.msg_id && !seen[msg.msg_id];
        });
        state.messages = older.concat(state.messages);
        state.hasMore = Boolean(res.has_more);
        state.nextCursor = res.next_cursor || null;
        renderNotices();
        renderMessages();
        if (box) {
          box.scrollTop = box.scrollHeight - oldHeight + oldTop;
        }
      }
      seedAttachmentStates();
      if (opts.reset) {
        markReadIfVisible();
      }
    }).catch(function (err) {
      state.loading = false;
      if (state.spaceId !== sid || state.activeChannelId !== cid || state.messagesSeq !== seq) { return; }
      state.noticeItems = [{ level: 'warn', text: '读取消息失败：' + String(err && err.message ? err.message : err) }];
      renderNotices();
    });
  }

  function seedAttachmentStates() {
    state.messages.forEach(function (msg) {
      if (!msg || !Array.isArray(msg.attachments)) { return; }
      msg.attachments.forEach(function (att) {
        if (!att || !att.sha256) { return; }
        var sha = String(att.sha256);
        if (state.attachmentStates[sha]) { return; }
        var detailed = msg.local && msg.local.attachment_states && msg.local.attachment_states[sha];
        if (detailed && typeof detailed === 'object') {
          var norm = normalizeAttachmentStateEntry(detailed);
          if (norm.state === 'cached' && norm.url) {
            state.attachmentStates[sha] = {
              state: 'cached',
              bytes_done: Number(att.size || 0),
              total_bytes: Number(att.size || 0),
              url: norm.url
            };
            return;
          }
        }
        var localState = msg.local && msg.local.attachment_state;
        var value = '';
        if (typeof localState === 'string') {
          value = localState;
        } else if (localState && typeof localState === 'object' && localState[sha]) {
          value = typeof localState[sha] === 'string' ? localState[sha] : localState[sha].state;
        }
        if (value === 'fetching') {
          state.attachmentStates[sha] = { state: 'fetching', bytes_done: 0, total_bytes: Number(att.size || 0) };
          startAttachmentPoll(sha);
        }
      });
    });
  }

  function markReadIfVisible() {
    if (!state.spaceId || !state.activeChannelId || !deps) { return; }
    if (deps.isChatActive && !deps.isChatActive()) { return; }
    if (typeof document !== 'undefined' && document.visibilityState === 'hidden') { return; }
    var channel = findChannel(state.activeChannelId);
    var unread = channel ? Number(channel.unread_count || 0) : 0;
    var maxArrival = 0;
    state.messages.forEach(function (msg) {
      var value = msg && msg.local && msg.local.arrival_seq;
      if (typeof value === 'number' && value > maxArrival) { maxArrival = value; }
    });
    var key = state.spaceId + ':' + state.activeChannelId;
    if (state.loadedKey !== key) { return; }
    if (state.lastMarkedArrival[key] === maxArrival && unread <= 0) { return; }
    if (maxArrival === 0 && unread <= 0) {
      state.lastMarkedArrival[key] = 0;
      return;
    }
    var args = { space_id: state.spaceId, channel_id: state.activeChannelId };
    if (maxArrival > 0) { args.through_arrival_seq = maxArrival; }
    state.lastMarkedArrival[key] = maxArrival;
    call('mark_channel_read', args).then(function (res) {
      if (state.spaceId !== args.space_id || state.activeChannelId !== args.channel_id) { return; }
      if (!res || res.success === false) {
        delete state.lastMarkedArrival[key];
        return;
      }
      var target = findChannel(args.channel_id);
      if (target) {
        target.unread_count = typeof res.unread_count === 'number' ? res.unread_count : 0;
      }
      renderHeader();
      notifyChannelsChanged();
    }).catch(function () {
      delete state.lastMarkedArrival[key];
    });
  }

  function setActiveChannel(channelId) {
    var next = String(channelId || 'general');
    var key = state.spaceId + ':' + next;
    var same = state.activeChannelId === next && state.loadedKey === key;
    state.activeChannelId = next;
    if (same) {
      renderHeader();
      return Promise.resolve();
    }
    state.messages = [];
    state.hasMore = false;
    state.nextCursor = null;
    state.noticeItems = [];
    state.replyTo = '';
    state.loadedKey = '';
    renderHeader();
    renderReplyBar();
    renderNotices();
    renderMessages();
    if (!state.spaceId || !deps || !state.channelsLoaded) { return Promise.resolve(); }
    return loadMessages({ reset: true });
  }

  // ── 发送与回复 ────────────────────────────────────────────────────────

  function payloadKeyFor(body, replyTo, attachments) {
    var refs = attachments.map(function (ref) {
      return String(ref.upload_id || '') + ':' + String(ref.sha256 || '');
    }).join(',');
    return [state.spaceId, state.activeChannelId, body, replyTo || '', refs].join('|');
  }

  function utf8ByteLength(text) {
    if (typeof TextEncoder !== 'undefined') {
      return new TextEncoder().encode(String(text || '')).length;
    }
    return unescape(encodeURIComponent(String(text || ''))).length;
  }

  function setSending(sending) {
    state.sending = sending;
    var btn = el('btn-chat-send');
    if (btn) { btn.disabled = sending; }
  }

  function clearDraft() {
    var input = el('chat-input');
    if (input) {
      input.value = '';
      input.style.height = 'auto';
    }
    state.pendingAttachments.forEach(revokeItemUrls);
    state.replyTo = '';
    state.pendingAttachments = [];
    state.inputNonce = '';
    state.inputNonceKey = '';
    renderReplyBar();
    renderAttachmentBar();
    syncSendButtonState();
  }

  function sendCurrent() {
    if (state.sending || !state.spaceId || !state.activeChannelId || !deps) { return; }
    var channel = findChannel(state.activeChannelId);
    if (channel && channel.archived) {
      showError('该频道已归档，不能发送消息。');
      return;
    }
    var input = el('chat-input');
    var body = input ? String(input.value || '') : '';
    if (!body.trim() && !state.pendingAttachments.length) { return; }
    if (Array.from(body).length > MAX_BODY_CHARS || utf8ByteLength(body) > MAX_BODY_BYTES) {
      showError('消息内容过长（最多 4000 字符 / 16 KiB）。');
      return;
    }
    if (state.pendingAttachments.length > MAX_ATTACHMENTS) {
      showError('每条消息最多 4 个附件。');
      return;
    }
    var key = payloadKeyFor(body, state.replyTo, state.pendingAttachments);
    if (state.inputNonceKey !== key || !state.inputNonce) {
      state.inputNonceKey = key;
      state.inputNonce = randomHex32();
    }
    var args = {
      space_id: state.spaceId,
      channel_id: state.activeChannelId,
      body: body,
      client_nonce: state.inputNonce
    };
    if (state.replyTo) { args.reply_to = state.replyTo; }
    if (state.pendingAttachments.length) {
      args.attachments = state.pendingAttachments.map(function (ref) {
        return { upload_id: ref.upload_id, sha256: ref.sha256 };
      });
    }
    setSending(true);
    call('send_message', args).then(function (res) {
      if (state.spaceId !== args.space_id || state.activeChannelId !== args.channel_id) {
        setSending(false);
        return;
      }
      if (!res || res.success === false) {
        setSending(false);
        var code = res && res.code ? String(res.code) : '';
        showError(errorText(res, '发送消息失败'));
        if (code === 'nonce_conflict') {
          state.inputNonceKey = '';
          state.inputNonce = '';
        }
        if (code === 'channel_archived') {
          loadChannels({ reloadMessages: true });
        }
        return;
      }
      showError('');
      setSending(false);
      var failedPeers = Array.isArray(res.failed_peers) ? res.failed_peers : [];
      var delivered = Array.isArray(res.delivered_peers) ? res.delivered_peers : [];
      clearDraft();
      if (res.message && res.message.msg_id) {
        var exists = state.messages.some(function (msg) { return msg.msg_id === res.message.msg_id; });
        if (!exists) {
          state.messages.push(res.message);
          state.loadedKey = state.spaceId + ':' + state.activeChannelId;
          renderMessages();
          scrollToBottom();
        }
      }
      if (failedPeers.length) {
        state.noticeItems = [{
          level: 'warn',
          text: '消息已保存到本机，但以下设备尚未确认收到：' + failedPeers.map(String).join('、') +
            (delivered.length ? ('（已确认 ' + delivered.length + ' 台）') : '')
        }];
        renderNotices();
      }
      toast('消息已发送');
      loadMessages({ reset: true });
    }).catch(function (err) {
      setSending(false);
      showError('发送消息失败：' + String(err && err.message ? err.message : err));
    });
  }

  function findMessageById(msgId) {
    var target = String(msgId || '');
    if (!target) { return null; }
    for (var i = 0; i < state.messages.length; i += 1) {
      if (state.messages[i] && state.messages[i].msg_id === target) {
        return state.messages[i];
      }
    }
    return null;
  }

  function jumpToMessage(msgId) {
    var box = el('chat-messages');
    if (!box || !msgId) { return; }
    var target = box.querySelector('[data-msg-id="' + msgId.replace(/"/g, '\\"') + '"]');
    if (!target) {
      toast('原消息不在当前窗口，可点顶部「加载更早消息」查看');
      return;
    }
    if (typeof target.scrollIntoView === 'function') {
      target.scrollIntoView({ behavior: 'smooth', block: 'center' });
    }
    target.classList.remove('gm-chat-msg--highlight');
    void target.offsetWidth;
    target.classList.add('gm-chat-msg--highlight');
    setTimeout(function () {
      target.classList.remove('gm-chat-msg--highlight');
    }, 1800);
  }

  function hideEmojiPopover() {
    emojiPopoverMsgId = '';
    emojiPopoverMode = 'react';
    var pop = el('chat-emoji-popover');
    if (pop) { pop.hidden = true; }
    var btn = el('btn-chat-emoji');
    if (btn) { btn.setAttribute('aria-expanded', 'false'); }
  }

  function positionPopoverNear(pop, anchorEl, estWidth, estHeight) {
    if (!pop || !anchorEl || typeof anchorEl.getBoundingClientRect !== 'function') { return; }
    var rect = anchorEl.getBoundingClientRect();
    var pw = pop.offsetWidth || estWidth || 248;
    var ph = pop.offsetHeight || estHeight || 168;
    var left = Math.min(window.innerWidth - pw - 12, Math.max(12, rect.right - pw));
    var top = rect.bottom + 6;
    if (top + ph > window.innerHeight - 12) {
      top = Math.max(12, rect.top - ph - 6);
    }
    pop.style.left = Math.round(left) + 'px';
    pop.style.top = Math.round(top) + 'px';
  }

  function openEmojiPopover(msgId, anchorEl) {
    closeAttachMenu();
    var pop = el('chat-emoji-popover');
    if (!pop) { return; }
    if (!pop.hidden && emojiPopoverMode === 'react' && emojiPopoverMsgId === msgId) {
      hideEmojiPopover();
      return;
    }
    emojiPopoverMode = 'react';
    emojiPopoverMsgId = msgId;
    pop.setAttribute('aria-label', '选择表情回应');
    pop.innerHTML = EMOJI_PALETTE.map(function (emoji) {
      return '<button type="button" class="gm-emoji-pick-btn"' +
        ' data-chat-react="' + escapeHtml(emoji) + '"' +
        ' data-chat-react-msg="' + escapeHtml(msgId) + '"' +
        ' aria-label="回应 ' + escapeHtml(emoji) + '">' +
        escapeHtml(emoji) +
      '</button>';
    }).join('');
    pop.hidden = false;
    positionPopoverNear(pop, anchorEl, 248, 168);
  }

  function openComposerEmojiPopover(anchorEl) {
    closeAttachMenu();
    var pop = el('chat-emoji-popover');
    if (!pop) { return; }
    if (!pop.hidden && emojiPopoverMode === 'insert') {
      hideEmojiPopover();
      return;
    }
    emojiPopoverMode = 'insert';
    emojiPopoverMsgId = '';
    pop.setAttribute('aria-label', '插入表情');
    pop.innerHTML = EMOJI_PALETTE.map(function (emoji) {
      return '<button type="button" class="gm-emoji-pick-btn"' +
        ' data-chat-insert-emoji="' + escapeHtml(emoji) + '"' +
        ' aria-label="插入 ' + escapeHtml(emoji) + '">' +
        escapeHtml(emoji) +
      '</button>';
    }).join('');
    pop.hidden = false;
    var btn = el('btn-chat-emoji');
    if (btn) { btn.setAttribute('aria-expanded', 'true'); }
    positionPopoverNear(pop, anchorEl, 248, 168);
  }

  function insertEmojiAtCursor(emoji) {
    var input = el('chat-input');
    if (!input || input.disabled || !emoji) { return; }
    var value = String(input.value || '');
    var start = typeof input.selectionStart === 'number' ? input.selectionStart : value.length;
    var end = typeof input.selectionEnd === 'number' ? input.selectionEnd : value.length;
    input.value = value.slice(0, start) + emoji + value.slice(end);
    var nextPos = start + emoji.length;
    if (typeof input.focus === 'function') { input.focus(); }
    if (typeof input.setSelectionRange === 'function') {
      try { input.setSelectionRange(nextPos, nextPos); } catch (_e) { /* 忽略光标设置失败 */ }
    }
    input.style.height = 'auto';
    input.style.height = Math.min(160, Math.max(24, input.scrollHeight)) + 'px';
    syncSendButtonState();
    hideEmojiPopover();
  }

  function closeAttachMenu() {
    var menu = el('chat-attach-menu');
    if (menu) { menu.hidden = true; }
    var btn = el('btn-chat-attach');
    if (btn) { btn.setAttribute('aria-expanded', 'false'); }
  }

  function toggleAttachMenu(anchorEl) {
    hideEmojiPopover();
    var menu = el('chat-attach-menu');
    if (!menu) { return; }
    var willOpen = menu.hidden;
    if (!willOpen) {
      closeAttachMenu();
      return;
    }
    menu.hidden = false;
    var btn = el('btn-chat-attach');
    if (btn) { btn.setAttribute('aria-expanded', 'true'); }
    positionPopoverNear(menu, anchorEl, 180, 96);
  }

  function findAttachmentMeta(sha) {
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
  }

  function openLightbox(sha) {
    var target = String(sha || '');
    if (!target) { return; }
    var entry = state.attachmentStates[target];
    var url = entry ? sanitizePreviewUrl(entry.url) : '';
    if (!url) { return; }
    var att = findAttachmentMeta(target);
    var box = el('chat-lightbox');
    var img = el('chat-lightbox-img');
    var nameEl = el('chat-lightbox-name');
    var sizeEl = el('chat-lightbox-size');
    if (!box || !img) { return; }
    lightboxSha = target;
    img.src = url;
    img.alt = att && att.name ? String(att.name) : '图片预览';
    if (nameEl) { nameEl.textContent = att && att.name ? String(att.name) : '图片'; }
    if (sizeEl) { sizeEl.textContent = att && att.size ? formatSize(att.size) : ''; }
    box.hidden = false;
  }

  function closeLightbox() {
    lightboxSha = '';
    var box = el('chat-lightbox');
    var img = el('chat-lightbox-img');
    if (box) { box.hidden = true; }
    if (img) { img.removeAttribute('src'); }
  }

  function applyOptimisticReaction(msg, emoji, me) {
    var list = normalizeReactions(msg.reactions || (msg.local && msg.local.reactions), me);
    var found = false;
    var next = [];
    list.forEach(function (item) {
      if (item.emoji === emoji) {
        found = true;
        if (item.reacted_by_me) {
          if (item.count - 1 > 0) {
            next.push({ emoji: item.emoji, count: item.count - 1, reacted_by_me: false });
          }
        } else {
          next.push({ emoji: item.emoji, count: item.count + 1, reacted_by_me: true });
        }
      } else {
        next.push(item);
      }
    });
    if (!found) {
      next.push({ emoji: emoji, count: 1, reacted_by_me: true });
    }
    return { prev: list, next: next };
  }

  function toggleReaction(msgId, emoji) {
    if (!state.spaceId || !state.activeChannelId || !msgId || !emoji || !deps) { return; }
    hideEmojiPopover();
    var msg = findMessageById(msgId);
    if (!msg) { return; }
    var me = myAccountPub();
    var prevReactions = msg.reactions;
    var prevLocalReactions = msg.local && msg.local.reactions;
    var opt = applyOptimisticReaction(msg, emoji, me);
    msg.reactions = opt.next;
    renderMessages();
    call('toggle_reaction', {
      space_id: state.spaceId,
      channel_id: state.activeChannelId,
      msg_id: msgId,
      emoji: emoji
    }).then(function (res) {
      if (!res || res.success === false) {
        msg.reactions = prevReactions;
        if (msg.local && prevLocalReactions !== undefined) {
          msg.local.reactions = prevLocalReactions;
        }
        renderMessages();
        var code = res && res.code ? String(res.code) : '';
        if (code === 'unsupported') {
          toast('当前版本暂不支持表情回应');
        } else {
          showError(errorText(res, '切换表情回应失败'));
        }
        return;
      }
      if (Array.isArray(res.reactions) || (res.reactions && typeof res.reactions === 'object')) {
        msg.reactions = res.reactions;
        renderMessages();
      }
    }).catch(function () {
      msg.reactions = prevReactions;
      if (msg.local && prevLocalReactions !== undefined) {
        msg.local.reactions = prevLocalReactions;
      }
      renderMessages();
      toast('当前版本暂不支持表情回应');
    });
  }

  function copyMessageText(msgId) {
    var msg = findMessageById(msgId);
    if (!msg || !msg.body) { return; }
    if (deps && typeof deps.copyText === 'function') {
      deps.copyText(String(msg.body), '已复制消息内容');
      return;
    }
    if (navigator.clipboard && typeof navigator.clipboard.writeText === 'function') {
      navigator.clipboard.writeText(String(msg.body)).then(function () {
        toast('已复制消息内容');
      }).catch(function () {});
    }
  }

  function setReplyTo(msgId) {
    state.replyTo = String(msgId || '');
    renderReplyBar();
    var input = el('chat-input');
    if (input) { input.focus(); }
  }

  // ── 附件上传与后台拉取 ────────────────────────────────────────────────

  function startAttachmentPoll(sha) {
    if (state.fetchTimers[sha] || state.disposed) { return; }
    function tick() {
      if (state.disposed || !state.spaceId) { delete state.fetchTimers[sha]; return; }
      call('get_chat_attachment_status', { space_id: state.spaceId, sha256: sha }).then(function (res) {
        if (state.disposed) { return; }
        if (!res || res.success === false) {
          state.attachmentStates[sha] = {
            state: 'failed',
            bytes_done: 0,
            total_bytes: 0,
            error: errorText(res, '查询附件拉取状态失败')
          };
          delete state.fetchTimers[sha];
          renderMessages();
          return;
        }
        updateAttachmentFromApi(sha, res);
        renderMessages();
        if (res.state === 'fetching') {
          state.fetchTimers[sha] = setTimeout(tick, 600);
        } else {
          delete state.fetchTimers[sha];
          if (res.state === 'cached') { toast('附件已拉取到本地缓存'); }
        }
      }).catch(function () {
        if (state.disposed) { return; }
        state.fetchTimers[sha] = setTimeout(tick, 1500);
      });
    }
    state.fetchTimers[sha] = setTimeout(tick, 600);
  }

  function extractThumbUrlFromApi(res) {
    if (!res || res.success === false) { return ''; }
    if (res.data_url) {
      var safeData = sanitizePreviewUrl(String(res.data_url));
      if (safeData) { return safeData; }
    }
    if (res.url) {
      var safeUrl = sanitizePreviewUrl(String(res.url));
      if (safeUrl) { return safeUrl; }
    }
    var b64 = String(res.thumb_b64 || res.data_b64 || '').trim();
    var mime = String(res.thumb_mime || res.mime || 'image/webp').toLowerCase().trim();
    if (!b64 || !isImagePreviewMime(mime)) { return ''; }
    return sanitizePreviewUrl('data:' + mime + ';base64,' + b64.replace(/\s+/g, ''));
  }

  function requestAttachmentThumb(sha) {
    var target = String(sha || '');
    if (!state.spaceId || !target || state.thumbRequested[target] || state.thumbUrls[target]) { return; }
    state.thumbRequested[target] = true;
    var sid = state.spaceId;
    call('get_chat_attachment_thumb', { space_id: sid, sha256: target }).then(function (res) {
      if (state.disposed || state.spaceId !== sid) { return; }
      var url = extractThumbUrlFromApi(res);
      if (!url) { return; }
      state.thumbUrls[target] = url;
      renderMessages();
    }).catch(function () {
      /* 缩略图拉取失败时保留优雅占位，不阻断交互 */
    });
  }

  function scheduleMediaTasks() {
    if (!state.spaceId || state.disposed) { return; }
    state.messages.forEach(function (msg) {
      if (!msg || !Array.isArray(msg.attachments)) { return; }
      msg.attachments.forEach(function (att) {
        if (!att || !att.sha256) { return; }
        var sha = String(att.sha256);
        var info = classifyAttachment(att);
        var entry = attachmentStateOf(msg, att, state.attachmentStates);
        var code = entry && entry.state ? String(entry.state) : 'remote_only';
        if (info.tier === 1 && code === 'remote_only' && !state.autoFetchedShas[sha]) {
          state.autoFetchedShas[sha] = true;
          fetchAttachment(sha, { silent: true });
        } else if (info.tier === 2 && att.has_thumb && !state.thumbUrls[sha] && !state.thumbRequested[sha]) {
          requestAttachmentThumb(sha);
        }
      });
    });
  }

  function updateAttachmentFromApi(sha, res) {
    var prev = state.attachmentStates[sha] || {};
    var safeImgUrl = sanitizePreviewUrl(res.url || '');
    var safeVidUrl = sanitizeMediaUrl(res.url || '');
    var safeThumb = sanitizePreviewUrl(res.thumb_url || '');
    if (!safeThumb && res.thumb_b64) {
      safeThumb = extractThumbUrlFromApi(res);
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
  }

  function fetchAttachment(sha, options) {
    var target = String(sha || '');
    var opts = options || {};
    if (!state.spaceId || !target) { return; }
    var att = findAttachmentMeta(target);
    state.attachmentStates[target] = {
      state: 'fetching',
      bytes_done: 0,
      total_bytes: Number(att && att.size ? att.size : 0),
      url: '',
      thumb_url: state.thumbUrls[target] || '',
      error: ''
    };
    if (!opts.silent) { renderMessages(); }
    call('fetch_chat_attachment', { space_id: state.spaceId, sha256: target }).then(function (res) {
      if (!res || res.success === false) {
        state.attachmentStates[target] = {
          state: 'failed',
          bytes_done: 0,
          total_bytes: Number(att && att.size ? att.size : 0),
          url: '',
          thumb_url: state.thumbUrls[target] || '',
          error: errorText(res, '下载附件失败')
        };
        renderMessages();
        return;
      }
      updateAttachmentFromApi(target, res);
      renderMessages();
      if (res.state === 'fetching') { startAttachmentPoll(target); }
    }).catch(function (err) {
      state.attachmentStates[target] = {
        state: 'failed',
        bytes_done: 0,
        total_bytes: Number(att && att.size ? att.size : 0),
        url: '',
        thumb_url: state.thumbUrls[target] || '',
        error: String(err && err.message ? err.message : err)
      };
      renderMessages();
    });
  }

  function saveAttachment(sha) {
    var target = String(sha || '');
    if (!state.spaceId || !target) { return; }
    call('save_chat_attachment', {
      space_id: state.spaceId,
      sha256: target,
      overwrite: false
    }).then(function (res) {
      if (!res || res.success === false) {
        showError(errorText(res, '保存附件失败'));
        return;
      }
      state.savedPaths[target] = String(res.local_path || '');
      renderMessages();
      toast('已保存附件：' + (res.local_path || target.slice(0, 8)));
    }).catch(function (err) {
      showError('保存附件失败：' + String(err && err.message ? err.message : err));
    });
  }

  function appendNextChunk(task, buffer, offset, chunkSize) {
    if (task.aborted || state.disposed) {
      return Promise.reject({ code: 'aborted', error: '已取消' });
    }
    if (offset >= buffer.byteLength) {
      return call('chat_finish_attachment_upload', {
        space_id: state.spaceId,
        upload_id: task.upload_id
      });
    }
    var end = Math.min(offset + chunkSize, buffer.byteLength);
    var slice = new Uint8Array(buffer, offset, end - offset);
    return call('chat_append_attachment_chunk', {
      space_id: state.spaceId,
      upload_id: task.upload_id,
      offset: offset,
      data_b64: bytesToBase64(slice)
    }).then(function (res) {
      if (!res || res.success === false) { throw res; }
      task.progress = end;
      renderAttachmentBar();
      return appendNextChunk(task, buffer, end, chunkSize);
    });
  }

  function dataUrlByteSize(dataUrl) {
    var idx = String(dataUrl || '').indexOf(',');
    if (idx < 0) { return Infinity; }
    var b64 = dataUrl.slice(idx + 1);
    var padding = b64.endsWith('==') ? 2 : (b64.endsWith('=') ? 1 : 0);
    return Math.floor(b64.length * 3 / 4) - padding;
  }

  function splitDataUrl(dataUrl) {
    var match = /^data:(image\/(?:webp|jpeg));base64,([A-Za-z0-9+/=]+)$/i.exec(String(dataUrl || ''));
    if (!match) { return null; }
    return {
      thumb_mime: match[1].toLowerCase(),
      thumb_b64: match[2],
      data_url: dataUrl
    };
  }

  function encodeCanvasThumb(canvas) {
    var mimes = ['image/webp', 'image/jpeg'];
    var qualities = [0.78, 0.62, 0.46, 0.34, 0.24];
    for (var m = 0; m < mimes.length; m += 1) {
      var mime = mimes[m];
      for (var q = 0; q < qualities.length; q += 1) {
        try {
          var url = canvas.toDataURL(mime, qualities[q]);
          if (url && url.indexOf('data:' + mime + ';base64,') === 0 && dataUrlByteSize(url) < THUMB_MAX_BYTES) {
            return splitDataUrl(url);
          }
        } catch (_e) { /* 该格式不可用时回退 */ }
      }
    }
    return null;
  }

  function drawScaledToCanvas(source, width, height) {
    var w = Number(width || 0);
    var h = Number(height || 0);
    if (w <= 0 || h <= 0 || typeof document === 'undefined') { return null; }
    var scale = Math.min(1, THUMB_MAX_DIM / Math.max(w, h));
    var tw = Math.max(1, Math.round(w * scale));
    var th = Math.max(1, Math.round(h * scale));
    var canvas = document.createElement('canvas');
    canvas.width = tw;
    canvas.height = th;
    var ctx = canvas.getContext && canvas.getContext('2d');
    if (!ctx) { return null; }
    ctx.drawImage(source, 0, 0, tw, th);
    return canvas;
  }

  function generateImageThumb(objectUrl) {
    return new Promise(function (resolve) {
      if (!objectUrl || typeof Image === 'undefined') { resolve(null); return; }
      var img = new Image();
      var done = false;
      var finish = function (val) {
        if (done) { return; }
        done = true;
        resolve(val);
      };
      var timer = setTimeout(function () { finish(null); }, VIDEO_META_TIMEOUT_MS);
      img.onload = function () {
        clearTimeout(timer);
        try {
          var canvas = drawScaledToCanvas(img, img.naturalWidth || img.width, img.naturalHeight || img.height);
          finish(canvas ? encodeCanvasThumb(canvas) : null);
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
  }

  function generateVideoThumbAndDuration(objectUrl) {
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
      }, VIDEO_META_TIMEOUT_MS);
      var capture = function () {
        var thumb = null;
        try {
          var canvas = drawScaledToCanvas(video, video.videoWidth, video.videoHeight);
          if (canvas) { thumb = encodeCanvasThumb(canvas); }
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
  }

  function extractUploadMetadata(file, previewUrl) {
    var mime = String(file && file.type ? file.type : '').toLowerCase().split(';')[0].trim();
    var size = Number(file && file.size ? file.size : 0);
    if (isVideoPreviewMime(mime) && previewUrl) {
      return generateVideoThumbAndDuration(previewUrl);
    }
    if (isImagePreviewMime(mime) && size > TIER1_IMAGE_MAX_BYTES && previewUrl) {
      return generateImageThumb(previewUrl).then(function (thumb) {
        return thumb ? { duration_ms: 0, thumb: thumb } : null;
      });
    }
    return Promise.resolve(null);
  }

  function startUpload(file) {
    if (!state.spaceId || !file) { return; }
    if (state.pendingAttachments.length + state.uploads.length >= MAX_ATTACHMENTS) {
      showError('每条消息最多 4 个附件。');
      return;
    }
    if (!file.size) {
      showError('不能上传空文件：' + (file.name || ''));
      return;
    }
    var mime = String(file.type || 'application/octet-stream');
    var previewUrl = '';
    if ((isImagePreviewMime(mime) || isVideoPreviewMime(mime)) &&
        typeof URL !== 'undefined' && typeof URL.createObjectURL === 'function') {
      try { previewUrl = URL.createObjectURL(file); } catch (_e) { previewUrl = ''; }
    }
    var task = {
      id: 'u' + Date.now() + Math.floor(Math.random() * 100000),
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
      chunk_size: DEFAULT_CHUNK_SIZE,
      progress: 0,
      total: Number(file.size || 0),
      state: 'reading',
      error: '',
      aborted: false
    };
    state.uploads.push(task);
    renderAttachmentBar();
    var metaPromise = extractUploadMetadata(file, previewUrl).then(function (meta) {
      if (!meta || task.aborted) { return meta; }
      if (meta.duration_ms > 0) { task.durationMs = meta.duration_ms; }
      if (meta.thumb) {
        task.thumbB64 = meta.thumb.thumb_b64;
        task.thumbMime = meta.thumb.thumb_mime;
        task.thumbDataUrl = meta.thumb.data_url;
      }
      renderAttachmentBar();
      return meta;
    }).catch(function () { return null; });
    Promise.all([readFileBuffer(file), metaPromise]).then(function (pair) {
      var buffer = pair[0];
      return digestSha256Hex(buffer).then(function (sha) {
        task.sha256 = sha;
        var beginArgs = {
          space_id: state.spaceId,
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
        return call('chat_begin_attachment_upload', beginArgs).then(function (res) {
          if (!res || res.success === false) { throw res; }
          task.upload_id = String(res.upload_id || '');
          task.chunk_size = Number(res.chunk_size || DEFAULT_CHUNK_SIZE);
          task.state = 'uploading';
          renderAttachmentBar();
          return appendNextChunk(task, buffer, 0, task.chunk_size);
        });
      });
    }).then(function (res) {
      if (!res || res.success === false) { throw res; }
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
        ref.kind = isImagePreviewMime(ref.mime)
          ? 'image'
          : (isVideoPreviewMime(ref.mime) ? 'video' : 'file');
      }
      state.uploads = state.uploads.filter(function (item) { return item.id !== task.id; });
      state.pendingAttachments.push(ref);
      renderAttachmentBar();
    }).catch(function (err) {
      if (task.aborted || (err && err.code === 'aborted')) {
        revokeItemUrls(task);
        state.uploads = state.uploads.filter(function (item) { return item.id !== task.id; });
        renderAttachmentBar();
        return;
      }
      task.state = 'failed';
      task.error = errorText(err, '附件上传失败');
      if (task.upload_id) {
        call('chat_abort_attachment_upload', {
          space_id: state.spaceId,
          upload_id: task.upload_id
        }).catch(function () {});
      }
      showError('附件上传失败：' + task.error);
      renderAttachmentBar();
    });
  }

  function cancelUpload(taskId) {
    for (var i = 0; i < state.uploads.length; i += 1) {
      var task = state.uploads[i];
      if (task.id !== taskId) { continue; }
      task.aborted = true;
      revokeItemUrls(task);
      state.uploads.splice(i, 1);
      if (task.upload_id) {
        call('chat_abort_attachment_upload', {
          space_id: state.spaceId,
          upload_id: task.upload_id
        }).catch(function () {});
      }
      renderAttachmentBar();
      return;
    }
  }

  function handleFiles(fileList) {
    var files = Array.prototype.slice.call(fileList || []);
    files.forEach(function (file) { startUpload(file); });
    ['chat-file-input', 'chat-media-input', 'chat-doc-input'].forEach(function (id) {
      var input = el(id);
      if (input) { input.value = ''; }
    });
  }

  // ── 频道管理弹窗 ──────────────────────────────────────────────────────

  function renderArchivedList() {
    var box = el('channel-archived-list');
    if (!box) { return; }
    var archived = state.channels.filter(function (ch) { return ch.archived; });
    if (!archived.length) {
      box.innerHTML = '<div class="gm-hint-inline">暂无已归档频道。</div>';
      return;
    }
    box.innerHTML = archived.map(function (ch) {
      return '<div class="gm-row-item">' +
        '<span>' + escapeHtml(ch.name || ch.channel_id) +
          ' <span class="gm-hint-inline gm-mono">' + escapeHtml(ch.channel_id) + '</span></span>' +
        '<button type="button" class="btn btn-sm" data-channel-unarchive="' + escapeHtml(ch.channel_id) + '">取消归档</button>' +
      '</div>';
    }).join('');
  }

  function openChannelModal(mode, channelId) {
    state.channelModalMode = mode === 'manage' ? 'manage' : 'create';
    state.channelModalChannelId = mode === 'manage'
      ? String(channelId || state.activeChannelId || '')
      : '';
    var titleEl = el('channel-modal-title');
    var createSection = el('channel-create-section');
    var manageSection = el('channel-manage-section');
    var archivedSection = el('channel-archived-section');
    if (titleEl) {
      titleEl.textContent = state.channelModalMode === 'create' ? '新建文字频道' : '频道管理';
    }
    if (createSection) { createSection.hidden = state.channelModalMode !== 'create'; }
    if (manageSection) { manageSection.hidden = state.channelModalMode !== 'manage'; }
    if (archivedSection) { archivedSection.hidden = state.channelModalMode !== 'manage'; }
    if (el('btn-channel-create')) { el('btn-channel-create').hidden = state.channelModalMode !== 'create'; }
    if (el('btn-channel-save')) { el('btn-channel-save').hidden = state.channelModalMode !== 'manage'; }
    if (state.channelModalMode === 'create') {
      if (el('channel-create-name')) { el('channel-create-name').value = ''; }
      if (el('channel-create-topic')) { el('channel-create-topic').value = ''; }
    } else {
      var ch = findChannel(state.channelModalChannelId);
      if (el('channel-edit-name')) { el('channel-edit-name').value = ch ? (ch.name || '') : ''; }
      if (el('channel-edit-topic')) { el('channel-edit-topic').value = ch ? (ch.topic || '') : ''; }
      if (el('channel-edit-id')) { el('channel-edit-id').textContent = state.channelModalChannelId; }
      var archiveBtn = el('btn-channel-archive-toggle');
      if (archiveBtn) {
        var isGeneral = state.channelModalChannelId === 'general';
        archiveBtn.disabled = isGeneral;
        archiveBtn.textContent = ch && ch.archived ? '取消归档' : '归档频道';
        archiveBtn.title = isGeneral ? '综合频道不能归档' : '';
      }
      renderArchivedList();
    }
    if (deps && typeof deps.openModal === 'function') { deps.openModal('channel-modal'); }
  }

  function closeChannelModal() {
    if (deps && typeof deps.closeModal === 'function') { deps.closeModal('channel-modal'); }
  }

  function afterChannelMutation() {
    return loadChannels({ reloadMessages: true });
  }

  function createChannelFromModal() {
    var name = (el('channel-create-name') && el('channel-create-name').value || '').trim();
    var topic = (el('channel-create-topic') && el('channel-create-topic').value || '').trim();
    if (!name || name.length > 60) {
      showError('频道名称长度必须在 1..60 个字符之间。');
      return;
    }
    if (topic.length > 200) {
      showError('频道主题最多 200 个字符。');
      return;
    }
    var args = { space_id: state.spaceId, name: name };
    if (topic) { args.topic = topic; }
    var head = baseHeadId();
    if (head) { args.base_head_id = head; }
    call('create_channel', args).then(function (res) {
      if (!res || res.success === false) {
        showError(errorText(res, '创建频道失败'));
        return;
      }
      closeChannelModal();
      toast('已创建频道：' + name);
      var createdId = res.channel && res.channel.channel_id ? res.channel.channel_id : '';
      afterChannelMutation().then(function () {
        if (createdId && deps && typeof deps.onRequestView === 'function') {
          deps.onRequestView('chat:' + createdId);
        }
      });
    }).catch(function (err) {
      showError('创建频道失败：' + String(err && err.message ? err.message : err));
    });
  }

  function updateChannelFromModal(patch) {
    var cid = state.channelModalChannelId;
    if (!cid) { return; }
    var args = { space_id: state.spaceId, channel_id: cid };
    Object.keys(patch || {}).forEach(function (key) { args[key] = patch[key]; });
    var head = baseHeadId();
    if (head) { args.base_head_id = head; }
    call('update_channel', args).then(function (res) {
      if (!res || res.success === false) {
        showError(errorText(res, '更新频道失败'));
        return;
      }
      closeChannelModal();
      toast('已更新频道');
      afterChannelMutation();
    }).catch(function (err) {
      showError('更新频道失败：' + String(err && err.message ? err.message : err));
    });
  }

  function saveChannelFromModal() {
    var name = (el('channel-edit-name') && el('channel-edit-name').value || '').trim();
    var topic = (el('channel-edit-topic') && el('channel-edit-topic').value || '').trim();
    if (!name || name.length > 60) {
      showError('频道名称长度必须在 1..60 个字符之间。');
      return;
    }
    if (topic.length > 200) {
      showError('频道主题最多 200 个字符。');
      return;
    }
    updateChannelFromModal({ name: name, topic: topic });
  }

  function toggleArchiveFromModal() {
    var cid = state.channelModalChannelId;
    if (!cid || cid === 'general') { return; }
    var ch = findChannel(cid);
    var nextArchived = !(ch && ch.archived);
    var message = nextArchived
      ? '归档频道「' + (ch ? ch.name : cid) + '」？归档后普通导航隐藏它，历史消息仍可阅读，之后可取消归档。'
      : '取消归档频道「' + (ch ? ch.name : cid) + '」？';
    var confirmPromise = deps && typeof deps.confirmAction === 'function'
      ? deps.confirmAction(message, false)
      : Promise.resolve(true);
    confirmPromise.then(function (ok) {
      if (!ok) { return; }
      updateChannelFromModal({ archived: nextArchived });
    });
  }

  // ── 事件绑定 ──────────────────────────────────────────────────────────

  function bindEvents() {
    if (bound) { return; }
    bound = true;

    var input = el('chat-input');
    if (input) {
      var resizeInput = function () {
        input.style.height = 'auto';
        input.style.height = Math.min(160, Math.max(24, input.scrollHeight)) + 'px';
        syncSendButtonState();
      };
      input.addEventListener('compositionstart', function () { state.isComposing = true; });
      input.addEventListener('compositionend', function () { state.isComposing = false; });
      input.addEventListener('input', resizeInput);
      input.addEventListener('keydown', function (ev) {
        if (ev.key === 'Enter' && !ev.shiftKey && !state.isComposing && !ev.isComposing && ev.keyCode !== 229) {
          ev.preventDefault();
          sendCurrent();
          input.style.height = 'auto';
          syncSendButtonState();
        }
      });
      input.addEventListener('paste', function (ev) {
        var dt = ev.clipboardData;
        if (!dt || !dt.items || !state.spaceId || input.disabled) { return; }
        var files = [];
        for (var i = 0; i < dt.items.length; i += 1) {
          var item = dt.items[i];
          if (item && item.kind === 'file') {
            var file = item.getAsFile && item.getAsFile();
            if (file) { files.push(file); }
          }
        }
        if (files.length) {
          ev.preventDefault();
          handleFiles(files);
        }
      });
    }
    var sendBtn = el('btn-chat-send');
    if (sendBtn) { sendBtn.addEventListener('click', sendCurrent); }
    var emojiBtn = el('btn-chat-emoji');
    if (emojiBtn) {
      emojiBtn.addEventListener('click', function (ev) {
        ev.stopPropagation();
        if (emojiBtn.disabled) { return; }
        openComposerEmojiPopover(emojiBtn);
      });
    }
    var attachBtn = el('btn-chat-attach');
    var fileInput = el('chat-file-input');
    var mediaInput = el('chat-media-input');
    var docInput = el('chat-doc-input');
    if (attachBtn) {
      attachBtn.addEventListener('click', function (ev) {
        ev.stopPropagation();
        if (attachBtn.disabled) { return; }
        toggleAttachMenu(attachBtn);
      });
    }
    if (fileInput) {
      fileInput.addEventListener('change', function () { handleFiles(fileInput.files); });
    }
    if (mediaInput) {
      mediaInput.addEventListener('change', function () { handleFiles(mediaInput.files); });
    }
    if (docInput) {
      docInput.addEventListener('change', function () { handleFiles(docInput.files); });
    }
    var attachMenu = el('chat-attach-menu');
    if (attachMenu) {
      attachMenu.addEventListener('click', function (ev) {
        var target = ev.target;
        if (!target || typeof target.closest !== 'function') { return; }
        var item = target.closest('[data-attach-pick]');
        if (!item) { return; }
        var pick = item.getAttribute('data-attach-pick');
        closeAttachMenu();
        if (pick === 'media' && mediaInput) {
          mediaInput.click();
        } else if (pick === 'file' && docInput) {
          docInput.click();
        }
      });
    }
    var chatSurface = el('chat-surface');
    var dropOverlay = el('chat-drop-overlay');
    if (chatSurface && dropOverlay) {
      var hasFilesDrag = function (ev) {
        var types = ev.dataTransfer && ev.dataTransfer.types;
        if (!types) { return false; }
        return Array.prototype.indexOf.call(types, 'Files') >= 0;
      };
      chatSurface.addEventListener('dragenter', function (ev) {
        if (!hasFilesDrag(ev) || !state.spaceId) { return; }
        ev.preventDefault();
        dragCounter += 1;
        dropOverlay.hidden = false;
      });
      chatSurface.addEventListener('dragover', function (ev) {
        if (!hasFilesDrag(ev) || !state.spaceId) { return; }
        ev.preventDefault();
      });
      chatSurface.addEventListener('dragleave', function (ev) {
        if (!hasFilesDrag(ev)) { return; }
        dragCounter = Math.max(0, dragCounter - 1);
        if (dragCounter === 0) { dropOverlay.hidden = true; }
      });
      chatSurface.addEventListener('drop', function (ev) {
        if (!hasFilesDrag(ev) || !state.spaceId) { return; }
        ev.preventDefault();
        dragCounter = 0;
        dropOverlay.hidden = true;
        var ch = findChannel(state.activeChannelId);
        if (ch && ch.archived) { return; }
        if (ev.dataTransfer && ev.dataTransfer.files && ev.dataTransfer.files.length) {
          handleFiles(ev.dataTransfer.files);
        }
      });
    }
    var manageBtn = el('btn-chat-manage');
    if (manageBtn) {
      manageBtn.addEventListener('click', function () {
        openChannelModal('manage', state.activeChannelId);
      });
    }
    var archivedBtn = el('btn-chat-archived');
    if (archivedBtn) {
      archivedBtn.addEventListener('click', function () {
        openChannelModal('manage', state.activeChannelId);
      });
    }
    var messagesBox = el('chat-messages');
    if (messagesBox) {
      messagesBox.addEventListener('click', function (ev) {
        var target = ev.target;
        if (!target || typeof target.closest !== 'function') { return; }
        var jumpBtn = target.closest('[data-chat-jump]');
        if (jumpBtn) {
          jumpToMessage(jumpBtn.getAttribute('data-chat-jump') || '');
          return;
        }
        var reactBtn = target.closest('[data-chat-react]');
        if (reactBtn) {
          toggleReaction(
            reactBtn.getAttribute('data-chat-react-msg') || '',
            reactBtn.getAttribute('data-chat-react') || ''
          );
          return;
        }
        var emojiMenuBtn = target.closest('[data-chat-emoji-menu]');
        if (emojiMenuBtn) {
          ev.stopPropagation();
          openEmojiPopover(emojiMenuBtn.getAttribute('data-chat-emoji-menu') || '', emojiMenuBtn);
          return;
        }
        var copyBtn = target.closest('[data-chat-copy-msg]');
        if (copyBtn) {
          copyMessageText(copyBtn.getAttribute('data-chat-copy-msg') || '');
          return;
        }
        var replyBtn = target.closest('[data-chat-reply]');
        if (replyBtn) {
          setReplyTo(replyBtn.getAttribute('data-chat-reply') || '');
          return;
        }
        var lightboxBtn = target.closest('[data-chat-lightbox]');
        if (lightboxBtn) {
          openLightbox(lightboxBtn.getAttribute('data-chat-lightbox') || '');
          return;
        }
        var fetchBtn = target.closest('[data-chat-fetch]');
        if (fetchBtn) {
          fetchAttachment(fetchBtn.getAttribute('data-chat-fetch') || '');
          return;
        }
        var saveBtn = target.closest('[data-chat-save]');
        if (saveBtn) {
          saveAttachment(saveBtn.getAttribute('data-chat-save') || '');
          return;
        }
        if (target.closest('#btn-chat-load-earlier')) {
          loadMessages({ reset: false });
        }
      });
    }
    var emojiPop = el('chat-emoji-popover');
    if (emojiPop) {
      emojiPop.addEventListener('click', function (ev) {
        var target = ev.target;
        if (!target || typeof target.closest !== 'function') { return; }
        var insertBtn = target.closest('[data-chat-insert-emoji]');
        if (insertBtn) {
          insertEmojiAtCursor(insertBtn.getAttribute('data-chat-insert-emoji') || '');
          return;
        }
        var reactBtn = target.closest('[data-chat-react]');
        if (reactBtn) {
          toggleReaction(
            reactBtn.getAttribute('data-chat-react-msg') || '',
            reactBtn.getAttribute('data-chat-react') || ''
          );
        }
      });
    }
    var lightbox = el('chat-lightbox');
    if (lightbox) {
      lightbox.addEventListener('click', function (ev) {
        var target = ev.target;
        if (!target || typeof target.closest !== 'function') { return; }
        if (target.closest('#btn-chat-lightbox-save')) {
          if (lightboxSha) { saveAttachment(lightboxSha); }
          return;
        }
        if (target.closest('#btn-chat-lightbox-close') || target.getAttribute('data-lightbox-close') === 'true') {
          closeLightbox();
        }
      });
    }
    document.addEventListener('click', function (ev) {
      var target = ev.target;
      var pop = el('chat-emoji-popover');
      if (pop && !pop.hidden) {
        var insideEmoji = target && typeof target.closest === 'function' && (
          target.closest('#chat-emoji-popover') ||
          target.closest('[data-chat-emoji-menu]') ||
          target.closest('#btn-chat-emoji')
        );
        if (!insideEmoji) { hideEmojiPopover(); }
      }
      var menu = el('chat-attach-menu');
      if (menu && !menu.hidden) {
        var insideMenu = target && typeof target.closest === 'function' && (
          target.closest('#chat-attach-menu') ||
          target.closest('#btn-chat-attach')
        );
        if (!insideMenu) { closeAttachMenu(); }
      }
    });
    document.addEventListener('keydown', function (ev) {
      if (ev.key === 'Escape') {
        if (lightboxSha) {
          closeLightbox();
          ev.stopPropagation();
          return;
        }
        hideEmojiPopover();
        closeAttachMenu();
      }
    });
    var replyBar = el('chat-reply-bar');
    if (replyBar) {
      replyBar.addEventListener('click', function (ev) {
        var target = ev.target;
        if (target && typeof target.closest === 'function' && target.closest('#btn-chat-cancel-reply')) {
          state.replyTo = '';
          renderReplyBar();
        }
      });
    }
    var attachmentBar = el('chat-attachment-bar');
    if (attachmentBar) {
      attachmentBar.addEventListener('click', function (ev) {
        var target = ev.target;
        if (!target || typeof target.closest !== 'function') { return; }
        var cancelBtn = target.closest('[data-chat-cancel-upload]');
        if (cancelBtn) {
          cancelUpload(cancelBtn.getAttribute('data-chat-cancel-upload') || '');
          return;
        }
        var removeBtn = target.closest('[data-chat-remove-attachment]');
        if (removeBtn) {
          var index = Number(removeBtn.getAttribute('data-chat-remove-attachment'));
          if (isFinite(index) && index >= 0 && index < state.pendingAttachments.length) {
            revokeItemUrls(state.pendingAttachments[index]);
            state.pendingAttachments.splice(index, 1);
            renderAttachmentBar();
          }
        }
      });
    }

    var createBtn = el('btn-channel-create');
    if (createBtn) { createBtn.addEventListener('click', createChannelFromModal); }
    var saveBtn2 = el('btn-channel-save');
    if (saveBtn2) { saveBtn2.addEventListener('click', saveChannelFromModal); }
    var archiveBtn2 = el('btn-channel-archive-toggle');
    if (archiveBtn2) { archiveBtn2.addEventListener('click', toggleArchiveFromModal); }
    var closeBtn = el('btn-close-channel');
    if (closeBtn) { closeBtn.addEventListener('click', closeChannelModal); }
    var cancelBtn = el('btn-cancel-channel');
    if (cancelBtn) { cancelBtn.addEventListener('click', closeChannelModal); }
    var archivedList = el('channel-archived-list');
    if (archivedList) {
      archivedList.addEventListener('click', function (ev) {
        var target = ev.target;
        if (!target || typeof target.closest !== 'function') { return; }
        var btn = target.closest('[data-channel-unarchive]');
        if (!btn) { return; }
        var cid = btn.getAttribute('data-channel-unarchive') || '';
        if (!cid) { return; }
        call('update_channel', (function () {
          var args = { space_id: state.spaceId, channel_id: cid, archived: false };
          var head = baseHeadId();
          if (head) { args.base_head_id = head; }
          return args;
        })()).then(function (res) {
          if (!res || res.success === false) {
            showError(errorText(res, '取消归档失败'));
            return;
          }
          toast('已取消归档');
          renderArchivedList();
          afterChannelMutation();
        }).catch(function (err) {
          showError('取消归档失败：' + String(err && err.message ? err.message : err));
        });
      });
    }
  }

  window.GroupMeshChat = {
    init: function (injected) {
      deps = injected || {};
      bindEvents();
    },
    setSpaceContext: setSpaceContext,
    setActiveChannel: setActiveChannel,
    getChannels: function () { return state.channels.slice(); },
    hasLoadedChannels: function () { return state.channelsLoaded; },
    hasChannel: function (channelId) { return Boolean(findChannel(String(channelId || ''))); },
    isUsableChannel: isUsableChannel,
    canManageChannels: function () { return state.canManage; },
    getActiveChannelId: function () { return state.activeChannelId; },
    currentChannel: function () { return findChannel(state.activeChannelId); },
    openCreateChannelDialog: function () { openChannelModal('create', ''); },
    openChannelModal: openChannelModal,
    refreshFromChannels: function () { return loadChannels({ reloadMessages: true }); },
    reloadMessages: function () { return loadMessages({ reset: true }); },
    rerenderMessages: function () { renderMessages(); },
    setVisible: function (visible) {
      state.visible = Boolean(visible);
      if (state.visible) { markReadIfVisible(); }
    },
    stopPolling: function () {
      stopAllFetchTimers();
      closeLightbox();
      closeAttachMenu();
      hideEmojiPopover();
      state.pendingAttachments.forEach(revokeItemUrls);
      state.uploads.forEach(function (task) {
        task.aborted = true;
        revokeItemUrls(task);
      });
    },
    escapeHtml: escapeHtml,
    sanitizeUrl: sanitizeUrl,
    safeUrl: sanitizeUrl,
    sanitizePreviewUrl: sanitizePreviewUrl,
    sanitizeMediaUrl: sanitizeMediaUrl,
    classifyAttachment: classifyAttachment,
    formatDuration: formatDuration,
    renderMessageBody: renderMessageBody,
    renderMessageBodyHtml: renderMessageBody,
    renderBodyHtml: renderMessageBody,
    renderMessage: renderMessage,
    renderMessageHtml: renderMessage,
    isImagePreviewMime: isImagePreviewMime,
    isVideoPreviewMime: isVideoPreviewMime
  };
})();
