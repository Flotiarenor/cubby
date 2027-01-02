/**
 * 消息与附件渲染模块：正文安全渲染、三档附件卡片与消息 DOM 协调更新。
 *
 * 依赖 chat-core.js 提供的 window.GroupMeshChatInternal；跨模块调用统一经 Core，
 * 不再持有第二份状态或重复实现工具函数。
 */
(function () {
  'use strict';

  var Core = window.GroupMeshChatInternal;
  var R = Core.runtime;
  var state = Core.state;

  Core.withSuppressedScrollTrack = function withSuppressedScrollTrack(fn) {
    R.suppressScrollTrack = true;
    try {
      fn();
    } finally {
      if (typeof window.requestAnimationFrame === 'function') {
        window.requestAnimationFrame(function () { R.suppressScrollTrack = false; });
      } else {
        R.suppressScrollTrack = false;
      }
    }
  };

  Core.findMessageNode = function findMessageNode(box, msgId) {
    if (!box || !msgId) { return null; }
    var nodes = box.querySelectorAll('.gm-chat-msg[data-msg-id]');
    for (var i = 0; i < nodes.length; i += 1) {
      if (nodes[i].getAttribute('data-msg-id') === msgId) { return nodes[i]; }
    }
    return null;
  };

  Core.captureScrollAnchor = function captureScrollAnchor(box) {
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
  };

  Core.applyScrollAnchor = function applyScrollAnchor(box, anchor) {
    if (!box || !anchor || !anchor.msgId) { return false; }
    var node = Core.findMessageNode(box, anchor.msgId);
    if (!node) { return false; }
    var boxRect = box.getBoundingClientRect();
    var nodeRect = node.getBoundingClientRect();
    var delta = (nodeRect.top - boxRect.top) - anchor.offsetTop;
    if (Math.abs(delta) >= 1) {
      Core.withSuppressedScrollTrack(function () {
        box.scrollTop = Math.max(0, box.scrollTop + delta);
      });
    }
    return true;
  };

  Core.observeChatFeedResize = function observeChatFeedResize(box) {
    if (R.feedResizeObserver) {
      try { R.feedResizeObserver.disconnect(); } catch (_e) { /* 忽略 */ }
      R.feedResizeObserver = null;
    }
    if (!box || typeof window.ResizeObserver !== 'function') { return; }
    var feed = box.querySelector('.gm-chat-feed');
    if (!feed) { return; }
    R.feedResizeObserver = new window.ResizeObserver(function () {
      if (R.chatPinToBottom) {
        Core.withSuppressedScrollTrack(function () {
          box.scrollTop = box.scrollHeight;
        });
      } else if (R.activeScrollAnchor) {
        Core.applyScrollAnchor(box, R.activeScrollAnchor);
      }
    });
    R.feedResizeObserver.observe(feed);
  };

  function comparableMessage(value) {
    if (Array.isArray(value)) {
      return value.map(comparableMessage);
    }
    if (value && typeof value === 'object') {
      var out = {};
      Object.keys(value).sort().forEach(function (key) {
        if (key === 'reactions') { return; }
        out[key] = comparableMessage(value[key]);
      });
      return out;
    }
    return value;
  }

  Core.messagesOnlyReactionsChanged = function messagesOnlyReactionsChanged(prevList, nextList) {
    if (!Array.isArray(prevList) || !Array.isArray(nextList)) { return false; }
    if (prevList.length !== nextList.length) { return false; }
    for (var i = 0; i < prevList.length; i += 1) {
      var a = prevList[i];
      var b = nextList[i];
      if (!a || !b) { return false; }
      // 除 reactions 外的任何变化都必须走重绘/协调更新：附件 local 状态、缩略图、
      // 时长与资料都可能改变消息卡片的可见内容。
      try {
        if (JSON.stringify(comparableMessage(a)) !== JSON.stringify(comparableMessage(b))) {
          return false;
        }
      } catch (_e) {
        return false;
      }
    }
    return true;
  };

  Core.patchMessageReactionsInDom = function patchMessageReactionsInDom(msgId) {
    var box = Core.el('chat-messages');
    var msg = Core.findMessageById(msgId);
    if (!box || !msg) { return false; }
    var article = Core.findMessageNode(box, msgId);
    if (!article) { return false; }
    var content = article.querySelector('.gm-chat-msg-content');
    if (!content) { return false; }
    var me = Core.myAccountPub();
    var normalized = Core.normalizeReactions(
      msg.reactions || (msg.local && msg.local.reactions),
      me
    );
    var html = Core.renderReactionsBar(msgId, normalized);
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
  };

  function playerIsActive(player) {
    if (!player) { return false; }
    var video = player.querySelector && player.querySelector('.gm-vplayer-video');
    return Boolean(
      (video && !video.paused && !video.ended) ||
      (player.classList && player.classList.contains('is-fullscreen'))
    );
  }

  function activeVideoSha(scope) {
    if (!scope || !scope.querySelectorAll) { return ''; }
    var players = scope.querySelectorAll('.gm-vplayer');
    for (var i = 0; i < players.length; i += 1) {
      if (playerIsActive(players[i])) {
        return String(players[i].getAttribute('data-vp-sha') || '');
      }
    }
    return '';
  }

  function scopeHasVideoSha(scope, sha) {
    if (!scope || !sha || !scope.querySelectorAll) { return false; }
    var players = scope.querySelectorAll('.gm-vplayer');
    for (var i = 0; i < players.length; i += 1) {
      if (String(players[i].getAttribute('data-vp-sha') || '') === sha) { return true; }
    }
    return false;
  }

  function exitPlayers(scope) {
    if (!scope || !scope.querySelectorAll) { return; }
    var players = scope.querySelectorAll('.gm-vplayer');
    for (var i = 0; i < players.length; i += 1) {
      if (typeof players[i]._gmExitFs === 'function') {
        players[i]._gmExitFs();
      }
    }
  }

  function reconcileMessageFeed(box, oldFeed, html) {
    var tmp = document.createElement('div');
    tmp.innerHTML = html;
    var newFeed = tmp.firstElementChild;
    if (!newFeed) { return false; }
    if (!oldFeed) {
      box.innerHTML = html;
      return true;
    }
    var existing = Array.prototype.slice.call(oldFeed.children);
    var incoming = Array.prototype.slice.call(newFeed.children);
    if (existing.length === incoming.length) {
      var identical = true;
      for (var k = 0; k < existing.length; k += 1) {
        if (existing[k].outerHTML !== incoming[k].outerHTML) {
          identical = false;
          break;
        }
      }
      if (identical) { return false; }
    }
    var byMsgId = {};
    existing.forEach(function (node) {
      if (node.matches && node.matches('.gm-chat-msg[data-msg-id]')) {
        byMsgId[node.getAttribute('data-msg-id') || ''] = node;
      }
    });
    var desired = incoming.map(function (node) {
      if (node.matches && node.matches('.gm-chat-msg[data-msg-id]')) {
        var oldNode = byMsgId[node.getAttribute('data-msg-id') || ''];
        if (oldNode) {
          if (oldNode.outerHTML === node.outerHTML) { return oldNode; }
          // 正在播放/全屏的视频所在消息即使头像、缩略图或保存路径变化，也先保留
          // 原节点，避免销毁视频或中断全屏；后续重绘再补齐这些非关键更新。
          var playingSha = activeVideoSha(oldNode);
          if (playingSha && scopeHasVideoSha(node, playingSha)) {
            return oldNode;
          }
        }
      }
      return node;
    });
    var prefixMatched = true;
    var common = Math.min(existing.length, desired.length);
    for (var i = 0; i < common; i += 1) {
      if (existing[i] !== desired[i]) { prefixMatched = false; break; }
    }
    if (prefixMatched && desired.length >= existing.length) {
      for (var a = existing.length; a < desired.length; a += 1) {
        oldFeed.appendChild(desired[a]);
      }
      return true;
    }
    if (prefixMatched && desired.length < existing.length) {
      for (var r = desired.length; r < existing.length; r += 1) {
        exitPlayers(existing[r]);
      }
      for (var d = existing.length - 1; d >= desired.length; d -= 1) {
        oldFeed.removeChild(existing[d]);
      }
      return true;
    }
    var existingSet = new Set(existing);
    if (desired.length === existing.length) {
      var canReplaceInPlace = true;
      for (var c = 0; c < desired.length; c += 1) {
        if (desired[c] !== existing[c] && existingSet.has(desired[c])) {
          canReplaceInPlace = false;
          break;
        }
      }
      if (canReplaceInPlace) {
        for (var n = 0; n < desired.length; n += 1) {
          if (desired[n] !== existing[n]) {
            exitPlayers(existing[n]);
            oldFeed.replaceChild(desired[n], existing[n]);
          }
        }
        return true;
      }
    }
    // 大量插入/重排（例如加载更早消息）时整体替换，但先显式退出旧播放器的
    // 全屏态，恢复父文档 data-video-fullscreen 与宿主窗口全屏。
    existing.forEach(function (node) { exitPlayers(node); });
    box.replaceChild(newFeed, oldFeed);
    return true;
  }

  Core.renderMessages = function renderMessages() {
    var box = Core.el('chat-messages');
    if (!box) { return; }
    var oldFeed = box.querySelector('.gm-chat-feed');
    var hadRenderedFeed = Boolean(oldFeed);
    var prevScrollTop = box.scrollTop;
    var anchor = (!R.chatPinToBottom && hadRenderedFeed) ? Core.captureScrollAnchor(box) : null;
    if (anchor) { R.activeScrollAnchor = anchor; }
    if (!state.messages.length) {
      var emptyText = state.channelsUnsupported
        ? '当前版本尚未接入文字频道功能。'
        : '还没有消息，发送第一条消息开始聊天吧。';
      var emptyHtml =
        '<div class="gm-chat-feed">' +
          Core.renderWelcomeHeader() +
          '<div class="empty-state empty-state--inline"><div class="empty-state-text">' +
            Core.escapeHtml(emptyText) +
          '</div></div>' +
        '</div>';
      reconcileMessageFeed(box, oldFeed, emptyHtml);
      Core.observeChatFeedResize(box);
      return;
    }
    var byId = {};
    state.messages.forEach(function (msg) {
      if (msg && msg.msg_id) { byId[msg.msg_id] = msg; }
    });
    var me = Core.myAccountPub();
    var parts = ['<div class="gm-chat-feed">'];
    if (state.hasMore) {
      parts.push(
        '<div class="gm-chat-load-more">' +
          '<button type="button" class="btn btn-sm" id="btn-chat-load-earlier">加载更早消息</button>' +
        '</div>'
      );
    } else {
      parts.push(Core.renderWelcomeHeader());
    }
    var prevDay = '';
    var prevMsg = null;
    state.messages.forEach(function (msg) {
      if (!msg) { return; }
      var curDay = Core.dayKey(msg.created_at);
      if (curDay && curDay !== prevDay) {
        var label = Core.formatDateDivider(msg.created_at);
        if (label) {
          parts.push('<div class="gm-chat-date-divider"><span>' + Core.escapeHtml(label) + '</span></div>');
        }
        prevDay = curDay;
      }
      var sameDay = Boolean(prevMsg && Core.dayKey(prevMsg.created_at) === curDay);
      var sameAuthor = Boolean(
        prevMsg &&
        ((msg.author_account && prevMsg.author_account && msg.author_account === prevMsg.author_account) ||
         (!msg.author_account && msg.author_device && prevMsg.author_device === msg.author_device))
      );
      var gap = prevMsg ? (Number(msg.created_at || 0) - Number(prevMsg.created_at || 0)) : Infinity;
      var prevEquiv = Boolean(prevMsg && ((prevMsg.local && prevMsg.local.equivocation) || prevMsg.equivocation));
      var curEquiv = Boolean((msg.local && msg.local.equivocation) || msg.equivocation);
      var grouped = Boolean(
        sameDay && sameAuthor && isFinite(gap) && gap >= 0 && gap <= Core.GROUP_WINDOW_SECONDS &&
        !msg.reply_to && !prevEquiv && !curEquiv
      );
      var meta = Core.authorMetaFor(msg.author_account);
      var replyTarget = msg.reply_to ? byId[msg.reply_to] : null;
      var replyAuthor = replyTarget ? Core.authorMetaFor(replyTarget.author_account).name : '';
      parts.push(Core.renderMessage(msg, {
        authorName: meta.name,
        authorColor: meta.color,
        avatarUrl: meta.avatarUrl,
        avatarSha: meta.avatarSha,
        stateMap: state.attachmentStates,
        thumbMap: state.thumbUrls,
        savedPaths: state.savedPaths,
        replyText: Core.replyTextFor(msg, byId),
        replyAuthor: replyAuthor,
        grouped: grouped,
        myAccount: me
      }));
      prevMsg = msg;
    });
    parts.push('</div>');
    reconcileMessageFeed(box, oldFeed, parts.join(''));
    Core.initVideoPlayers(box);
    Core.scheduleMediaTasks();
    Core.observeChatFeedResize(box);
    if (R.chatPinToBottom) {
      Core.withSuppressedScrollTrack(function () {
        box.scrollTop = box.scrollHeight;
      });
    } else if (hadRenderedFeed) {
      if (!Core.applyScrollAnchor(box, anchor)) {
        Core.withSuppressedScrollTrack(function () {
          box.scrollTop = Math.min(prevScrollTop, Math.max(0, box.scrollHeight - box.clientHeight));
        });
      }
    }
  };

  Core.classifyAttachment = function classifyAttachment(att) {
    var mime = String(att && att.mime ? att.mime : '').toLowerCase().split(';')[0].trim();
    var name = String(att && att.name ? att.name : '');
    var ext = Core.extractFileExt(name);
    var size = Number(att && att.size ? att.size : 0);
    if (Core.isImagePreviewMime(mime)) {
      if (String(name).indexOf('__sticker__') === 0) {
        return { tier: 1, category: 'sticker', ext: ext, icon: 'star', badge: '' };
      }
      if (size > Core.TIER1_IMAGE_MAX_BYTES) {
        return { tier: 2, category: 'large-image', ext: ext, icon: 'images', badge: '大图' };
      }
      return { tier: 1, category: 'image', ext: ext, icon: 'images', badge: '' };
    }
    if (Core.isVideoPreviewMime(mime)) {
      return { tier: 2, category: 'video', ext: ext, icon: 'film', badge: '视频' };
    }
    if (Core.ARCHIVE_EXTS[ext] || /(zip|x-rar|x-7z|x-tar|gzip|x-bzip|x-xz|compressed)/.test(mime)) {
      return { tier: 3, category: 'archive', ext: ext, icon: 'file-archive', badge: '压缩包' };
    }
    if (Core.AUDIO_EXTS[ext] || /^audio\//.test(mime)) {
      return { tier: 3, category: 'audio', ext: ext, icon: 'music', badge: '音频' };
    }
    if (Core.DOC_EXTS[ext] || (mime !== 'text/html' && /^text\//.test(mime)) || mime === 'application/pdf' || mime === 'application/json') {
      return { tier: 3, category: 'doc', ext: ext, icon: 'file-text', badge: ext ? ext.slice(1).toUpperCase() : '文档' };
    }
    return { tier: 3, category: 'file', ext: ext, icon: 'file', badge: ext ? ext.slice(1).toUpperCase() : '文件' };
  };

  Core.normalizeAttachmentStateEntry = function normalizeAttachmentStateEntry(entry) {
    if (!entry) { return { state: 'remote_only' }; }
    var out = typeof entry === 'string' ? { state: entry } : Object.assign({}, entry);
    if (out.state === 'pinned') { out.state = 'cached'; }
    if (out.state === 'missing') { out.state = 'remote_only'; }
    return out;
  };

  Core.attachmentStateOf = function attachmentStateOf(message, attachment, stateMap) {
    var sha = attachment && attachment.sha256 ? String(attachment.sha256) : '';
    if (sha && stateMap && stateMap[sha]) {
      return Core.normalizeAttachmentStateEntry(stateMap[sha]);
    }
    var local = message && message.local;
    if (local && local.attachment_states && typeof local.attachment_states === 'object' && sha && local.attachment_states[sha]) {
      return Core.normalizeAttachmentStateEntry(local.attachment_states[sha]);
    }
    if (local && local.attachment_state) {
      if (typeof local.attachment_state === 'string') {
        return Core.normalizeAttachmentStateEntry({ state: local.attachment_state });
      }
      if (typeof local.attachment_state === 'object' && sha && local.attachment_state[sha]) {
        return Core.normalizeAttachmentStateEntry(local.attachment_state[sha]);
      }
    }
    return { state: 'remote_only' };
  };

  Core.attachmentProgressPct = function attachmentProgressPct(entry, fallbackTotal) {
    var done = Number(entry && entry.bytes_done ? entry.bytes_done : 0);
    var total = Number(entry && entry.total_bytes ? entry.total_bytes : fallbackTotal || 0);
    if (total <= 0) { return -1; }
    return Math.max(0, Math.min(100, Math.round(done * 100 / total)));
  };

  Core.attachmentStateLabel = function attachmentStateLabel(entry, fallbackTotal) {
    var code = entry && entry.state ? String(entry.state) : 'remote_only';
    if (code === 'cached') { return '已缓存'; }
    if (code === 'fetching') {
      var pct = Core.attachmentProgressPct(entry, fallbackTotal);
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
  };

  Core.renderAttachmentHtml = function renderAttachmentHtml(message, attachment, options) {
    var opts = options || {};
    var sha = attachment && attachment.sha256 ? String(attachment.sha256) : '';
    var name = attachment && attachment.name ? String(attachment.name) : '附件';
    var size = Number(attachment && attachment.size ? attachment.size : 0);
    var sizeText = Core.formatSize(size);
    var durationText = Core.formatDuration(attachment && attachment.duration_ms);
    var info = Core.classifyAttachment(attachment);
    var entry = Core.attachmentStateOf(message, attachment, opts.stateMap);
    var code = entry && entry.state ? String(entry.state) : 'remote_only';
    var saved = sha && opts.savedPaths ? opts.savedPaths[sha] : '';
    var thumbUrl = (sha && opts.thumbMap && opts.thumbMap[sha])
      ? Core.sanitizePreviewUrl(opts.thumbMap[sha])
      : Core.sanitizePreviewUrl(entry && entry.thumb_url);
    var pct = Core.attachmentProgressPct(entry, size);

    // Tier 1：透明贴纸（__sticker__*）与小图片 / GIF（<= 10 MiB）
    if (info.tier === 1) {
      var isSticker = Core.isStickerAttachment(attachment);
      var inlineUrl = code === 'cached' ? Core.sanitizePreviewUrl(entry && entry.url) : '';
      var collectBtn = sha
        ? '<button type="button" class="gm-media-collect-btn" data-chat-collect-sticker="' + Core.escapeHtml(sha) + '"' +
            ' title="' + (isSticker ? '收藏到表情包' : '收藏为表情包') + '"' +
            ' aria-label="' + (isSticker ? '收藏到表情包' : '收藏为表情包') + '">' +
            Core.iconSvg('star') +
          '</button>'
        : '';
      if (isSticker) {
        if (inlineUrl) {
          var stickerPackId = Core.stickerPackIdFromName(name);
          var stickerAuthor = String(message && message.author_device || '');
          var stickerMsgId = String(message && message.msg_id || '');
          return (
            '<div class="gm-media-tier1 gm-media-sticker-wrap" data-attachment-sha="' + Core.escapeHtml(sha) + '" data-tier="1" data-sticker="1">' +
              '<img class="gm-media-sticker" src="' + Core.escapeHtml(inlineUrl) + '" alt="表情贴纸" loading="lazy"' +
                ' data-sticker-sha="' + Core.escapeHtml(sha) + '"' +
                ' data-sticker-pack="' + Core.escapeHtml(stickerPackId) + '"' +
                ' data-sticker-author="' + Core.escapeHtml(stickerAuthor) + '"' +
                ' data-sticker-msg="' + Core.escapeHtml(stickerMsgId) + '">' +
              collectBtn +
            '</div>'
          );
        }
        if (code === 'failed') {
          return (
            '<div class="gm-media-tier1 gm-media-sticker-wrap is-failed" data-attachment-sha="' + Core.escapeHtml(sha) + '" data-tier="1" data-sticker="1">' +
              '<button type="button" class="gm-media-sticker-ph is-failed" data-chat-fetch="' + Core.escapeHtml(sha) + '" title="点击重试加载贴纸">' +
                Core.iconSvg('star') +
                '<span>加载失败 · 重试</span>' +
              '</button>' +
            '</div>'
          );
        }
        return (
          '<div class="gm-media-tier1 gm-media-sticker-wrap is-loading" data-attachment-sha="' + Core.escapeHtml(sha) + '" data-tier="1" data-sticker="1">' +
            '<div class="gm-media-sticker-ph">' +
              Core.iconSvg(code === 'fetching' ? 'loader' : 'star', code === 'fetching' ? 'gm-spin' : '') +
              '<span>' + Core.escapeHtml(code === 'fetching' ? Core.attachmentStateLabel(entry, size) : '加载中…') + '</span>' +
            '</div>' +
          '</div>'
        );
      }
      if (inlineUrl) {
        return (
          '<div class="gm-media-tier1" data-attachment-sha="' + Core.escapeHtml(sha) + '" data-tier="1">' +
            '<div class="gm-media-t1-frame">' +
              '<button type="button" class="gm-media-img-btn" data-chat-lightbox="' + Core.escapeHtml(sha) + '"' +
                ' title="查看大图：' + Core.escapeHtml(name) + '">' +
                '<img class="gm-chat-preview gm-media-img" src="' + Core.escapeHtml(inlineUrl) +
                  '" alt="' + Core.escapeHtml(name) + '" loading="lazy">' +
              '</button>' +
              collectBtn +
            '</div>' +
            (saved
              ? '<div class="gm-chat-saved-path">已保存到：<code>' + Core.escapeHtml(saved) + '</code></div>'
              : '') +
          '</div>'
        );
      }
      if (code === 'failed') {
        return (
          '<div class="gm-media-tier1 gm-media-placeholder is-failed" data-attachment-sha="' + Core.escapeHtml(sha) + '" data-tier="1">' +
            '<div class="gm-media-ph-icon">' + Core.iconSvg('images') + '</div>' +
            '<div class="gm-media-ph-text">' +
              '<span class="gm-chat-attachment-name">' + Core.escapeHtml(name) + '</span>' +
              '<span class="gm-chat-att-error">' + Core.escapeHtml(String(entry.error || '图片加载失败')) + '</span>' +
            '</div>' +
            (sha
              ? '<button type="button" class="btn btn-sm" data-chat-fetch="' + Core.escapeHtml(sha) + '">重试</button>'
              : '') +
          '</div>'
        );
      }
      return (
        '<div class="gm-media-tier1 gm-media-placeholder" data-attachment-sha="' + Core.escapeHtml(sha) + '" data-tier="1">' +
          '<div class="gm-media-ph-icon">' + Core.iconSvg('images') + '</div>' +
          '<div class="gm-media-ph-text">' +
            '<span class="gm-chat-attachment-name">' + Core.escapeHtml(name) + '</span>' +
            '<span class="gm-hint-inline">' + Core.escapeHtml(sizeText) + ' · ' +
              '<span class="gm-chat-att-state" data-state="' + Core.escapeHtml(code) + '">' +
                Core.escapeHtml(code === 'fetching' ? Core.attachmentStateLabel(entry, size) : '正在加载图片…') +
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
          var videoUrl = Core.sanitizeMediaUrl(entry && entry.url);
          if (videoUrl) {
            return (
              '<div class="gm-media-tier2 is-cached" data-attachment-sha="' + Core.escapeHtml(sha) + '" data-tier="2">' +
                Core.renderVideoPlayerHtml(videoUrl, thumbUrl, name, sha, durationText) +
                '<div class="gm-media-caption">' +
                  '<span class="gm-media-caption-name">' + Core.escapeHtml(name) + '</span>' +
                  '<span class="gm-hint-inline">' +
                    (durationText ? (Core.escapeHtml(durationText) + ' · ') : '') +
                    Core.escapeHtml(sizeText) +
                  '</span>' +
                  (sha
                    ? '<button type="button" class="gm-media-save-btn" data-chat-save="' + Core.escapeHtml(sha) + '">' +
                        Core.iconSvg('download') + '<span>保存到本地</span></button>'
                    : '') +
                '</div>' +
                (saved ? '<div class="gm-chat-saved-path">已保存到：<code>' + Core.escapeHtml(saved) + '</code></div>' : '') +
              '</div>'
            );
          }
        } else {
          var largeImgUrl = Core.sanitizePreviewUrl(entry && entry.url);
          if (largeImgUrl) {
            return (
              '<div class="gm-media-tier2 is-cached" data-attachment-sha="' + Core.escapeHtml(sha) + '" data-tier="2">' +
                '<button type="button" class="gm-media-img-btn" data-chat-lightbox="' + Core.escapeHtml(sha) + '"' +
                  ' title="查看大图：' + Core.escapeHtml(name) + '">' +
                  '<img class="gm-chat-preview gm-media-img" src="' + Core.escapeHtml(largeImgUrl) +
                    '" alt="' + Core.escapeHtml(name) + '" loading="lazy">' +
                '</button>' +
                '<div class="gm-media-caption">' +
                  '<span class="gm-media-caption-name">' + Core.escapeHtml(name) + '</span>' +
                  '<span class="gm-hint-inline">' + Core.escapeHtml(sizeText) + '</span>' +
                  (sha
                    ? '<button type="button" class="gm-media-save-btn" data-chat-save="' + Core.escapeHtml(sha) + '">' +
                        Core.iconSvg('download') + '<span>保存到本地</span></button>'
                    : '') +
                '</div>' +
                (saved ? '<div class="gm-chat-saved-path">已保存到：<code>' + Core.escapeHtml(saved) + '</code></div>' : '') +
              '</div>'
            );
          }
        }
      }

      var isFetching = code === 'fetching';
      var isFailed = code === 'failed';
      var centerIcon = isFetching
        ? Core.iconSvg('loader', 'gm-spin')
        : (info.category === 'video' ? Core.iconSvg('play', 'gm-media-play-glyph') : Core.iconSvg('download'));
      var topLine = isFetching
        ? (pct >= 0 ? ('已下载 ' + pct + '%') : '下载中…')
        : (durationText || info.badge);
      var subLine = isFailed ? '点击重试' : sizeText;
      var cardClasses = 'gm-media-card' +
        (isFetching ? ' is-fetching' : '') +
        (isFailed ? ' is-failed' : '') +
        (thumbUrl ? ' has-thumb' : '');

      return (
        '<div class="gm-media-tier2" data-attachment-sha="' + Core.escapeHtml(sha) + '" data-tier="2">' +
          '<button type="button" class="' + cardClasses + '"' +
            (sha && !isFetching ? (' data-chat-fetch="' + Core.escapeHtml(sha) + '"') : '') +
            (isFetching ? ' disabled' : '') +
            ' aria-label="' + Core.escapeHtml((info.category === 'video' ? '下载视频：' : '下载大图：') + name + ' ' + sizeText) + '">' +
            (thumbUrl
              ? '<img class="gm-media-thumb-bg" src="' + Core.escapeHtml(thumbUrl) + '" alt="" loading="lazy">'
              : '<span class="gm-media-thumb-fallback" aria-hidden="true">' + Core.iconSvg(info.icon) + '</span>') +
            '<span class="gm-media-pill-tl">' +
              Core.iconSvg(isFetching ? 'loader' : 'download', isFetching ? 'gm-spin' : '') +
              '<span class="gm-media-pill-lines">' +
                '<span class="gm-media-pill-top">' + Core.escapeHtml(topLine) + '</span>' +
                '<span class="gm-media-pill-sub">' + Core.escapeHtml(subLine) + '</span>' +
              '</span>' +
            '</span>' +
            '<span class="gm-media-center-btn">' + centerIcon + '</span>' +
            '<span class="gm-media-pill-bl">' +
              '<span class="gm-media-pill-name">' + Core.escapeHtml(name) + '</span>' +
              (isFailed && entry.error
                ? '<span class="gm-media-pill-err">' + Core.escapeHtml(String(entry.error)) + '</span>'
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
        var previewBtnHtml = Core.isTextPreviewableAttachment(attachment)
          ? ('<button type="button" class="btn btn-sm gm-file-action-btn" data-chat-text-preview="' +
              Core.escapeHtml(sha) + '">' + Core.iconSvg('file-text') + '<span>预览</span></button>')
          : '';
        actionHtml = previewBtnHtml +
          '<button type="button" class="btn btn-sm gm-file-action-btn" data-chat-save="' +
          Core.escapeHtml(sha) + '">' + Core.iconSvg('download') + '<span>保存到本地</span></button>';
      } else if (code === 'fetching') {
        actionHtml = '<span class="gm-file-pct-pill">' +
          Core.escapeHtml(pct >= 0 ? (pct + '%') : '下载中…') + '</span>';
      } else if (code === 'failed') {
        actionHtml = '<button type="button" class="btn btn-sm gm-file-action-btn" data-chat-fetch="' +
          Core.escapeHtml(sha) + '">重试</button>';
      } else {
        actionHtml = '<button type="button" class="btn btn-sm gm-file-action-btn" data-chat-fetch="' +
          Core.escapeHtml(sha) + '">' + Core.iconSvg('download') + '<span>下载</span></button>';
      }
    }

    return (
      '<div class="gm-chat-attachment gm-file-card gm-file-card--' + Core.escapeHtml(info.category) + '"' +
        ' data-attachment-sha="' + Core.escapeHtml(sha) + '" data-tier="3">' +
        '<div class="gm-file-card-main">' +
          '<div class="gm-file-card-icon" aria-hidden="true">' + Core.iconSvg(info.icon) + '</div>' +
          '<div class="gm-file-card-body">' +
            '<div class="gm-file-card-name" title="' + Core.escapeHtml(name) + '">' + Core.escapeHtml(name) + '</div>' +
            '<div class="gm-file-card-meta">' +
              (info.badge ? '<span class="gm-file-badge">' + Core.escapeHtml(info.badge) + '</span>' : '') +
              '<span>' + Core.escapeHtml(sizeText) + '</span>' +
              '<span class="gm-chat-att-state" data-state="' + Core.escapeHtml(code) + '">' +
                Core.escapeHtml(Core.attachmentStateLabel(entry, size)) +
              '</span>' +
            '</div>' +
          '</div>' +
          '<div class="gm-file-card-actions">' + actionHtml + '</div>' +
        '</div>' +
        (code === 'fetching' && pct >= 0
          ? '<div class="gm-file-progress"><div class="gm-file-progress-fill" style="width:' + pct + '%"></div></div>'
          : '') +
        (entry && entry.error
          ? '<div class="gm-chat-att-error">' + Core.escapeHtml(String(entry.error)) + '</div>'
          : '') +
        (saved
          ? '<div class="gm-chat-saved-path">已保存到：<code>' + Core.escapeHtml(saved) + '</code></div>'
          : '') +
      '</div>'
    );
  };

  Core.renderMessage = function renderMessage(message, options) {
    var msg = message || {};
    var opts = options || {};
    var msgId = String(msg.msg_id || '');
    var body = String(msg.body === null || msg.body === undefined ? '' : msg.body);
    var authorAccount = String(msg.author_account || '');
    var authorName = opts.authorName
      ? String(opts.authorName)
      : Core.shortKey(msg.author_device || authorAccount || '成员');
    var safeColor = Core.sanitizeColor(opts.authorColor);
    var safeAvatar = Core.sanitizePreviewUrl(opts.avatarUrl);
    var equivocation = Boolean(
      (msg.local && msg.local.equivocation) || msg.equivocation
    );
    var attachments = Array.isArray(msg.attachments) ? msg.attachments : [];
    var grouped = Boolean(opts.grouped && !msg.reply_to && !equivocation);
    var hue = Core.avatarHue(authorAccount || msg.author_device || authorName);
    var reactions = Core.normalizeReactions(
      msg.reactions || (msg.local && msg.local.reactions),
      opts.myAccount || ''
    );
    var authorAttr = authorAccount
      ? (' data-open-profile="' + Core.escapeHtml(authorAccount) + '"')
      : '';
    var avatarInner = safeAvatar
      ? ('<img class="gm-chat-avatar-img" src="' + Core.escapeHtml(safeAvatar) +
          '" alt=""' + (opts.avatarSha ? (' data-avatar-sha="' + Core.escapeHtml(opts.avatarSha) + '"') : '') + '>')
      : Core.escapeHtml(Core.avatarInitial(authorName));
    var html = '';

    if (grouped) {
      html +=
        '<article class="gm-chat-msg gm-chat-msg--grouped" data-msg-id="' + Core.escapeHtml(msgId) + '">' +
          '<span class="gm-chat-gutter-time" aria-hidden="true">' + Core.escapeHtml(Core.formatClockTime(msg.created_at)) + '</span>' +
          '<div class="gm-chat-msg-content">' +
            (body ? '<div class="gm-chat-msg-body">' + Core.renderMessageBody(body) + '</div>' : '') +
            (attachments.length
              ? '<div class="gm-chat-attachments">' + attachments.map(function (att) {
                  return Core.renderAttachmentHtml(msg, att, opts);
                }).join('') + '</div>'
              : '') +
            Core.renderReactionsBar(msgId, reactions) +
          '</div>' +
          Core.renderQuickActionsBar(msgId, Boolean(body.trim())) +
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
          '<button type="button" class="gm-chat-reply-ref" data-chat-jump="' + Core.escapeHtml(String(msg.reply_to)) + '"' +
            ' title="跳转到原消息">' +
            (replyAuthor
              ? '<span class="gm-chat-reply-author">@' + Core.escapeHtml(replyAuthor) + '</span>'
              : '<span class="gm-chat-reply-author gm-mono">' + Core.escapeHtml(Core.shortKey(msg.reply_to)) + '</span>') +
            (replySnippet
              ? '<span class="gm-chat-reply-snippet">' + Core.escapeHtml(replySnippet) + '</span>'
              : '<span class="gm-chat-reply-snippet is-muted">查看原消息</span>') +
          '</button>' +
        '</div>';
    }

    var avatarHtml = authorAccount
      ? ('<button type="button" class="gm-chat-avatar gm-chat-avatar-btn" style="--gm-hue:' + hue + '"' +
          authorAttr + ' aria-label="查看 ' + Core.escapeHtml(authorName) + ' 的资料">' + avatarInner + '</button>')
      : ('<div class="gm-chat-avatar" aria-hidden="true" style="--gm-hue:' + hue + '">' + avatarInner + '</div>');

    var authorHtml = authorAccount
      ? ('<button type="button" class="gm-chat-author gm-chat-author-btn"' +
          (safeColor ? (' style="color:' + Core.escapeHtml(safeColor) + '"') : '') +
          authorAttr + '>' + Core.escapeHtml(authorName) + '</button>')
      : ('<strong class="gm-chat-author"' +
          (safeColor ? (' style="color:' + Core.escapeHtml(safeColor) + '"') : '') +
          '>' + Core.escapeHtml(authorName) + '</strong>');

    html +=
      '<article class="gm-chat-msg' + (msg.reply_to ? ' gm-chat-msg--has-reply' : '') + '"' +
        ' data-msg-id="' + Core.escapeHtml(msgId) + '">' +
        replyBlock +
        '<div class="gm-chat-msg-main">' +
          avatarHtml +
          '<div class="gm-chat-msg-content">' +
            '<header class="gm-chat-msg-head">' +
              authorHtml +
              '<span class="gm-chat-time">' + Core.escapeHtml(Core.formatTime(msg.created_at)) + '</span>' +
              (equivocation
                ? '<span class="gm-badge gm-badge-danger">消息记录存在冲突</span>'
                : '') +
            '</header>' +
            (body ? '<div class="gm-chat-msg-body">' + Core.renderMessageBody(body) + '</div>' : '') +
            (attachments.length
              ? '<div class="gm-chat-attachments">' + attachments.map(function (att) {
                  return Core.renderAttachmentHtml(msg, att, opts);
                }).join('') + '</div>'
              : '') +
            Core.renderReactionsBar(msgId, reactions) +
          '</div>' +
        '</div>' +
        Core.renderQuickActionsBar(msgId, Boolean(body.trim())) +
      '</article>';
    return html;
  };

  /**
   * 局部替换某个附件的 DOM 卡片，避免仅附件状态/缩略图变化时重绘整条消息或销毁
   * 同消息内正在播放的视频。返回 true 表示已处理（包含活动视频保持原样的情形）。
   */
  Core.patchAttachmentDom = function patchAttachmentDom(sha) {
    var target = String(sha || '');
    var box = Core.el('chat-messages');
    if (!box || !target) { return false; }
    var nodes = box.querySelectorAll('[data-attachment-sha]');
    var touched = false;
    for (var i = 0; i < nodes.length; i += 1) {
      var node = nodes[i];
      if (String(node.getAttribute('data-attachment-sha') || '') !== target) { continue; }
      var article = node.closest ? node.closest('.gm-chat-msg[data-msg-id]') : null;
      if (!article) { continue; }
      var msgId = article.getAttribute('data-msg-id') || '';
      var msg = Core.findMessageById(msgId);
      if (!msg) { continue; }
      var atts = Array.isArray(msg.attachments) ? msg.attachments : [];
      var attachment = null;
      for (var j = 0; j < atts.length; j += 1) {
        if (atts[j] && String(atts[j].sha256 || '') === target) {
          attachment = atts[j];
          break;
        }
      }
      if (!attachment) { continue; }
      var player = node.querySelector('.gm-vplayer');
      if (player && playerIsActive(player)) {
        touched = true;
        continue;
      }
      var tmp = document.createElement('div');
      tmp.innerHTML = Core.renderAttachmentHtml(msg, attachment, {
        stateMap: state.attachmentStates,
        thumbMap: state.thumbUrls,
        savedPaths: state.savedPaths
      });
      var replacement = tmp.firstElementChild;
      if (!replacement || replacement.outerHTML === node.outerHTML) {
        touched = true;
        continue;
      }
      exitPlayers(node);
      if (node.parentNode) {
        node.parentNode.replaceChild(replacement, node);
        Core.initVideoPlayers(replacement);
      }
      touched = true;
    }
    return touched;
  };

  Core.refreshAttachmentView = function refreshAttachmentView(sha) {
    if (!Core.patchAttachmentDom(sha)) {
      Core.renderMessages();
    }
  };
})();
