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
  var TEXT_PREVIEW_EXTS = {
    '.txt': true, '.md': true, '.markdown': true, '.json': true, '.csv': true,
    '.log': true, '.yaml': true, '.yml': true, '.ini': true, '.toml': true,
    '.cfg': true, '.conf': true
  };
  var TEXT_PREVIEW_MAX_BYTES = 512 * 1024;
  var AUDIO_EXTS = {
    '.mp3': true, '.wav': true, '.flac': true, '.ogg': true, '.m4a': true,
    '.opus': true, '.aac': true, '.wma': true
  };
  var TIER1_IMAGE_MAX_BYTES = 10 * 1024 * 1024;
  var THUMB_MAX_DIM = 320;
  var THUMB_MAX_BYTES = 24 * 1024;
  var VIDEO_META_TIMEOUT_MS = 6000;
  var VIDEO_SPEEDS = [0.75, 1, 1.25, 1.5, 2];
  var VIDEO_CONTROLS_HIDE_MS = 2500;
  var RECENT_EMOJIS_KEY = 'gm_recent_emojis_v1';
  var MAX_RECENT_EMOJIS = 24;
  var MAX_ATTACHMENTS = 4;
  var MAX_BODY_CHARS = 4000;
  var MAX_BODY_BYTES = 16384;
  var DEFAULT_CHUNK_SIZE = 262144;
  var GROUP_WINDOW_SECONDS = 300;
  function cpsToEmojis(list) {
    return list.map(function (cps) { return String.fromCodePoint.apply(null, cps); });
  }
  var QUICK_REACTIONS = cpsToEmojis([
    [0x1F44D], [0x2764, 0xFE0F], [0x1F602], [0x1F525], [0x1F440]
  ]);
  var EMOJI_CATEGORIES = [
    { id: 'recent', label: '最近使用', icon: 'clock', emojis: [] },
    {
      id: 'smileys', label: '笑脸与表情', icon: 'smile',
      emojis: cpsToEmojis([
        [0x1F600], [0x1F603], [0x1F604], [0x1F601], [0x1F606], [0x1F605], [0x1F923], [0x1F602],
        [0x1F642], [0x1F643], [0x1F609], [0x1F60A], [0x1F607], [0x1F970], [0x1F60D], [0x1F929],
        [0x1F618], [0x1F617], [0x1F61A], [0x1F60B], [0x1F61B], [0x1F61C], [0x1F92A], [0x1F61D],
        [0x1F911], [0x1F917], [0x1F92D], [0x1F92B], [0x1F914], [0x1F910], [0x1F928], [0x1F610],
        [0x1F611], [0x1F636], [0x1F60F], [0x1F612], [0x1F644], [0x1F62C], [0x1F60C], [0x1F614],
        [0x1F62A], [0x1F924], [0x1F634], [0x1F637], [0x1F912], [0x1F975], [0x1F976], [0x1F635],
        [0x1F92F], [0x1F973], [0x1F60E], [0x1F913], [0x1F615], [0x1F62E], [0x1F632], [0x1F633],
        [0x1F97A], [0x1F622], [0x1F62D], [0x1F621]
      ])
    },
    {
      id: 'people', label: '手势与人物', icon: 'user',
      emojis: cpsToEmojis([
        [0x1F44D], [0x1F44E], [0x1F44F], [0x1F64C], [0x1F450], [0x1F932], [0x1F91D], [0x1F64F],
        [0x270C, 0xFE0F], [0x1F91E], [0x1F91F], [0x1F918], [0x1F44C], [0x1F90F], [0x1F448], [0x1F449],
        [0x1F446], [0x1F447], [0x261D, 0xFE0F], [0x270B], [0x1F44B], [0x1F919], [0x1F4AA], [0x1F440],
        [0x1F441, 0xFE0F], [0x1F442], [0x1F443], [0x1F444], [0x1F48B], [0x1F47B], [0x1F480], [0x1F47D],
        [0x1F916], [0x1F4A9], [0x1FAE1], [0x1F921], [0x1F648], [0x1F649], [0x1F64A], [0x1F64B]
      ])
    },
    {
      id: 'nature', label: '动物与自然', icon: 'sun',
      emojis: cpsToEmojis([
        [0x1F436], [0x1F431], [0x1F42D], [0x1F439], [0x1F430], [0x1F98A], [0x1F43B], [0x1F43C],
        [0x1F428], [0x1F42F], [0x1F981], [0x1F42E], [0x1F437], [0x1F438], [0x1F435], [0x1F427],
        [0x1F424], [0x1F986], [0x1F989], [0x1F98B], [0x1F422], [0x1F419], [0x1F42C], [0x1F433],
        [0x1F338], [0x1F339], [0x1F33B], [0x1F337], [0x1F340], [0x1F33F], [0x1F341], [0x1F334],
        [0x2600, 0xFE0F], [0x1F319], [0x1F308], [0x2744, 0xFE0F]
      ])
    },
    {
      id: 'food', label: '食物与饮品', icon: 'star',
      emojis: cpsToEmojis([
        [0x1F34E], [0x1F34A], [0x1F34B], [0x1F34C], [0x1F349], [0x1F347], [0x1F353], [0x1F351],
        [0x1F352], [0x1F96D], [0x1F34D], [0x1F951], [0x1F35E], [0x1F950], [0x1F355], [0x1F354],
        [0x1F35F], [0x1F32D], [0x1F35C], [0x1F35B], [0x1F363], [0x1F371], [0x1F35A], [0x1F95F],
        [0x1F366], [0x1F370], [0x1F382], [0x1F369], [0x1F36A], [0x2615], [0x1F375], [0x1F9CB]
      ])
    },
    {
      id: 'activities', label: '游戏与活动', icon: 'rocket',
      emojis: cpsToEmojis([
        [0x1F3AE], [0x1F579, 0xFE0F], [0x1F3B2], [0x1F9E9], [0x265F, 0xFE0F], [0x1F3AF], [0x1F3C6], [0x1F947],
        [0x1F948], [0x1F949], [0x26BD], [0x1F3C0], [0x1F3C8], [0x26BE], [0x1F3BE], [0x1F3D0],
        [0x1F3D3], [0x1F3B8], [0x1F3B9], [0x1F3A7], [0x1F3A4], [0x1F3B5], [0x1F3AC], [0x1F3A8],
        [0x1F389], [0x1F38A], [0x1F388], [0x1F381], [0x1F380], [0x1F680], [0x2708, 0xFE0F], [0x1F3D5, 0xFE0F]
      ])
    },
    {
      id: 'symbols', label: '符号与物品', icon: 'heart',
      emojis: cpsToEmojis([
        [0x2764, 0xFE0F], [0x1F9E1], [0x1F49B], [0x1F49A], [0x1F499], [0x1F49C], [0x1F90D], [0x1F5A4],
        [0x1F494], [0x1F495], [0x1F496], [0x1F525], [0x2728], [0x2B50], [0x1F31F], [0x26A1],
        [0x1F4AF], [0x1F4A5], [0x1F4AB], [0x1F4A4], [0x1F4A1], [0x1F4CC], [0x1F514], [0x1F4AC],
        [0x1F4AD], [0x2705], [0x274C], [0x26A0, 0xFE0F], [0x2753], [0x2757], [0x1F4BB], [0x1F4F1],
        [0x1F4F7], [0x1F512], [0x1F511], [0x1F4DA], [0x1F4DD], [0x1F4CE], [0x1F4E6], [0x1F6E0, 0xFE0F]
      ])
    }
  ];

  var deps = null;
  var bound = false;
  var emojiPopoverMsgId = '';
  var emojiPopoverMode = 'react';
  var emojiPopoverTab = 'emoji';
  var emojiActiveCat = 'smileys';
  var emojiScrollLockUntil = 0;
  var stickerPacks = [];
  var stickerSelectedPackId = '';
  var stickerPacksLoaded = false;
  var stickerPacksLoading = false;
  var stickerPacksError = '';
  var stickerPacksUnsupported = false;
  var stickerFetchSeq = 0;
  var dragCounter = 0;
  var lightboxSha = '';
  var sharedLightbox = null;
  var sharedLightboxOverlay = null;
  var sharedLightboxItems = [];
  var sharedLightboxSaveBtn = null;
  var origBridgeOriginalUrl = null;
  var fallbackLightboxEl = null;
  var textPreviewState = {
    sha: '',
    text: '',
    truncated: false,
    seq: 0,
    controller: null
  };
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
    if (typeof window !== 'undefined' && window.Icons && typeof window.Icons.html === 'function') {
      return window.Icons.html('icon:' + clean, extraClass || '');
    }
    var cls = extraClass ? ('obx-icon ' + escapeHtml(extraClass)) : 'obx-icon';
    return '<svg class="' + cls + '" aria-hidden="true"><use href="#' + escapeHtml(clean) + '"></use></svg>';
  }

  function minimizeIconSvg() {
    var fromSprite = iconSvg('minimize-2');
    if (fromSprite) { return fromSprite; }
    return '<svg class="obx-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor"' +
      ' stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' +
      '<polyline points="4 14 10 14 10 20"></polyline>' +
      '<polyline points="20 10 14 10 14 4"></polyline>' +
      '<line x1="14" y1="10" x2="21" y2="3"></line>' +
      '<line x1="3" y1="21" x2="10" y2="14"></line>' +
      '</svg>';
  }

  function isStickerAttachment(att) {
    if (!att) { return false; }
    var name = String(att.name || '');
    var mime = String(att.mime || '').toLowerCase().split(';')[0].trim();
    return name.indexOf('__sticker__') === 0 && isImagePreviewMime(mime);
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

  function isTextPreviewableAttachment(att) {
    if (!att) { return false; }
    var ext = extractFileExt(String(att.name || ''));
    return Boolean(ext && Object.prototype.hasOwnProperty.call(TEXT_PREVIEW_EXTS, ext));
  }

  function sanitizeTextBlobUrl(raw) {
    if (typeof raw !== 'string') { return ''; }
    var value = raw.trim();
    if (!value || /[\u0000-\u001f\u007f]/.test(value)) { return ''; }
    if (value.charAt(0) === '/') {
      return value.charAt(1) === '/' ? '' : value;
    }
    if (/^https?:\/\//i.test(value)) { return value; }
    if (/^data:text\/plain(?:;[a-z0-9._+-]+=[^;,]+)*(?:;base64)?,/i.test(value)) {
      return value;
    }
    return '';
  }

  function buildChatBlobUrl(spaceId, sha) {
    return '/api/group-mesh/chat-blob/' +
      encodeURIComponent(String(spaceId || '')) + '/' +
      encodeURIComponent(String(sha || ''));
  }

  function countTextLines(text) {
    if (!text) { return 0; }
    var lines = String(text).split(/\r\n|\r|\n/);
    if (lines.length > 1 && lines[lines.length - 1] === '') {
      lines.pop();
    }
    return lines.length;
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

  function formatTimeSec(sec) {
    var value = Number(sec);
    if (!isFinite(value) || value < 0) { return '00:00'; }
    var totalSec = Math.floor(value);
    var hours = Math.floor(totalSec / 3600);
    var mins = Math.floor((totalSec % 3600) / 60);
    var secs = totalSec % 60;
    if (hours > 0) {
      return hours + ':' + pad2(mins) + ':' + pad2(secs);
    }
    return pad2(mins) + ':' + pad2(secs);
  }

  function renderVideoPlayerHtml(videoUrl, thumbUrl, name, sha, durationText) {
    var totalLabel = durationText || '00:00';
    var speedItems = VIDEO_SPEEDS.map(function (spd) {
      var label = spd + 'x';
      var activeCls = spd === 1 ? ' is-active' : '';
      return '<button type="button" class="gm-vp-speed-opt' + activeCls + '"' +
        ' data-vp-speed="' + escapeHtml(String(spd)) + '" role="menuitemradio"' +
        ' aria-checked="' + (spd === 1 ? 'true' : 'false') + '">' + escapeHtml(label) + '</button>';
    }).join('');
    return (
      '<div class="gm-media-video-wrap gm-vplayer" data-vp-sha="' + escapeHtml(sha) + '"' +
        ' aria-label="视频播放器：' + escapeHtml(name) + '">' +
        '<video class="gm-chat-video gm-vplayer-video" playsinline preload="metadata"' +
          ' src="' + escapeHtml(videoUrl) + '"' +
          (thumbUrl ? (' poster="' + escapeHtml(thumbUrl) + '"') : '') + '></video>' +
        (sha
          ? '<div class="gm-vp-top-actions">' +
              '<button type="button" class="gm-vp-save-btn" data-chat-save="' + escapeHtml(sha) + '"' +
                ' title="保存到本地" aria-label="保存到本地">' +
                iconSvg('download') + '<span>保存</span>' +
              '</button>' +
            '</div>'
          : '') +
        '<button type="button" class="gm-vp-center-btn" data-vp-action="toggle"' +
          ' title="播放" aria-label="播放">' +
          '<span class="gm-vp-center-play">' + iconSvg('play', 'gm-media-play-glyph') + '</span>' +
          '<span class="gm-vp-center-replay">' + iconSvg('rotate-cw') + '</span>' +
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
                '<span class="gm-vp-ic-play">' + iconSvg('play') + '</span>' +
                '<span class="gm-vp-ic-pause">' + iconSvg('pause') + '</span>' +
                '<span class="gm-vp-ic-replay">' + iconSvg('rotate-cw') + '</span>' +
              '</button>' +
              '<span class="gm-vp-time">' +
                '<span class="gm-vp-cur">00:00</span>' +
                '<span class="gm-vp-sep">/</span>' +
                '<span class="gm-vp-dur">' + escapeHtml(totalLabel) + '</span>' +
              '</span>' +
            '</div>' +
            '<div class="gm-vp-right">' +
              '<div class="gm-vp-vol-wrap">' +
                '<button type="button" class="gm-vp-btn gm-vp-mute-btn" data-vp-action="mute"' +
                  ' title="静音" aria-label="静音">' +
                  '<span class="gm-vp-ic-vol-high">' + iconSvg('volume-2') + '</span>' +
                  '<span class="gm-vp-ic-vol-low">' + iconSvg('volume-1') + '</span>' +
                  '<span class="gm-vp-ic-vol-mute">' + iconSvg('volume-x') + '</span>' +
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
                '<span class="gm-vp-ic-fs-enter">' + iconSvg('maximize-2') + '</span>' +
                '<span class="gm-vp-ic-fs-exit">' + minimizeIconSvg() + '</span>' +
              '</button>' +
            '</div>' +
          '</div>' +
        '</div>' +
      '</div>'
    );
  }

  function classifyAttachment(att) {
    var mime = String(att && att.mime ? att.mime : '').toLowerCase().split(';')[0].trim();
    var name = String(att && att.name ? att.name : '');
    var ext = extractFileExt(name);
    var size = Number(att && att.size ? att.size : 0);
    if (isImagePreviewMime(mime)) {
      if (String(name).indexOf('__sticker__') === 0) {
        return { tier: 1, category: 'sticker', ext: ext, icon: 'star', badge: '' };
      }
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

    // Tier 1：透明贴纸（__sticker__*）与小图片 / GIF（<= 10 MiB）
    if (info.tier === 1) {
      var isSticker = isStickerAttachment(attachment);
      var inlineUrl = code === 'cached' ? sanitizePreviewUrl(entry && entry.url) : '';
      var collectBtn = sha
        ? '<button type="button" class="gm-media-collect-btn" data-chat-collect-sticker="' + escapeHtml(sha) + '"' +
            ' title="' + (isSticker ? '收藏到表情包' : '收藏为表情包') + '"' +
            ' aria-label="' + (isSticker ? '收藏到表情包' : '收藏为表情包') + '">' +
            iconSvg('star') +
          '</button>'
        : '';
      if (isSticker) {
        if (inlineUrl) {
          return (
            '<div class="gm-media-tier1 gm-media-sticker-wrap" data-attachment-sha="' + escapeHtml(sha) + '" data-tier="1" data-sticker="1">' +
              '<img class="gm-media-sticker" src="' + escapeHtml(inlineUrl) + '" alt="表情贴纸" loading="lazy">' +
              collectBtn +
            '</div>'
          );
        }
        if (code === 'failed') {
          return (
            '<div class="gm-media-tier1 gm-media-sticker-wrap is-failed" data-attachment-sha="' + escapeHtml(sha) + '" data-tier="1" data-sticker="1">' +
              '<button type="button" class="gm-media-sticker-ph is-failed" data-chat-fetch="' + escapeHtml(sha) + '" title="点击重试加载贴纸">' +
                iconSvg('star') +
                '<span>加载失败 · 重试</span>' +
              '</button>' +
            '</div>'
          );
        }
        return (
          '<div class="gm-media-tier1 gm-media-sticker-wrap is-loading" data-attachment-sha="' + escapeHtml(sha) + '" data-tier="1" data-sticker="1">' +
            '<div class="gm-media-sticker-ph">' +
              iconSvg(code === 'fetching' ? 'loader' : 'star', code === 'fetching' ? 'gm-spin' : '') +
              '<span>' + escapeHtml(code === 'fetching' ? attachmentStateLabel(entry, size) : '加载中…') + '</span>' +
            '</div>' +
          '</div>'
        );
      }
      if (inlineUrl) {
        return (
          '<div class="gm-media-tier1" data-attachment-sha="' + escapeHtml(sha) + '" data-tier="1">' +
            '<div class="gm-media-t1-frame">' +
              '<button type="button" class="gm-media-img-btn" data-chat-lightbox="' + escapeHtml(sha) + '"' +
                ' title="查看大图：' + escapeHtml(name) + '">' +
                '<img class="gm-chat-preview gm-media-img" src="' + escapeHtml(inlineUrl) +
                  '" alt="' + escapeHtml(name) + '" loading="lazy">' +
              '</button>' +
              collectBtn +
            '</div>' +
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
                renderVideoPlayerHtml(videoUrl, thumbUrl, name, sha, durationText) +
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
        var previewBtnHtml = isTextPreviewableAttachment(attachment)
          ? ('<button type="button" class="btn btn-sm gm-file-action-btn" data-chat-text-preview="' +
              escapeHtml(sha) + '">' + iconSvg('file-text') + '<span>预览</span></button>')
          : '';
        actionHtml = previewBtnHtml +
          '<button type="button" class="btn btn-sm gm-file-action-btn" data-chat-save="' +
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

  var chatPinToBottom = true;
  var activeScrollAnchor = null;
  var suppressScrollTrack = false;
  var feedResizeObserver = null;

  function withSuppressedScrollTrack(fn) {
    suppressScrollTrack = true;
    try {
      fn();
    } finally {
      if (typeof window.requestAnimationFrame === 'function') {
        window.requestAnimationFrame(function () { suppressScrollTrack = false; });
      } else {
        suppressScrollTrack = false;
      }
    }
  }

  function findMessageNode(box, msgId) {
    if (!box || !msgId) { return null; }
    var nodes = box.querySelectorAll('.gm-chat-msg[data-msg-id]');
    for (var i = 0; i < nodes.length; i += 1) {
      if (nodes[i].getAttribute('data-msg-id') === msgId) { return nodes[i]; }
    }
    return null;
  }

  function captureScrollAnchor(box) {
    if (!box) { return null; }
    var boxRect = box.getBoundingClientRect();
    var nodes = box.querySelectorAll('.gm-chat-msg[data-msg-id]');
    for (var i = 0; i < nodes.length; i += 1) {
      var rect = nodes[i].getBoundingClientRect();
      if (rect.bottom >= boxRect.top + 4) {
        return {
          msgId: nodes[i].getAttribute('data-msg-id') || '',
          offsetTop: rect.top - boxRect.top
        };
      }
    }
    return null;
  }

  function applyScrollAnchor(box, anchor) {
    if (!box || !anchor || !anchor.msgId) { return false; }
    var node = findMessageNode(box, anchor.msgId);
    if (!node) { return false; }
    var boxRect = box.getBoundingClientRect();
    var nodeRect = node.getBoundingClientRect();
    var delta = (nodeRect.top - boxRect.top) - anchor.offsetTop;
    if (Math.abs(delta) >= 1) {
      withSuppressedScrollTrack(function () {
        box.scrollTop = Math.max(0, box.scrollTop + delta);
      });
    }
    return true;
  }

  function observeChatFeedResize(box) {
    if (feedResizeObserver) {
      try { feedResizeObserver.disconnect(); } catch (_e) { /* 忽略 */ }
      feedResizeObserver = null;
    }
    if (!box || typeof window.ResizeObserver !== 'function') { return; }
    var feed = box.querySelector('.gm-chat-feed');
    if (!feed) { return; }
    feedResizeObserver = new window.ResizeObserver(function () {
      if (chatPinToBottom) {
        withSuppressedScrollTrack(function () {
          box.scrollTop = box.scrollHeight;
        });
      } else if (activeScrollAnchor) {
        applyScrollAnchor(box, activeScrollAnchor);
      }
    });
    feedResizeObserver.observe(feed);
  }

  function patchMessageReactionsInDom(msgId) {
    var box = el('chat-messages');
    var msg = findMessageById(msgId);
    if (!box || !msg) { return false; }
    var article = findMessageNode(box, msgId);
    if (!article) { return false; }
    var content = article.querySelector('.gm-chat-msg-content');
    if (!content) { return false; }
    var me = myAccountPub();
    var normalized = normalizeReactions(
      msg.reactions || (msg.local && msg.local.reactions),
      me
    );
    var html = renderReactionsBar(msgId, normalized);
    var existing = content.querySelector('.gm-chat-reactions');
    if (!html) {
      if (existing && existing.parentNode) { existing.parentNode.removeChild(existing); }
      return true;
    }
    var tmp = document.createElement('div');
    tmp.innerHTML = html;
    var nextNode = tmp.firstElementChild;
    if (!nextNode) { return true; }
    if (existing && existing.parentNode) {
      existing.parentNode.replaceChild(nextNode, existing);
    } else {
      content.appendChild(nextNode);
    }
    return true;
  }

  function messagesOnlyReactionsChanged(prevList, nextList) {
    if (!Array.isArray(prevList) || !Array.isArray(nextList)) { return false; }
    if (prevList.length !== nextList.length) { return false; }
    for (var i = 0; i < prevList.length; i += 1) {
      var a = prevList[i];
      var b = nextList[i];
      if (!a || !b) { return false; }
      if (a.msg_id !== b.msg_id || a.body !== b.body || a.reply_to !== b.reply_to) {
        return false;
      }
      var aAtt = Array.isArray(a.attachments) ? a.attachments.length : 0;
      var bAtt = Array.isArray(b.attachments) ? b.attachments.length : 0;
      if (aAtt !== bAtt) { return false; }
    }
    return true;
  }

  function renderMessages() {
    var box = el('chat-messages');
    if (!box) { return; }
    var hadRenderedFeed = Boolean(box.querySelector('.gm-chat-feed'));
    var prevScrollTop = box.scrollTop;
    var anchor = (!chatPinToBottom && hadRenderedFeed) ? captureScrollAnchor(box) : null;
    if (anchor) { activeScrollAnchor = anchor; }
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
    initVideoPlayers(box);
    scheduleMediaTasks();
    observeChatFeedResize(box);
    if (chatPinToBottom) {
      withSuppressedScrollTrack(function () {
        box.scrollTop = box.scrollHeight;
      });
    } else if (hadRenderedFeed) {
      if (!applyScrollAnchor(box, anchor)) {
        withSuppressedScrollTrack(function () {
          box.scrollTop = Math.min(prevScrollTop, Math.max(0, box.scrollHeight - box.clientHeight));
        });
      }
    }
  }

  function initVideoPlayers(root) {
    if (!root || typeof root.querySelectorAll !== 'function') { return; }
    var players = root.querySelectorAll('.gm-vplayer');
    Array.prototype.forEach.call(players, function (player) {
      if (player.getAttribute('data-vp-bound') === '1') { return; }
      player.setAttribute('data-vp-bound', '1');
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
          }, VIDEO_CONTROLS_HIDE_MS);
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
        if (curEl) { curEl.textContent = formatTimeSec(cur); }
        if (isFinite(dur) && dur > 0) {
          if (durEl) { durEl.textContent = formatTimeSec(dur); }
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
          var box = el('chat-messages');
          if (!box || !player.isConnected) { return; }
          var boxRect = box.getBoundingClientRect();
          var pRect = player.getBoundingClientRect();
          var desired = (typeof targetOffset === 'number' && isFinite(targetOffset))
            ? Math.max(16, Math.min(targetOffset, Math.max(16, boxRect.height - Math.min(pRect.height, boxRect.height * 0.6))))
            : Math.max(16, (boxRect.height - pRect.height) / 2);
          var delta = (pRect.top - boxRect.top) - desired;
          if (Math.abs(delta) >= 1) {
            withSuppressedScrollTrack(function () {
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
        var box = el('chat-messages');
        if (box && savedPlayerOffset === null) {
          var boxRect = box.getBoundingClientRect();
          var pRect = player.getBoundingClientRect();
          savedPlayerOffset = pRect.top - boxRect.top;
          chatPinToBottom = false;
          var parentMsg = player.closest ? player.closest('.gm-chat-msg[data-msg-id]') : null;
          if (parentMsg) {
            activeScrollAnchor = {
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
        restoreChatScrollPosition();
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
          if (sha) { saveAttachment(sha); }
        });
      }

      syncVolumeState();
      syncRateState();
      syncPlayState();
    });
  }

  function scrollToBottom() {
    chatPinToBottom = true;
    activeScrollAnchor = null;
    var box = el('chat-messages');
    if (box) {
      withSuppressedScrollTrack(function () {
        box.scrollTop = box.scrollHeight;
      });
    }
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
        var sameChannel = state.loadedKey === (sid + ':' + cid);
        var prevMessages = state.messages;
        state.messages = incoming;
        state.hasMore = Boolean(res.has_more);
        state.nextCursor = res.next_cursor || null;
        state.loadedKey = sid + ':' + cid;
        renderNotices();
        if (sameChannel && messagesOnlyReactionsChanged(prevMessages, incoming)) {
          for (var ri = 0; ri < incoming.length; ri += 1) {
            if (incoming[ri] && incoming[ri].msg_id) {
              patchMessageReactionsInDom(incoming[ri].msg_id);
            }
          }
        } else {
          if (!sameChannel) {
            chatPinToBottom = true;
            activeScrollAnchor = null;
          }
          renderMessages();
          if (!sameChannel) {
            scrollToBottom();
          }
        }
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

  function readRecentEmojis() {
    try {
      if (typeof window === 'undefined' || !window.localStorage) { return []; }
      var raw = window.localStorage.getItem(RECENT_EMOJIS_KEY);
      if (!raw) { return []; }
      var parsed = JSON.parse(raw);
      if (!Array.isArray(parsed)) { return []; }
      return parsed.filter(function (item) {
        return typeof item === 'string' && item.length > 0;
      }).slice(0, MAX_RECENT_EMOJIS);
    } catch (_e) {
      return [];
    }
  }

  function recordRecentEmoji(emoji) {
    if (!emoji) { return; }
    try {
      if (typeof window === 'undefined' || !window.localStorage) { return; }
      var list = readRecentEmojis().filter(function (item) { return item !== emoji; });
      list.unshift(emoji);
      window.localStorage.setItem(RECENT_EMOJIS_KEY, JSON.stringify(list.slice(0, MAX_RECENT_EMOJIS)));
    } catch (_e) {
      /* 忽略 localStorage 不可用或配额限制 */
    }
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
    var pw = pop.offsetWidth || estWidth || 348;
    var ph = pop.offsetHeight || estHeight || 372;
    var left = Math.min(window.innerWidth - pw - 12, Math.max(12, rect.right - pw));
    var top = rect.bottom + 6;
    if (top + ph > window.innerHeight - 12) {
      top = Math.max(12, rect.top - ph - 6);
    }
    pop.style.left = Math.round(left) + 'px';
    pop.style.top = Math.round(top) + 'px';
  }

  function renderEmojiTabContent(pop) {
    var recent = readRecentEmojis();
    var isInsert = emojiPopoverMode === 'insert';
    var sectionsHtml = EMOJI_CATEGORIES.map(function (cat) {
      var list = cat.id === 'recent' ? recent : cat.emojis;
      if (cat.id === 'recent' && !list.length) {
        return (
          '<section class="gm-ep-section" data-ep-section="recent">' +
            '<div class="gm-ep-section-title">' + escapeHtml(cat.label) + '</div>' +
            '<div class="gm-ep-empty-hint">点击常用表情后会自动记入这里</div>' +
          '</section>'
        );
      }
      var btns = list.map(function (emoji) {
        if (isInsert) {
          return '<button type="button" class="gm-emoji-pick-btn"' +
            ' data-chat-insert-emoji="' + escapeHtml(emoji) + '"' +
            ' aria-label="插入 ' + escapeHtml(emoji) + '">' +
            escapeHtml(emoji) +
          '</button>';
        }
        return '<button type="button" class="gm-emoji-pick-btn"' +
          ' data-chat-react="' + escapeHtml(emoji) + '"' +
          ' data-chat-react-msg="' + escapeHtml(emojiPopoverMsgId) + '"' +
          ' aria-label="回应 ' + escapeHtml(emoji) + '">' +
          escapeHtml(emoji) +
        '</button>';
      }).join('');
      return (
        '<section class="gm-ep-section" data-ep-section="' + escapeHtml(cat.id) + '">' +
          '<div class="gm-ep-section-title">' + escapeHtml(cat.label) + '</div>' +
          '<div class="gm-ep-grid">' + btns + '</div>' +
        '</section>'
      );
    }).join('');
    var defaultCat = recent.length ? 'recent' : 'smileys';
    emojiActiveCat = defaultCat;
    var catBtns = EMOJI_CATEGORIES.map(function (cat) {
      var cls = 'gm-ep-cat-btn' + (cat.id === defaultCat ? ' is-active' : '');
      return '<button type="button" class="' + cls + '" data-ep-cat="' + escapeHtml(cat.id) + '"' +
        ' title="' + escapeHtml(cat.label) + '" aria-label="' + escapeHtml(cat.label) + '">' +
        iconSvg(cat.icon) +
      '</button>';
    }).join('');
    return (
      '<div class="gm-ep-body gm-ep-body--emoji">' +
        '<div class="gm-ep-scroll obx-scroll">' + sectionsHtml + '</div>' +
        '<div class="gm-ep-cats" role="tablist" aria-label="表情分类">' + catBtns + '</div>' +
      '</div>'
    );
  }

  function normalizeStickerPack(raw) {
    var p = raw && typeof raw === 'object' ? raw : {};
    var packId = String(p.pack_id || p.id || '');
    var rawItems = Array.isArray(p.items) ? p.items : [];
    var items = rawItems.map(function (st) {
      var s = st && typeof st === 'object' ? st : {};
      var sha = String(s.sha256 || s.id || '');
      return {
        sha256: sha,
        name: String(s.name || '表情'),
        mime: String(s.mime || ''),
        size: Number(s.size || 0),
        url: String(s.url || '')
      };
    }).filter(function (item) { return Boolean(item.sha256 && sanitizePreviewUrl(item.url)); });
    return {
      pack_id: packId,
      name: String(p.name || (p.is_default ? '收藏' : '表情包')),
      is_default: Boolean(p.is_default),
      cover_sha256: String(p.cover_sha256 || ''),
      cover_url: String(p.cover_url || ''),
      count: typeof p.count === 'number' ? p.count : items.length,
      items: items
    };
  }

  function ensureSelectedStickerPack() {
    if (!stickerPacks.length) {
      stickerSelectedPackId = '';
      return null;
    }
    for (var i = 0; i < stickerPacks.length; i += 1) {
      if (stickerPacks[i].pack_id === stickerSelectedPackId) {
        return stickerPacks[i];
      }
    }
    stickerSelectedPackId = stickerPacks[0].pack_id;
    return stickerPacks[0];
  }

  function rerenderStickerPopoverIfOpen() {
    var pop = el('chat-emoji-popover');
    if (pop && !pop.hidden && emojiPopoverTab === 'stickers') {
      renderEmojiPopoverContent();
    }
  }

  function loadStickerPacks(options) {
    var opts = options || {};
    if (!deps) { return Promise.resolve(); }
    if (stickerPacksLoading && !opts.force) { return Promise.resolve(); }
    var seq = stickerFetchSeq + 1;
    stickerFetchSeq = seq;
    stickerPacksLoading = true;
    stickerPacksError = '';
    rerenderStickerPopoverIfOpen();
    return call('list_sticker_packs', {}).then(function (res) {
      if (stickerFetchSeq !== seq) { return; }
      stickerPacksLoading = false;
      stickerPacksLoaded = true;
      if (!res || res.success === false) {
        var code = res && res.code ? String(res.code) : '';
        stickerPacksUnsupported = code === 'unsupported';
        stickerPacksError = stickerPacksUnsupported
          ? '当前版本尚未接入表情包接口'
          : errorText(res, '加载表情包失败');
        rerenderStickerPopoverIfOpen();
        return;
      }
      stickerPacksUnsupported = false;
      var rawPacks = Array.isArray(res.packs) ? res.packs : [];
      stickerPacks = rawPacks.map(normalizeStickerPack).filter(function (p) { return Boolean(p.pack_id); });
      if (opts.selectPackId) {
        stickerSelectedPackId = String(opts.selectPackId);
      }
      ensureSelectedStickerPack();
      rerenderStickerPopoverIfOpen();
    }).catch(function () {
      if (stickerFetchSeq !== seq) { return; }
      stickerPacksLoading = false;
      stickerPacksLoaded = true;
      stickerPacksUnsupported = true;
      stickerPacksError = '当前版本尚未接入表情包接口';
      rerenderStickerPopoverIfOpen();
    });
  }

  function pickStickerFolder() {
    var openFallback = function () {
      if (typeof window !== 'undefined' && window.FolderPicker && typeof window.FolderPicker.openDirBrowser === 'function') {
        return window.FolderPicker.openDirBrowser('').then(function (picked) {
          return picked ? String(picked) : '';
        });
      }
      return Promise.resolve('');
    };
    if (typeof window !== 'undefined' && window.Bridge && typeof window.Bridge.callSystem === 'function') {
      return window.Bridge.callSystem('system_pick_path', 'directory').then(function (res) {
        if (res && res.success) {
          return res.path ? String(res.path) : '';
        }
        return openFallback();
      }).catch(openFallback);
    }
    return openFallback();
  }

  function importStickerFolderInteractive() {
    if (!deps) { return; }
    pickStickerFolder().then(function (folderPath) {
      var clean = String(folderPath || '').trim();
      if (!clean) { return; }
      var parts = clean.replace(/[\\/]+$/, '').split(/[\\/]/);
      var folderName = (parts[parts.length - 1] || '新表情包').slice(0, 40);
      call('import_sticker_folder', { folder_path: clean, name: folderName }).then(function (res) {
        if (!res || res.success === false) {
          showError(errorText(res, '导入表情包文件夹失败'));
          return;
        }
        var imported = res.pack || {};
        var newPackId = String(imported.pack_id || imported.id || res.pack_id || '');
        var addedCount = typeof res.added === 'number'
          ? res.added
          : (typeof imported.count === 'number' ? imported.count : 0);
        toast(addedCount > 0 ? ('已导入表情包（' + addedCount + ' 张）') : '已导入表情包文件夹');
        loadStickerPacks({ force: true, selectPackId: newPackId });
      }).catch(function (err) {
        showError('导入表情包文件夹失败：' + String(err && err.message ? err.message : err));
      });
    });
  }

  function sendSticker(sha) {
    var targetSha = String(sha || '');
    if (!targetSha || !state.spaceId || !state.activeChannelId || !deps) { return; }
    var channel = findChannel(state.activeChannelId);
    if (channel && channel.archived) {
      showError('该频道已归档，不能发送表情包。');
      return;
    }
    var args = {
      space_id: state.spaceId,
      channel_id: state.activeChannelId,
      sha256: targetSha,
      client_nonce: randomHex32()
    };
    if (state.replyTo) { args.reply_to = state.replyTo; }
    hideEmojiPopover();
    call('send_sticker', args).then(function (res) {
      if (state.spaceId !== args.space_id || state.activeChannelId !== args.channel_id) { return; }
      if (!res || res.success === false) {
        showError(errorText(res, '发送表情包失败'));
        return;
      }
      if (args.reply_to && state.replyTo === args.reply_to) {
        state.replyTo = '';
        renderReplyBar();
      }
      if (res.message && res.message.msg_id) {
        var exists = state.messages.some(function (msg) { return msg.msg_id === res.message.msg_id; });
        if (!exists) {
          state.messages.push(res.message);
          state.loadedKey = state.spaceId + ':' + state.activeChannelId;
          renderMessages();
          scrollToBottom();
        }
      }
      loadMessages({ reset: true });
    }).catch(function (err) {
      showError('发送表情包失败：' + String(err && err.message ? err.message : err));
    });
  }

  function collectStickerFromChat(sha) {
    var targetSha = String(sha || '');
    if (!targetSha || !state.spaceId || !deps) { return; }
    call('add_sticker_from_chat', {
      space_id: state.spaceId,
      sha256: targetSha
    }).then(function (res) {
      if (!res || res.success === false) {
        showError(errorText(res, '收藏表情包失败'));
        return;
      }
      stickerPacksLoaded = false;
      toast(res.already_exists ? '该表情已在收藏中' : '已收藏到表情包');
      var pop = el('chat-emoji-popover');
      if (pop && !pop.hidden && emojiPopoverTab === 'stickers') {
        loadStickerPacks({ force: true });
      }
    }).catch(function (err) {
      showError('收藏表情包失败：' + String(err && err.message ? err.message : err));
    });
  }

  function removeStickerFromPack(packId, sha) {
    var pid = String(packId || '');
    var targetSha = String(sha || '');
    if (!pid || !targetSha || !deps) { return; }
    call('remove_sticker', { pack_id: pid, sha256: targetSha }).then(function (res) {
      if (!res || res.success === false) {
        showError(errorText(res, '移除表情失败'));
        return;
      }
      toast('已从表情包移除');
      loadStickerPacks({ force: true, selectPackId: pid });
    }).catch(function (err) {
      showError('移除表情失败：' + String(err && err.message ? err.message : err));
    });
  }

  function deleteStickerPack(packId) {
    var pid = String(packId || '');
    if (!pid || !deps) { return; }
    var pack = null;
    for (var i = 0; i < stickerPacks.length; i += 1) {
      if (stickerPacks[i].pack_id === pid) { pack = stickerPacks[i]; break; }
    }
    if (!pack || pack.is_default) { return; }
    var message = '删除表情包组「' + pack.name + '」？不会删除已发送的聊天消息。';
    var confirmPromise = typeof deps.confirmAction === 'function'
      ? deps.confirmAction(message, true)
      : Promise.resolve(true);
    confirmPromise.then(function (ok) {
      if (!ok) { return; }
      call('delete_sticker_pack', { pack_id: pid }).then(function (res) {
        if (!res || res.success === false) {
          showError(errorText(res, '删除表情包组失败'));
          return;
        }
        toast('已删除表情包组');
        stickerSelectedPackId = '';
        loadStickerPacks({ force: true });
      }).catch(function (err) {
        showError('删除表情包组失败：' + String(err && err.message ? err.message : err));
      });
    });
  }

  function renderStickerTabContent() {
    var selected = ensureSelectedStickerPack();
    var bodyHtml = '';
    if (stickerPacksLoading && !stickerPacks.length) {
      bodyHtml =
        '<div class="gm-ep-sticker-state">' +
          iconSvg('loader', 'gm-spin') +
          '<span>正在加载表情包…</span>' +
        '</div>';
    } else if (stickerPacksError && !stickerPacks.length) {
      bodyHtml =
        '<div class="gm-ep-sticker-state">' +
          '<div class="gm-ep-sticker-notice-icon">' + iconSvg('images') + '</div>' +
          '<div class="gm-ep-sticker-notice-text">' + escapeHtml(stickerPacksError) + '</div>' +
          (!stickerPacksUnsupported
            ? '<button type="button" class="btn btn-sm" data-ep-pack-retry="1">重试</button>'
            : '') +
        '</div>';
    } else if (!selected) {
      bodyHtml =
        '<div class="gm-ep-sticker-state">' +
          '<div class="gm-ep-sticker-notice-icon">' + iconSvg('images') + '</div>' +
          '<div class="gm-ep-sticker-notice-text">还没有表情包，点击右下角 + 导入本地图片/GIF 文件夹</div>' +
          '<button type="button" class="btn btn-sm btn-primary" data-ep-pack-import="1">' +
            iconSvg('plus') + '<span>导入文件夹</span>' +
          '</button>' +
        '</div>';
    } else {
      var items = Array.isArray(selected.items) ? selected.items : [];
      var headerHtml =
        '<div class="gm-ep-pack-head">' +
          '<div class="gm-ep-pack-title-wrap">' +
            '<span class="gm-ep-pack-title">' + escapeHtml(selected.name) + '</span>' +
            '<span class="gm-ep-pack-count">' + escapeHtml(String(selected.count || items.length)) + '</span>' +
          '</div>' +
          (!selected.is_default
            ? '<button type="button" class="gm-ep-pack-del-btn" data-ep-pack-delete="' + escapeHtml(selected.pack_id) + '"' +
                ' title="删除表情包组" aria-label="删除表情包组">' +
                iconSvg('trash-2') +
              '</button>'
            : '') +
        '</div>';
      if (!items.length) {
        bodyHtml = headerHtml +
          '<div class="gm-ep-sticker-state gm-ep-sticker-state--compact">' +
            '<div class="gm-ep-sticker-notice-icon">' + iconSvg(selected.is_default ? 'star' : 'images') + '</div>' +
            '<div class="gm-ep-sticker-notice-text">' +
              (selected.is_default
                ? '悬停聊天里的表情贴纸或小图，点星标即可收藏到这里'
                : '这个表情包组暂时是空的') +
            '</div>' +
          '</div>';
      } else {
        var gridHtml = items.map(function (st) {
          var safe = sanitizePreviewUrl(st.url);
          if (!safe) { return ''; }
          return (
            '<div class="gm-ep-sticker-cell">' +
              '<button type="button" class="gm-ep-sticker-item"' +
                ' data-chat-sticker="' + escapeHtml(st.sha256) + '"' +
                ' title="' + escapeHtml(st.name) + '" aria-label="发送表情 ' + escapeHtml(st.name) + '">' +
                '<img src="' + escapeHtml(safe) + '" alt="' + escapeHtml(st.name) + '" loading="lazy">' +
              '</button>' +
              '<button type="button" class="gm-ep-sticker-remove"' +
                ' data-sticker-remove-pack="' + escapeHtml(selected.pack_id) + '"' +
                ' data-sticker-remove-sha="' + escapeHtml(st.sha256) + '"' +
                ' title="从包内移除" aria-label="从包内移除">' +
                iconSvg('x') +
              '</button>' +
            '</div>'
          );
        }).join('');
        bodyHtml = headerHtml + '<div class="gm-ep-sticker-grid">' + gridHtml + '</div>';
      }
    }

    var railItems = stickerPacks.map(function (pack) {
      var active = selected && pack.pack_id === selected.pack_id;
      var coverUrl = sanitizePreviewUrl(pack.cover_url);
      if (!coverUrl && pack.items && pack.items.length) {
        coverUrl = sanitizePreviewUrl(pack.items[0].url);
      }
      var thumbInner = coverUrl
        ? ('<img src="' + escapeHtml(coverUrl) + '" alt="">')
        : iconSvg(pack.is_default ? 'star' : 'images');
      return '<button type="button" class="gm-ep-pack-btn' + (active ? ' is-active' : '') + '"' +
        ' data-ep-pack-select="' + escapeHtml(pack.pack_id) + '"' +
        ' title="' + escapeHtml(pack.name) + '" aria-label="' + escapeHtml(pack.name) + '">' +
        thumbInner +
      '</button>';
    }).join('');

    return (
      '<div class="gm-ep-body gm-ep-body--stickers">' +
        '<div class="gm-ep-scroll obx-scroll gm-ep-stickers-scroll">' + bodyHtml + '</div>' +
        '<div class="gm-ep-pack-rail" aria-label="表情包组">' +
          '<div class="gm-ep-pack-list">' + railItems + '</div>' +
          '<button type="button" class="gm-ep-pack-add" data-ep-pack-import="1"' +
            ' title="导入表情包文件夹" aria-label="导入表情包文件夹">' +
            iconSvg('plus') +
          '</button>' +
        '</div>' +
      '</div>'
    );
  }

  function renderEmojiPopoverContent() {
    var pop = el('chat-emoji-popover');
    if (!pop) { return; }
    var isInsert = emojiPopoverMode === 'insert';
    if (!isInsert) { emojiPopoverTab = 'emoji'; }
    var tabsHtml = (
      '<div class="gm-ep-tabs" role="tablist" aria-label="面板切换">' +
        '<button type="button" class="gm-ep-tab' + (emojiPopoverTab === 'emoji' ? ' is-active' : '') + '"' +
          ' role="tab" data-ep-tab="emoji" aria-selected="' + (emojiPopoverTab === 'emoji' ? 'true' : 'false') + '">Emoji</button>' +
        (isInsert
          ? '<button type="button" class="gm-ep-tab' + (emojiPopoverTab === 'stickers' ? ' is-active' : '') + '"' +
              ' role="tab" data-ep-tab="stickers" aria-selected="' + (emojiPopoverTab === 'stickers' ? 'true' : 'false') + '">表情包</button>'
          : '') +
      '</div>'
    );
    var bodyHtml = emojiPopoverTab === 'stickers'
      ? renderStickerTabContent(pop)
      : renderEmojiTabContent(pop);
    pop.classList.toggle('is-react-mode', !isInsert);
    pop.innerHTML = tabsHtml + bodyHtml;
    var scrollEl = pop.querySelector('.gm-ep-scroll');
    if (scrollEl && emojiPopoverTab === 'emoji') {
      scrollEl.addEventListener('scroll', function () {
        if (Date.now() < emojiScrollLockUntil) { return; }
        var sections = scrollEl.querySelectorAll('[data-ep-section]');
        var top = scrollEl.scrollTop + 28;
        var atBottom = scrollEl.scrollHeight > 0 &&
          (scrollEl.scrollTop + scrollEl.clientHeight >= scrollEl.scrollHeight - 4);
        var current = emojiActiveCat;
        if (atBottom && sections.length) {
          current = sections[sections.length - 1].getAttribute('data-ep-section') || current;
        } else {
          Array.prototype.forEach.call(sections, function (sec) {
            if (sec.offsetTop <= top) {
              current = sec.getAttribute('data-ep-section') || current;
            }
          });
        }
        if (current !== emojiActiveCat) {
          emojiActiveCat = current;
          Array.prototype.forEach.call(pop.querySelectorAll('[data-ep-cat]'), function (btn) {
            btn.classList.toggle('is-active', btn.getAttribute('data-ep-cat') === current);
          });
        }
      });
    }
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
    emojiPopoverTab = 'emoji';
    emojiPopoverMsgId = msgId;
    pop.setAttribute('aria-label', '选择表情回应');
    renderEmojiPopoverContent();
    pop.hidden = false;
    positionPopoverNear(pop, anchorEl, 348, 360);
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
    emojiPopoverTab = 'emoji';
    emojiPopoverMsgId = '';
    pop.setAttribute('aria-label', '插入表情或表情包');
    renderEmojiPopoverContent();
    pop.hidden = false;
    var btn = el('btn-chat-emoji');
    if (btn) { btn.setAttribute('aria-expanded', 'true'); }
    positionPopoverNear(pop, anchorEl, 348, 372);
  }

  function setStickerPacks(packs) {
    stickerPacks = Array.isArray(packs) ? packs.map(normalizeStickerPack) : [];
    stickerPacksLoaded = true;
    stickerPacksError = '';
    ensureSelectedStickerPack();
    rerenderStickerPopoverIfOpen();
  }

  function insertEmojiAtCursor(emoji) {
    var input = el('chat-input');
    if (!input || input.disabled || !emoji) { return; }
    recordRecentEmoji(emoji);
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

  function findAttachmentAndState(sha) {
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
            entry: attachmentStateOf(msg, atts[j], state.attachmentStates)
          };
        }
      }
    }
    return null;
  }

  function resetTextPreviewState() {
    textPreviewState.seq += 1;
    if (textPreviewState.controller) {
      try { textPreviewState.controller.abort(); } catch (_e) { /* 忽略中止异常 */ }
      textPreviewState.controller = null;
    }
    textPreviewState.sha = '';
    textPreviewState.text = '';
    textPreviewState.truncated = false;
    var preEl = el('chat-text-preview-content');
    if (preEl) {
      preEl.textContent = '';
      preEl.hidden = true;
    }
    var noticeEl = el('chat-text-preview-notice');
    if (noticeEl) {
      noticeEl.textContent = '';
      noticeEl.hidden = true;
    }
    var stateEl = el('chat-text-preview-state');
    if (stateEl) {
      stateEl.textContent = '';
      stateEl.classList.remove('is-error');
      stateEl.hidden = true;
    }
    var copyBtn = el('btn-text-preview-copy');
    if (copyBtn) { copyBtn.disabled = true; }
  }

  function showTextPreviewError(message) {
    var stateEl = el('chat-text-preview-state');
    var preEl = el('chat-text-preview-content');
    var noticeEl = el('chat-text-preview-notice');
    var copyBtn = el('btn-text-preview-copy');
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
  }

  function tryDecodeStrict(bytes, encoding, maxTailTrim) {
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
  }

  // 与 document-reader 的解码顺序一致：BOM → UTF-8 自证 → GB18030 → UTF-8 替换兜底
  function decodeTextBytes(bytes, isTruncated) {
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
    var utf8Strict = tryDecodeStrict(bytes, 'utf-8', isTruncated ? 3 : 0);
    if (utf8Strict !== null) {
      return { text: utf8Strict, encoding: 'UTF-8' };
    }
    var gbStrict = tryDecodeStrict(bytes, 'gb18030', isTruncated ? 2 : 0);
    if (gbStrict !== null) {
      return { text: gbStrict, encoding: 'GB18030' };
    }
    return { text: new TextDecoder('utf-8', { fatal: false }).decode(bytes), encoding: 'UTF-8' };
  }

  function readResponseTextWithLimit(response, limitBytes) {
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
            var decoded = decodeTextBytes(merged, truncated);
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
            var decodedCut = decodeTextBytes(mergedCut, true);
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
      var decoded = decodeTextBytes(view, isTruncated);
      return {
        text: decoded.text,
        encoding: decoded.encoding,
        truncated: isTruncated,
        byteLength: view.byteLength
      };
    });
  }

  function openTextPreview(sha) {
    var target = String(sha || '');
    if (!target || !state.spaceId) { return; }
    var found = findAttachmentAndState(target);
    if (!found || !found.attachment) { return; }
    var att = found.attachment;
    if (!isTextPreviewableAttachment(att)) { return; }
    var entry = found.entry || { state: 'remote_only' };
    var modal = el('chat-text-preview-modal');
    if (!modal) { return; }

    resetTextPreviewState();
    textPreviewState.sha = target;
    var seq = textPreviewState.seq;
    var fileName = att.name ? String(att.name) : '文本文件';
    var fileSize = Number(att.size || entry.total_bytes || 0);
    var titleEl = el('chat-text-preview-title');
    var metaEl = el('chat-text-preview-meta');
    var stateEl = el('chat-text-preview-state');
    var preEl = el('chat-text-preview-content');
    var noticeEl = el('chat-text-preview-notice');
    var copyBtn = el('btn-text-preview-copy');
    var saveBtn = el('btn-text-preview-save');

    if (titleEl) { titleEl.textContent = fileName; }
    if (metaEl) { metaEl.textContent = fileSize > 0 ? formatSize(fileSize) : ''; }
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
    if (deps && typeof deps.openModal === 'function') {
      deps.openModal('chat-text-preview-modal');
    } else {
      modal.classList.add('active');
    }

    if (entry.state !== 'cached') {
      showTextPreviewError('文件当前未在本地缓存中（可能已被清理），请先下载后再预览。');
      return;
    }

    var blobUrl = sanitizeTextBlobUrl(entry.url) || buildChatBlobUrl(state.spaceId, target);
    var controller = typeof AbortController === 'function' ? new AbortController() : null;
    textPreviewState.controller = controller;
    var fetchOpts = { credentials: 'same-origin' };
    if (controller) { fetchOpts.signal = controller.signal; }

    fetch(blobUrl, fetchOpts).then(function (res) {
      if (textPreviewState.seq !== seq) { return null; }
      if (!res || !res.ok) {
        var status = res ? Number(res.status || 0) : 0;
        if (status === 404) {
          showTextPreviewError('缓存中未找到该文件（可能已被清理或淘汰），请重新下载后再试。');
        } else if (status === 403) {
          showTextPreviewError('无权读取该附件，请检查当前空间成员状态。');
        } else {
          showTextPreviewError('读取文件内容失败' + (status ? ('（HTTP ' + status + '）') : '') + '。');
        }
        return null;
      }
      return readResponseTextWithLimit(res, TEXT_PREVIEW_MAX_BYTES);
    }).then(function (result) {
      if (!result || textPreviewState.seq !== seq) { return; }
      textPreviewState.controller = null;
      textPreviewState.text = result.text;
      textPreviewState.truncated = Boolean(result.truncated);
      var lineCount = countTextLines(result.text);
      var sizeLabel = fileSize > 0 ? formatSize(fileSize) : formatSize(result.byteLength);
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
      if (textPreviewState.seq !== seq) { return; }
      if (err && err.name === 'AbortError') { return; }
      textPreviewState.controller = null;
      showTextPreviewError('读取文件内容失败：文件可能已从缓存淘汰或网络连接中断。');
    });
  }

  function collectChannelImages() {
    var items = [];
    var seen = {};
    state.messages.forEach(function (msg) {
      if (!msg || !Array.isArray(msg.attachments)) { return; }
      msg.attachments.forEach(function (att) {
        if (!att || !att.sha256) { return; }
        var sha = String(att.sha256);
        if (seen[sha]) { return; }
        var info = classifyAttachment(att);
        if (info.category !== 'image' && info.category !== 'large-image') { return; }
        var entry = attachmentStateOf(msg, att, state.attachmentStates);
        if (!entry || entry.state !== 'cached') { return; }
        var url = sanitizePreviewUrl(entry.url);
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
  }

  function isDirectPreviewUrl(raw) {
    var value = String(raw || '');
    if (/^data:image\/(png|jpeg|webp|gif);base64,/i.test(value)) { return true; }
    if (/^https?:\/\//i.test(value) || /^blob:/i.test(value)) { return true; }
    if (value.charAt(0) === '/' && value.charAt(1) !== '/' && value.indexOf('/file?') !== 0) {
      return true;
    }
    return false;
  }

  function installBridgeUrlPassthrough() {
    if (typeof window === 'undefined' || !window.Bridge || origBridgeOriginalUrl !== null) {
      return;
    }
    origBridgeOriginalUrl = typeof window.Bridge.originalUrl === 'function'
      ? window.Bridge.originalUrl
      : false;
    window.Bridge.originalUrl = function (path) {
      if (isDirectPreviewUrl(path)) { return String(path); }
      if (origBridgeOriginalUrl) {
        return origBridgeOriginalUrl.call(window.Bridge, path);
      }
      return String(path || '');
    };
  }

  function restoreBridgeUrlPassthrough() {
    if (origBridgeOriginalUrl === null) { return; }
    if (typeof window !== 'undefined' && window.Bridge) {
      if (origBridgeOriginalUrl) {
        window.Bridge.originalUrl = origBridgeOriginalUrl;
      } else {
        delete window.Bridge.originalUrl;
      }
    }
    origBridgeOriginalUrl = null;
  }

  function syncLightboxSaveBtn() {
    if (!sharedLightboxSaveBtn || !sharedLightbox) { return; }
    var idx = sharedLightbox.getIndex();
    var item = sharedLightboxItems[idx];
    var sha = item ? item.sha256 : '';
    sharedLightboxSaveBtn.setAttribute('data-chat-save', sha);
    sharedLightboxSaveBtn.hidden = !sha;
  }

  function ensureSharedLightbox() {
    if (sharedLightbox) { return sharedLightbox; }
    if (typeof window === 'undefined' || typeof window.createLightbox !== 'function') {
      return null;
    }
    try {
      var prevCount = document.body.querySelectorAll('.lightbox').length;
      sharedLightbox = window.createLightbox({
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
          syncLightboxSaveBtn();
          lightboxSha = item.sha256 || '';
          var parts = [item.name || '图片'];
          if (item.size > 0) { parts.push(formatSize(item.size)); }
          return parts;
        },
        onClose: function () {
          lightboxSha = '';
          sharedLightboxItems = [];
          restoreBridgeUrlPassthrough();
        }
      });
      var overlays = document.body.querySelectorAll('.lightbox');
      sharedLightboxOverlay = overlays.length > prevCount
        ? overlays[overlays.length - 1]
        : (overlays[0] || null);
      if (sharedLightboxOverlay) {
        sharedLightboxOverlay.classList.add('gm-chat-lightbox');
        var saveBtn = document.createElement('button');
        saveBtn.type = 'button';
        saveBtn.className = 'gm-lightbox-save-btn';
        saveBtn.title = '保存原图到本地';
        saveBtn.setAttribute('aria-label', '保存原图');
        saveBtn.innerHTML = iconSvg('download') + '<span>保存原图</span>';
        saveBtn.addEventListener('click', function (ev) {
          ev.stopPropagation();
          var sha = saveBtn.getAttribute('data-chat-save') || lightboxSha;
          if (sha) { saveAttachment(sha); }
        });
        sharedLightboxOverlay.appendChild(saveBtn);
        sharedLightboxSaveBtn = saveBtn;
      }
      return sharedLightbox;
    } catch (_e) {
      sharedLightbox = null;
      sharedLightboxOverlay = null;
      sharedLightboxSaveBtn = null;
      return null;
    }
  }

  function ensureFallbackLightbox() {
    if (fallbackLightboxEl) { return fallbackLightboxEl; }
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
            iconSvg('download') + '<span>保存原图</span>' +
          '</button>' +
          '<button type="button" class="gm-lightbox-btn gm-lightbox-close" id="btn-chat-lightbox-close" title="关闭 (Esc)" aria-label="关闭">' +
            iconSvg('x') +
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
        if (lightboxSha) { saveAttachment(lightboxSha); }
        return;
      }
      if (target.closest('#btn-chat-lightbox-close') || target.getAttribute('data-lightbox-close') === 'true') {
        closeLightbox();
      }
    });
    document.body.appendChild(box);
    fallbackLightboxEl = box;
    return box;
  }

  function openLightbox(sha) {
    var target = String(sha || '');
    if (!target) { return; }
    var items = collectChannelImages();
    var idx = -1;
    for (var i = 0; i < items.length; i += 1) {
      if (items[i].sha256 === target) { idx = i; break; }
    }
    if (idx < 0) {
      var entry = state.attachmentStates[target];
      var fallbackUrl = entry ? sanitizePreviewUrl(entry.url) : '';
      if (!fallbackUrl) { return; }
      var att = findAttachmentMeta(target);
      items = [{
        sha256: target,
        name: att && att.name ? String(att.name) : '图片',
        size: att && att.size ? Number(att.size) : 0,
        url: fallbackUrl
      }];
      idx = 0;
    }
    var lb = ensureSharedLightbox();
    if (lb) {
      sharedLightboxItems = items;
      lightboxSha = items[idx].sha256;
      installBridgeUrlPassthrough();
      lb.show(items, idx);
      syncLightboxSaveBtn();
      return;
    }
    var cur = items[idx];
    var box = ensureFallbackLightbox();
    var img = box.querySelector('#chat-lightbox-img');
    var nameEl = box.querySelector('#chat-lightbox-name');
    var sizeEl = box.querySelector('#chat-lightbox-size');
    if (!img) { return; }
    lightboxSha = cur.sha256;
    img.src = cur.url;
    img.alt = cur.name || '图片预览';
    if (nameEl) { nameEl.textContent = cur.name || '图片'; }
    if (sizeEl) { sizeEl.textContent = cur.size > 0 ? formatSize(cur.size) : ''; }
    box.hidden = false;
  }

  function closeLightbox() {
    lightboxSha = '';
    if (sharedLightbox && typeof sharedLightbox.isOpen === 'function' && sharedLightbox.isOpen()) {
      sharedLightbox.hide();
    } else {
      restoreBridgeUrlPassthrough();
    }
    if (fallbackLightboxEl) {
      fallbackLightboxEl.hidden = true;
      var img = fallbackLightboxEl.querySelector('#chat-lightbox-img');
      if (img) { img.removeAttribute('src'); }
    }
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
    recordRecentEmoji(emoji);
    hideEmojiPopover();
    var msg = findMessageById(msgId);
    if (!msg) { return; }
    var me = myAccountPub();
    var prevReactions = msg.reactions;
    var prevLocalReactions = msg.local && msg.local.reactions;
    var opt = applyOptimisticReaction(msg, emoji, me);
    msg.reactions = opt.next;
    if (!patchMessageReactionsInDom(msgId)) { renderMessages(); }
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
        if (!patchMessageReactionsInDom(msgId)) { renderMessages(); }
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
        if (!patchMessageReactionsInDom(msgId)) { renderMessages(); }
      }
    }).catch(function () {
      msg.reactions = prevReactions;
      if (msg.local && prevLocalReactions !== undefined) {
        msg.local.reactions = prevLocalReactions;
      }
      if (!patchMessageReactionsInDom(msgId)) { renderMessages(); }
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
      messagesBox.addEventListener('scroll', function () {
        if (suppressScrollTrack) { return; }
        var distFromBottom = messagesBox.scrollHeight - messagesBox.clientHeight - messagesBox.scrollTop;
        chatPinToBottom = distFromBottom <= 48;
        activeScrollAnchor = chatPinToBottom ? null : captureScrollAnchor(messagesBox);
      }, { passive: true });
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
        var collectBtn = target.closest('[data-chat-collect-sticker]');
        if (collectBtn) {
          ev.stopPropagation();
          collectStickerFromChat(collectBtn.getAttribute('data-chat-collect-sticker') || '');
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
        var textPreviewBtn = target.closest('[data-chat-text-preview]');
        if (textPreviewBtn) {
          openTextPreview(textPreviewBtn.getAttribute('data-chat-text-preview') || '');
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
        var tabBtn = target.closest('[data-ep-tab]');
        if (tabBtn) {
          ev.stopPropagation();
          var nextTab = tabBtn.getAttribute('data-ep-tab');
          if (nextTab === 'stickers' && emojiPopoverMode !== 'insert') { return; }
          if (nextTab === 'emoji' || nextTab === 'stickers') {
            emojiPopoverTab = nextTab;
            renderEmojiPopoverContent();
            if (nextTab === 'stickers' && !stickerPacksLoaded) {
              loadStickerPacks({ force: true });
            }
          }
          return;
        }
        var retryBtn = target.closest('[data-ep-pack-retry]');
        if (retryBtn) {
          ev.stopPropagation();
          loadStickerPacks({ force: true });
          return;
        }
        var importBtn = target.closest('[data-ep-pack-import]');
        if (importBtn) {
          ev.stopPropagation();
          importStickerFolderInteractive();
          return;
        }
        var deletePackBtn = target.closest('[data-ep-pack-delete]');
        if (deletePackBtn) {
          ev.stopPropagation();
          deleteStickerPack(deletePackBtn.getAttribute('data-ep-pack-delete') || '');
          return;
        }
        var removeStickerBtn = target.closest('[data-sticker-remove-sha]');
        if (removeStickerBtn) {
          ev.stopPropagation();
          removeStickerFromPack(
            removeStickerBtn.getAttribute('data-sticker-remove-pack') || '',
            removeStickerBtn.getAttribute('data-sticker-remove-sha') || ''
          );
          return;
        }
        var sendStickerBtn = target.closest('[data-chat-sticker]');
        if (sendStickerBtn) {
          ev.stopPropagation();
          sendSticker(sendStickerBtn.getAttribute('data-chat-sticker') || '');
          return;
        }
        var catBtn = target.closest('[data-ep-cat]');
        if (catBtn) {
          ev.stopPropagation();
          var catId = catBtn.getAttribute('data-ep-cat') || '';
          emojiActiveCat = catId;
          emojiScrollLockUntil = Date.now() + 250;
          Array.prototype.forEach.call(emojiPop.querySelectorAll('[data-ep-cat]'), function (btn) {
            btn.classList.toggle('is-active', btn.getAttribute('data-ep-cat') === catId);
          });
          var scrollEl = emojiPop.querySelector('.gm-ep-scroll');
          var sec = scrollEl && scrollEl.querySelector('[data-ep-section="' + catId.replace(/"/g, '\\"') + '"]');
          if (scrollEl && sec) {
            scrollEl.scrollTop = Math.max(0, sec.offsetTop - 4);
          }
          return;
        }
        var packBtn = target.closest('[data-ep-pack-select]');
        if (packBtn) {
          ev.stopPropagation();
          var pid = packBtn.getAttribute('data-ep-pack-select') || '';
          if (pid && pid !== stickerSelectedPackId) {
            stickerSelectedPackId = pid;
            renderEmojiPopoverContent();
          }
          return;
        }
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
    document.addEventListener('fullscreenchange', function () {
      Array.prototype.forEach.call(document.querySelectorAll('.gm-vplayer'), function (player) {
        if (typeof player._gmSyncFs === 'function') { player._gmSyncFs(); }
      });
    });
    document.addEventListener('webkitfullscreenchange', function () {
      Array.prototype.forEach.call(document.querySelectorAll('.gm-vplayer'), function (player) {
        if (typeof player._gmSyncFs === 'function') { player._gmSyncFs(); }
      });
    });
    document.addEventListener('keydown', function (ev) {
      if (ev.key === 'Escape') {
        var activeFsPlayer = document.querySelector('.gm-vplayer.is-fullscreen');
        if (activeFsPlayer && typeof activeFsPlayer._gmExitFs === 'function') {
          activeFsPlayer._gmExitFs();
          ev.stopPropagation();
          return;
        }
        if (sharedLightbox && typeof sharedLightbox.isOpen === 'function' && sharedLightbox.isOpen()) {
          return;
        }
        if (fallbackLightboxEl && !fallbackLightboxEl.hidden) {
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

    var textPreviewModal = el('chat-text-preview-modal');
    if (textPreviewModal) {
      textPreviewModal.addEventListener('modal:close', function () {
        resetTextPreviewState();
      });
    }
    var textPreviewCopyBtn = el('btn-text-preview-copy');
    if (textPreviewCopyBtn) {
      textPreviewCopyBtn.addEventListener('click', function () {
        if (textPreviewCopyBtn.disabled) { return; }
        var okMsg = textPreviewState.truncated ? '已复制当前预览内容（前 512 KiB）' : '已复制全文';
        if (deps && typeof deps.copyText === 'function') {
          deps.copyText(textPreviewState.text, okMsg);
          return;
        }
        if (navigator.clipboard && typeof navigator.clipboard.writeText === 'function') {
          navigator.clipboard.writeText(textPreviewState.text).then(function () {
            toast(okMsg);
          }).catch(function () {});
        }
      });
    }
    var textPreviewSaveBtn = el('btn-text-preview-save');
    if (textPreviewSaveBtn) {
      textPreviewSaveBtn.addEventListener('click', function () {
        if (textPreviewState.sha) {
          saveAttachment(textPreviewState.sha);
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
      resetTextPreviewState();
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
    isVideoPreviewMime: isVideoPreviewMime,
    isTextPreviewableAttachment: isTextPreviewableAttachment,
    setStickerPacks: setStickerPacks,
    getEmojiCount: function () {
      return EMOJI_CATEGORIES.reduce(function (sum, cat) { return sum + cat.emojis.length; }, 0);
    }
  };
})();
