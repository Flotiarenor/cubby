/**
 * group-mesh「文字频道」核心模块：共享状态、常量、安全转义/格式化、DOM 与 Bridge 辅助。
 *
 * 装载期只登记 window.GroupMeshChatInternal，不访问 DOM；后续 chat-*.js 在同一内部
 * 命名空间上按职责挂载函数，由 chat.js 暴露 window.GroupMeshChat 对外 facade。
 */
(function () {
  'use strict';

  var runtime = {
    deps: null,
    bound: false,
    emojiPopoverMsgId: '',
    emojiPopoverMode: 'react',
    emojiPopoverTab: 'emoji',
    emojiActiveCat: 'smileys',
    emojiScrollLockUntil: 0,
    stickerPacks: [],
    stickerSelectedPackId: '',
    stickerPacksLoaded: false,
    stickerPacksLoading: false,
    stickerPacksError: '',
    stickerPacksUnsupported: false,
    stickerFetchSeq: 0,
    dragCounter: 0,
    lightboxSha: '',
    sharedLightbox: null,
    sharedLightboxOverlay: null,
    sharedLightboxItems: [],
    sharedLightboxSaveBtn: null,
    origBridgeOriginalUrl: null,
    fallbackLightboxEl: null,
    textPreviewState: {
      sha: '',
      text: '',
      truncated: false,
      seq: 0,
      controller: null
    },
    chatPinToBottom: true,
    activeScrollAnchor: null,
    suppressScrollTrack: false,
    feedResizeObserver: null,
    fetchEpoch: 0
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

  var Core = window.GroupMeshChatInternal = {
    runtime: runtime,
    state: state
  };
  var R = Core.runtime;
  var state = Core.state;

  function cpsToEmojis(list) {
    return list.map(function (cps) { return String.fromCodePoint.apply(null, cps); });
  }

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

  Core.IMAGE_MIME_WHITELIST = IMAGE_MIME_WHITELIST;
  Core.VIDEO_MIME_WHITELIST = VIDEO_MIME_WHITELIST;
  Core.ARCHIVE_EXTS = ARCHIVE_EXTS;
  Core.DOC_EXTS = DOC_EXTS;
  Core.TEXT_PREVIEW_EXTS = TEXT_PREVIEW_EXTS;
  Core.TEXT_PREVIEW_MAX_BYTES = TEXT_PREVIEW_MAX_BYTES;
  Core.AUDIO_EXTS = AUDIO_EXTS;
  Core.TIER1_IMAGE_MAX_BYTES = TIER1_IMAGE_MAX_BYTES;
  Core.THUMB_MAX_DIM = THUMB_MAX_DIM;
  Core.THUMB_MAX_BYTES = THUMB_MAX_BYTES;
  Core.VIDEO_META_TIMEOUT_MS = VIDEO_META_TIMEOUT_MS;
  Core.VIDEO_SPEEDS = VIDEO_SPEEDS;
  Core.VIDEO_CONTROLS_HIDE_MS = VIDEO_CONTROLS_HIDE_MS;
  Core.RECENT_EMOJIS_KEY = RECENT_EMOJIS_KEY;
  Core.MAX_RECENT_EMOJIS = MAX_RECENT_EMOJIS;
  Core.MAX_ATTACHMENTS = MAX_ATTACHMENTS;
  Core.MAX_BODY_CHARS = MAX_BODY_CHARS;
  Core.MAX_BODY_BYTES = MAX_BODY_BYTES;
  Core.DEFAULT_CHUNK_SIZE = DEFAULT_CHUNK_SIZE;
  Core.GROUP_WINDOW_SECONDS = GROUP_WINDOW_SECONDS;
  Core.QUICK_REACTIONS = QUICK_REACTIONS;
  Core.EMOJI_CATEGORIES = EMOJI_CATEGORIES;
  Core.cpsToEmojis = cpsToEmojis;

  Core.escapeHtml = function escapeHtml(text) {
    return String(text === null || text === undefined ? '' : text)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  };

  Core.sanitizeUrl = function sanitizeUrl(raw) {
    if (typeof raw !== 'string') { return ''; }
    var value = raw.trim();
    if (!/^https?:\/\//i.test(value)) { return ''; }
    if (/[\u0000-\u001f\u007f]/.test(value)) { return ''; }
    return value;
  };

  Core.iconSvg = function iconSvg(name, extraClass) {
    var clean = String(name || '').replace(/^icon:/, '');
    if (!clean) { return ''; }
    if (typeof window !== 'undefined' && window.Icons && typeof window.Icons.html === 'function') {
      return window.Icons.html('icon:' + clean, extraClass || '');
    }
    var cls = extraClass ? ('obx-icon ' + Core.escapeHtml(extraClass)) : 'obx-icon';
    return '<svg class="' + cls + '" aria-hidden="true"><use href="#' + Core.escapeHtml(clean) + '"></use></svg>';
  };

  Core.minimizeIconSvg = function minimizeIconSvg() {
    var fromSprite = Core.iconSvg('minimize-2');
    if (fromSprite) { return fromSprite; }
    return '<svg class="obx-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor"' +
      ' stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' +
      '<polyline points="4 14 10 14 10 20"></polyline>' +
      '<polyline points="20 10 14 10 14 4"></polyline>' +
      '<line x1="14" y1="10" x2="21" y2="3"></line>' +
      '<line x1="3" y1="21" x2="10" y2="14"></line>' +
      '</svg>';
  };

  Core.isStickerAttachment = function isStickerAttachment(att) {
    if (!att) { return false; }
    var name = String(att.name || '');
    var mime = String(att.mime || '').toLowerCase().split(';')[0].trim();
    return name.indexOf('__sticker__') === 0 && Core.isImagePreviewMime(mime);
  };

  Core.stickerPackIdFromName = function stickerPackIdFromName(rawName) {
    var name = String(rawName || '');
    if (name.indexOf('__sticker__') !== 0) { return ''; }
    var rest = name.slice('__sticker__'.length);
    var match = /^([A-Za-z0-9_-]{1,40})__[0-9a-fA-F]{8}(?:\.[A-Za-z0-9]+)?$/.exec(rest);
    return match ? match[1] : '';
  };

  Core.sanitizePreviewUrl = function sanitizePreviewUrl(raw) {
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
  };

  Core.sanitizeMediaUrl = function sanitizeMediaUrl(raw) {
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
  };

  Core.sanitizeLocalObjectUrl = function sanitizeLocalObjectUrl(raw) {
    if (typeof raw !== 'string') { return ''; }
    var value = raw.trim();
    if (!value || /[\u0000-\u001f\u007f]/.test(value)) { return ''; }
    if (/^blob:/i.test(value)) { return value; }
    return Core.sanitizePreviewUrl(value);
  };

  Core.sanitizeColor = function sanitizeColor(raw) {
    var val = String(raw || '').trim();
    return /^#[0-9a-fA-F]{3,8}$/.test(val) ? val : '';
  };

  Core.formatDateDivider = function formatDateDivider(unixSec) {
    if (!unixSec) { return ''; }
    var d = new Date(Number(unixSec) * 1000);
    if (isNaN(d.getTime())) { return ''; }
    return d.getFullYear() + '年' + (d.getMonth() + 1) + '月' + d.getDate() + '日';
  };

  Core.formatClockTime = function formatClockTime(unixSec) {
    if (!unixSec) { return ''; }
    var d = new Date(Number(unixSec) * 1000);
    if (isNaN(d.getTime())) { return ''; }
    return Core.pad2(d.getHours()) + ':' + Core.pad2(d.getMinutes());
  };

  Core.dayKey = function dayKey(unixSec) {
    if (!unixSec) { return ''; }
    var d = new Date(Number(unixSec) * 1000);
    if (isNaN(d.getTime())) { return ''; }
    return d.getFullYear() + '-' + Core.pad2(d.getMonth() + 1) + '-' + Core.pad2(d.getDate());
  };

  Core.normalizeReactions = function normalizeReactions(raw, myAccount) {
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
  };

  Core.renderReactionsBar = function renderReactionsBar(msgId, reactions) {
    if (!reactions || !reactions.length) { return ''; }
    var pills = reactions.map(function (r) {
      var cls = 'gm-reaction-pill' + (r.reacted_by_me ? ' is-active' : '');
      return '<button type="button" class="' + cls + '"' +
        ' data-chat-react="' + Core.escapeHtml(r.emoji) + '"' +
        ' data-chat-react-msg="' + Core.escapeHtml(msgId) + '"' +
        ' aria-pressed="' + (r.reacted_by_me ? 'true' : 'false') + '">' +
        '<span class="gm-reaction-emoji">' + Core.escapeHtml(r.emoji) + '</span>' +
        '<span class="gm-reaction-count">' + Core.escapeHtml(String(r.count)) + '</span>' +
      '</button>';
    }).join('');
    return '<div class="gm-chat-reactions">' + pills +
      '<button type="button" class="gm-reaction-pill gm-reaction-add"' +
        ' data-chat-emoji-menu="' + Core.escapeHtml(msgId) + '"' +
        ' title="添加表情回应" aria-label="添加表情回应">' +
        Core.iconSvg('smile') +
      '</button>' +
    '</div>';
  };

  Core.renderQuickActionsBar = function renderQuickActionsBar(msgId, hasBody) {
    var reacts = Core.QUICK_REACTIONS.map(function (emoji) {
      return '<button type="button" class="gm-chat-quick-emoji"' +
        ' data-chat-react="' + Core.escapeHtml(emoji) + '"' +
        ' data-chat-react-msg="' + Core.escapeHtml(msgId) + '"' +
        ' title="回应 ' + Core.escapeHtml(emoji) + '" aria-label="回应 ' + Core.escapeHtml(emoji) + '">' +
        Core.escapeHtml(emoji) +
      '</button>';
    }).join('');
    return '<div class="gm-chat-msg-actions">' +
      reacts +
      '<button type="button" class="gm-chat-action-btn" data-chat-emoji-menu="' + Core.escapeHtml(msgId) +
        '" title="更多表情" aria-label="更多表情">+表情</button>' +
      '<span class="gm-chat-action-sep" aria-hidden="true"></span>' +
      '<button type="button" class="gm-chat-action-btn" data-chat-reply="' + Core.escapeHtml(msgId) +
        '" title="回复" aria-label="回复">回复</button>' +
      (hasBody
        ? '<button type="button" class="gm-chat-action-btn" data-chat-copy-msg="' + Core.escapeHtml(msgId) +
            '" title="复制消息" aria-label="复制消息">复制</button>'
        : '') +
    '</div>';
  };

  Core.renderEscapedTextWithLinks = function renderEscapedTextWithLinks(text) {
    var source = String(text === null || text === undefined ? '' : text);
    var out = '';
    var last = 0;
    var re = /https?:\/\/[^\s<>"']+/gi;
    var match;
    while ((match = re.exec(source)) !== null) {
      out += Core.escapeHtml(source.slice(last, match.index));
      var url = match[0];
      var trailing = '';
      while (/[.,;:!?)\]}]+$/.test(url)) {
        trailing = url.slice(-1) + trailing;
        url = url.slice(0, -1);
      }
      var safe = Core.sanitizeUrl(url);
      if (safe) {
        out += '<a class="gm-chat-link" href="' + Core.escapeHtml(safe) +
          '" target="_blank" rel="noopener noreferrer">' + Core.escapeHtml(url) + '</a>';
      } else {
        out += Core.escapeHtml(url);
      }
      out += Core.escapeHtml(trailing);
      last = match.index + match[0].length;
    }
    out += Core.escapeHtml(source.slice(last));
    return out;
  };

  Core.renderPlainSegment = function renderPlainSegment(text) {
    if (!text) { return ''; }
    return Core.renderEscapedTextWithLinks(text).replace(/\r\n|\r|\n/g, '<br>');
  };

  Core.renderMessageBody = function renderMessageBody(text) {
    var raw = String(text === null || text === undefined ? '' : text);
    var out = '';
    var last = 0;
    var re = /```([\s\S]*?)```/g;
    var match;
    while ((match = re.exec(raw)) !== null) {
      out += Core.renderPlainSegment(raw.slice(last, match.index));
      out += '<pre class="gm-chat-code">' + Core.escapeHtml(match[1].replace(/^\r?\n/, '')) + '</pre>';
      last = match.index + match[0].length;
    }
    out += Core.renderPlainSegment(raw.slice(last));
    return out;
  };

  Core.pad2 = function pad2(n) {
    return n < 10 ? ('0' + n) : String(n);
  };

  Core.fallbackFormatTime = function fallbackFormatTime(unixSec) {
    if (!unixSec) { return '-'; }
    try {
      var d = new Date(Number(unixSec) * 1000);
      if (isNaN(d.getTime())) { return String(unixSec); }
      var now = new Date();
      var hhmm = Core.pad2(d.getHours()) + ':' + Core.pad2(d.getMinutes());
      if (d.getFullYear() === now.getFullYear()
          && d.getMonth() === now.getMonth()
          && d.getDate() === now.getDate()) {
        return '今天 ' + hhmm;
      }
      var mmdd = Core.pad2(d.getMonth() + 1) + '-' + Core.pad2(d.getDate());
      if (d.getFullYear() === now.getFullYear()) {
        return mmdd + ' ' + hhmm;
      }
      return d.getFullYear() + '-' + mmdd + ' ' + hhmm;
    } catch (_e) {
      return String(unixSec);
    }
  };

  Core.formatTime = function formatTime(unixSec) {
    if (R.deps && typeof R.deps.formatTime === 'function') {
      return R.deps.formatTime(unixSec);
    }
    return Core.fallbackFormatTime(unixSec);
  };

  Core.formatSize = function formatSize(bytes) {
    if (R.deps && typeof R.deps.formatSize === 'function') {
      return R.deps.formatSize(bytes);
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
  };

  Core.shortKey = function shortKey(key) {
    var text = String(key || '');
    if (text.length <= 16) { return text; }
    return text.slice(0, 10) + '…' + text.slice(-6);
  };

  Core.avatarInitial = function avatarInitial(name) {
    var chars = Array.from(String(name || '').trim());
    return chars.length ? chars[0].toUpperCase() : '?';
  };

  Core.avatarHue = function avatarHue(seed) {
    var text = String(seed || 'cubby');
    var hash = 0;
    for (var i = 0; i < text.length; i += 1) {
      hash = ((hash << 5) - hash + text.charCodeAt(i)) | 0;
    }
    return Math.abs(hash) % 360;
  };

  Core.isImagePreviewMime = function isImagePreviewMime(mime) {
    return Object.prototype.hasOwnProperty.call(Core.IMAGE_MIME_WHITELIST, String(mime || '').toLowerCase());
  };

  Core.isVideoPreviewMime = function isVideoPreviewMime(mime) {
    return Object.prototype.hasOwnProperty.call(Core.VIDEO_MIME_WHITELIST, String(mime || '').toLowerCase());
  };

  Core.isTextPreviewableAttachment = function isTextPreviewableAttachment(att) {
    if (!att) { return false; }
    var ext = Core.extractFileExt(String(att.name || ''));
    return Boolean(ext && Object.prototype.hasOwnProperty.call(Core.TEXT_PREVIEW_EXTS, ext));
  };

  Core.sanitizeTextBlobUrl = function sanitizeTextBlobUrl(raw) {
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
  };

  Core.buildChatBlobUrl = function buildChatBlobUrl(spaceId, sha) {
    return '/api/group-mesh/chat-blob/' +
      encodeURIComponent(String(spaceId || '')) + '/' +
      encodeURIComponent(String(sha || ''));
  };

  Core.countTextLines = function countTextLines(text) {
    if (!text) { return 0; }
    var lines = String(text).split(/\r\n|\r|\n/);
    if (lines.length > 1 && lines[lines.length - 1] === '') {
      lines.pop();
    }
    return lines.length;
  };

  Core.extractFileExt = function extractFileExt(name) {
    var base = String(name || '').trim().toLowerCase();
    var slash = Math.max(base.lastIndexOf('/'), base.lastIndexOf('\\'));
    if (slash >= 0) { base = base.slice(slash + 1); }
    var dot = base.lastIndexOf('.');
    if (dot <= 0 || dot === base.length - 1) { return ''; }
    return base.slice(dot);
  };

  Core.formatDuration = function formatDuration(ms) {
    var value = Number(ms);
    if (!isFinite(value) || value <= 0) { return ''; }
    var totalSec = Math.max(1, Math.round(value / 1000));
    var hours = Math.floor(totalSec / 3600);
    var mins = Math.floor((totalSec % 3600) / 60);
    var secs = totalSec % 60;
    if (hours > 0) {
      return hours + ':' + Core.pad2(mins) + ':' + Core.pad2(secs);
    }
    return Core.pad2(mins) + ':' + Core.pad2(secs);
  };

  Core.formatTimeSec = function formatTimeSec(sec) {
    var value = Number(sec);
    if (!isFinite(value) || value < 0) { return '00:00'; }
    var totalSec = Math.floor(value);
    var hours = Math.floor(totalSec / 3600);
    var mins = Math.floor((totalSec % 3600) / 60);
    var secs = totalSec % 60;
    if (hours > 0) {
      return hours + ':' + Core.pad2(mins) + ':' + Core.pad2(secs);
    }
    return Core.pad2(mins) + ':' + Core.pad2(secs);
  };

  Core.el = function el(id) {
    return document.getElementById(id);
  };

  Core.toast = function toast(message) {
    if (R.deps && typeof R.deps.toast === 'function') { R.deps.toast(message); }
  };

  Core.showError = function showError(message) {
    if (R.deps && typeof R.deps.showError === 'function') { R.deps.showError(message); }
  };

  Core.errorText = function errorText(result, fallback) {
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
  };

  Core.call = function call(method, args) {
    if (!R.deps || typeof R.deps.call !== 'function') {
      return Promise.reject(new Error('Bridge 不可用'));
    }
    return R.deps.call(method, args || {});
  };

  Core.findChannel = function findChannel(channelId) {
    for (var i = 0; i < state.channels.length; i += 1) {
      if (state.channels[i].channel_id === channelId) { return state.channels[i]; }
    }
    return null;
  };

  Core.isUsableChannel = function isUsableChannel(channelId) {
    var ch = Core.findChannel(channelId);
    return Boolean(ch && !ch.archived);
  };

  Core.displayChannelName = function displayChannelName(channelId, rawName) {
    var cid = String(channelId || '');
    var name = String(rawName || '');
    if (cid === 'general' && (!name || name === 'general')) {
      return '综合';
    }
    return name || cid || '文字频道';
  };

  Core.normalizeChannel = function normalizeChannel(raw) {
    var item = raw && typeof raw === 'object' ? raw : {};
    var cid = String(item.channel_id || '');
    return {
      channel_id: cid,
      kind: String(item.kind || 'text'),
      name: Core.displayChannelName(cid, item.name),
      topic: String(item.topic || ''),
      archived: Boolean(item.archived),
      created_at: item.created_at || 0,
      unread_count: Number(item.unread_count || 0)
    };
  };

  Core.deriveCanManage = function deriveCanManage() {
    var st = R.deps && typeof R.deps.getStatus === 'function' ? R.deps.getStatus() : null;
    var caps = (st && st.capabilities) || {};
    if (typeof caps.can_manage_channels === 'boolean') { return caps.can_manage_channels; }
    return Boolean(st && st.space && st.space.role === 'owner');
  };

  Core.baseHeadId = function baseHeadId() {
    if (R.deps && typeof R.deps.getBaseHeadId === 'function') {
      return String(R.deps.getBaseHeadId() || '');
    }
    return '';
  };

  Core.notifyChannelsChanged = function notifyChannelsChanged() {
    if (R.deps && typeof R.deps.onChannelsChanged === 'function') {
      R.deps.onChannelsChanged(state.channels.slice(), state.canManage);
    }
  };

  Core.replyTextFor = function replyTextFor(message, byId) {
    if (!message || !message.reply_to) { return ''; }
    var target = byId[message.reply_to];
    if (!target) { return ''; }
    var body = String(target.body || '');
    if (body.length > 80) { return body.slice(0, 80) + '…'; }
    return body;
  };

  Core.authorMetaFor = function authorMetaFor(account) {
    var acct = String(account || '');
    var profile = (R.deps && typeof R.deps.getMemberProfile === 'function')
      ? R.deps.getMemberProfile(acct)
      : null;
    if (profile && profile.display_name) {
      return {
        name: String(profile.display_name),
        color: profile.role_color || '',
        avatarUrl: profile.avatar_url || '',
        avatarSha: profile.avatar_sha256 || ''
      };
    }
    var st = R.deps && typeof R.deps.getStatus === 'function' ? R.deps.getStatus() : null;
    var roster = st && st.roster;
    if (roster && Array.isArray(roster.members) && acct) {
      for (var i = 0; i < roster.members.length; i += 1) {
        var member = roster.members[i];
        if (member && member.account_pub === acct) {
          return {
            name: String(member.name || '成员'),
            color: (R.deps && typeof R.deps.getMemberRoleColor === 'function')
              ? R.deps.getMemberRoleColor(acct)
              : '',
            avatarUrl: '',
            avatarSha: ''
          };
        }
      }
    }
    return { name: '', color: '', avatarUrl: '', avatarSha: '' };
  };

  Core.authorNameFor = function authorNameFor(message) {
    return Core.authorMetaFor(message && message.author_account).name;
  };

  Core.myAccountPub = function myAccountPub() {
    var st = R.deps && typeof R.deps.getStatus === 'function' ? R.deps.getStatus() : null;
    return (st && st.account && st.account.account_pub) ? String(st.account.account_pub) : '';
  };

  Core.findMessageById = function findMessageById(msgId) {
    var target = String(msgId || '');
    if (!target) { return null; }
    for (var i = 0; i < state.messages.length; i += 1) {
      if (state.messages[i] && state.messages[i].msg_id === target) {
        return state.messages[i];
      }
    }
    return null;
  };
})();
