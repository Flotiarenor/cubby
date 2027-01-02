/**
 * 频道与会话模块：空间上下文、频道/消息加载、已读、草稿与消息发送。
 *
 * 依赖 chat-core.js 提供的 window.GroupMeshChatInternal；跨模块调用统一经 Core，
 * 不再持有第二份状态或重复实现工具函数。
 */
(function () {
  'use strict';

  var Core = window.GroupMeshChatInternal;
  var R = Core.runtime;
  var state = Core.state;

  Core.renderHeader = function renderHeader() {
    var nameEl = Core.el('chat-channel-name');
    var topicEl = Core.el('chat-channel-topic');
    var manageBtn = Core.el('btn-chat-manage');
    var archivedBtn = Core.el('btn-chat-archived');
    var input = Core.el('chat-input');
    var sendBtn = Core.el('btn-chat-send');
    var emojiBtn = Core.el('btn-chat-emoji');
    var attachBtn = Core.el('btn-chat-attach');
    var ch = Core.findChannel(state.activeChannelId);
    var displayName = ch
      ? Core.displayChannelName(ch.channel_id, ch.name)
      : Core.displayChannelName(state.activeChannelId, '');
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
    Core.syncSendButtonState();
    var panel = Core.el('panel-chat');
    if (panel) {
      panel.setAttribute('data-title', displayName || '文字频道');
      panel.setAttribute('data-sub', subtitle);
    }
  };

  Core.renderNotices = function renderNotices() {
    var box = Core.el('chat-notices');
    if (!box) { return; }
    if (!state.noticeItems.length) {
      box.hidden = true;
      box.innerHTML = '';
      return;
    }
    box.hidden = false;
    box.innerHTML = state.noticeItems.map(function (item) {
      var level = item.level === 'danger' ? ' danger' : (item.level === 'muted' ? ' muted' : '');
      return '<div class="gm-chat-notice' + level + '">' + Core.escapeHtml(item.text) + '</div>';
    }).join('');
  };

  Core.renderWelcomeHeader = function renderWelcomeHeader() {
    var ch = Core.findChannel(state.activeChannelId);
    var displayName = ch
      ? Core.displayChannelName(ch.channel_id, ch.name)
      : Core.displayChannelName(state.activeChannelId, '');
    var topic = ch && ch.topic ? ch.topic : '这里是空间的私密文字频道，消息仅在成员设备间加密同步。';
    return (
      '<div class="gm-chat-welcome">' +
        '<div class="gm-chat-welcome-icon" aria-hidden="true">#</div>' +
        '<h3 class="gm-chat-welcome-title">欢迎来到 #' + Core.escapeHtml(displayName) + '</h3>' +
        '<p class="gm-chat-welcome-sub">' + Core.escapeHtml(topic) + '</p>' +
      '</div>'
    );
  };

  Core.renderReplyBar = function renderReplyBar() {
    var bar = Core.el('chat-reply-bar');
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
    var snippet = target ? String(target.body || '').slice(0, 80) : Core.shortKey(state.replyTo);
    bar.innerHTML =
      '<span>正在回复 <span class="gm-mono">' + Core.escapeHtml(Core.shortKey(state.replyTo)) + '</span>' +
        (snippet ? ('：' + Core.escapeHtml(snippet)) : '') + '</span>' +
      '<button type="button" class="btn btn-sm" id="btn-chat-cancel-reply">取消回复</button>';
  };

  Core.scrollToBottom = function scrollToBottom() {
    R.chatPinToBottom = true;
    R.activeScrollAnchor = null;
    var box = Core.el('chat-messages');
    if (box) {
      Core.withSuppressedScrollTrack(function () {
        box.scrollTop = box.scrollHeight;
      });
    }
  };

  Core.resetSpaceState = function resetSpaceState(spaceId) {
    Core.stopAllFetchTimers();
    Core.closeLightbox();
    Core.closeAttachMenu();
    Core.hideEmojiPopover();
    state.pendingAttachments.forEach(Core.revokeItemUrls);
    state.uploads.forEach(function (task) {
      task.aborted = true;
      Core.abortServerUpload(task);
      Core.revokeItemUrls(task);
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
  };

  Core.setSpaceContext = function setSpaceContext(spaceId) {
    var next = spaceId || '';
    if (!next) {
      Core.resetSpaceState('');
      Core.renderHeader();
      Core.renderMessages();
      Core.renderReplyBar();
      Core.renderAttachmentBar();
      Core.renderNotices();
      Core.notifyChannelsChanged();
      return Promise.resolve();
    }
    if (state.spaceId === next) {
      return Core.loadChannels({ reloadMessages: true });
    }
    Core.resetSpaceState(next);
    Core.renderHeader();
    Core.renderMessages();
    Core.renderReplyBar();
    Core.renderAttachmentBar();
    Core.renderNotices();
    return Core.loadChannels({ reloadMessages: false });
  };

  Core.pickFallbackChannelId = function pickFallbackChannelId() {
    var general = Core.findChannel('general');
    if (general && !general.archived) { return 'general'; }
    return '';
  };

  Core.reconcileActiveChannel = function reconcileActiveChannel() {
    if (state.activeChannelId && Core.isUsableChannel(state.activeChannelId)) {
      return false;
    }
    var fallback = Core.pickFallbackChannelId();
    var changed = state.activeChannelId !== fallback;
    state.activeChannelId = fallback;
    if (changed) {
      state.messages = [];
      state.hasMore = false;
      state.nextCursor = null;
      state.loadedKey = '';
      state.replyTo = '';
      Core.renderReplyBar();
    }
    return changed;
  };

  Core.loadChannels = function loadChannels(options) {
    var opts = options || {};
    var sid = state.spaceId;
    if (!sid || !R.deps) { return Promise.resolve(); }
    var seq = state.channelsSeq + 1;
    state.channelsSeq = seq;
    return Core.call('list_channels', { space_id: sid }).then(function (res) {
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
        Core.reconcileActiveChannel();
        if (!state.channelsUnsupported) {
          state.noticeItems = [{ level: 'warn', text: Core.errorText(res, '读取文字频道失败') }];
        } else {
          state.noticeItems = [{ level: 'muted', text: '当前版本尚未接入文字频道功能。' }];
        }
        Core.renderHeader();
        Core.renderMessages();
        Core.renderNotices();
        Core.notifyChannelsChanged();
        if (R.deps.isChatActive && R.deps.isChatActive() && !state.loading) {
          return Core.loadMessages({ reset: true });
        }
        return;
      }
      state.channelsUnsupported = false;
      var rawChannels = Array.isArray(res.channels) ? res.channels : [];
      state.channels = rawChannels.map(Core.normalizeChannel).filter(function (item) {
        return Boolean(item.channel_id);
      });
      state.canManage = typeof res.can_manage === 'boolean'
        ? res.can_manage
        : Core.deriveCanManage();
      state.channelsLoaded = true;
      Core.reconcileActiveChannel();
      Core.renderHeader();
      Core.renderMessages();
      Core.notifyChannelsChanged();
      if (opts.reloadMessages !== false && state.activeChannelId && R.deps.isChatActive && R.deps.isChatActive()) {
        if (Core.isUsableChannel(state.activeChannelId) && !state.loading) {
          return Core.loadMessages({ reset: true });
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
      Core.renderHeader();
      Core.renderNotices();
      Core.notifyChannelsChanged();
    });
  };

  Core.loadMessages = function loadMessages(options) {
    var opts = options || {};
    var sid = state.spaceId;
    var cid = state.activeChannelId;
    if (!sid || !cid || !R.deps) { return Promise.resolve(); }
    var args = { space_id: sid, channel_id: cid, limit: 50 };
    if (!opts.reset && state.nextCursor) {
      args.before_cursor = state.nextCursor;
    }
    var seq = state.messagesSeq + 1;
    state.messagesSeq = seq;
    state.loading = true;
    return Core.call('list_messages', args).then(function (res) {
      state.loading = false;
      if (state.spaceId !== sid || state.activeChannelId !== cid || state.messagesSeq !== seq) { return; }
      if (!res || res.success === false) {
        var code = res && res.code ? String(res.code) : '';
        state.noticeItems = [{
          level: code === 'unsupported' ? 'muted' : 'warn',
          text: code === 'unsupported'
            ? '当前版本尚未接入文字频道功能。'
            : Core.errorText(res, '读取消息失败')
        }];
        state.loadedKey = sid + ':' + cid;
        Core.renderNotices();
        Core.renderMessages();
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
        Core.renderNotices();
        if (sameChannel && Core.messagesOnlyReactionsChanged(prevMessages, incoming)) {
          for (var ri = 0; ri < incoming.length; ri += 1) {
            if (incoming[ri] && incoming[ri].msg_id) {
              Core.patchMessageReactionsInDom(incoming[ri].msg_id);
            }
          }
        } else {
          if (!sameChannel) {
            R.chatPinToBottom = true;
            R.activeScrollAnchor = null;
          }
          Core.renderMessages();
          if (!sameChannel) {
            Core.scrollToBottom();
          }
        }
      } else {
        var box = Core.el('chat-messages');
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
        Core.renderNotices();
        Core.renderMessages();
        if (box) {
          box.scrollTop = box.scrollHeight - oldHeight + oldTop;
        }
      }
      Core.seedAttachmentStates();
      if (opts.reset) {
        Core.markReadIfVisible();
      }
    }).catch(function (err) {
      state.loading = false;
      if (state.spaceId !== sid || state.activeChannelId !== cid || state.messagesSeq !== seq) { return; }
      state.noticeItems = [{ level: 'warn', text: '读取消息失败：' + String(err && err.message ? err.message : err) }];
      Core.renderNotices();
    });
  };

  Core.seedAttachmentStates = function seedAttachmentStates() {
    state.messages.forEach(function (msg) {
      if (!msg || !Array.isArray(msg.attachments)) { return; }
      msg.attachments.forEach(function (att) {
        if (!att || !att.sha256) { return; }
        var sha = String(att.sha256);
        if (state.attachmentStates[sha]) { return; }
        var detailed = msg.local && msg.local.attachment_states && msg.local.attachment_states[sha];
        if (detailed && typeof detailed === 'object') {
          var norm = Core.normalizeAttachmentStateEntry(detailed);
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
          Core.startAttachmentPoll(sha);
        }
      });
    });
  };

  Core.markReadIfVisible = function markReadIfVisible() {
    if (!state.spaceId || !state.activeChannelId || !R.deps) { return; }
    if (R.deps.isChatActive && !R.deps.isChatActive()) { return; }
    if (typeof document !== 'undefined' && document.visibilityState === 'hidden') { return; }
    var channel = Core.findChannel(state.activeChannelId);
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
    Core.call('mark_channel_read', args).then(function (res) {
      if (state.spaceId !== args.space_id || state.activeChannelId !== args.channel_id) { return; }
      if (!res || res.success === false) {
        delete state.lastMarkedArrival[key];
        return;
      }
      var target = Core.findChannel(args.channel_id);
      if (target) {
        target.unread_count = typeof res.unread_count === 'number' ? res.unread_count : 0;
      }
      Core.renderHeader();
      Core.notifyChannelsChanged();
    }).catch(function () {
      delete state.lastMarkedArrival[key];
    });
  };

  Core.setActiveChannel = function setActiveChannel(channelId) {
    var next = String(channelId || 'general');
    var key = state.spaceId + ':' + next;
    var same = state.activeChannelId === next && state.loadedKey === key;
    state.activeChannelId = next;
    if (same) {
      Core.renderHeader();
      return Promise.resolve();
    }
    state.messages = [];
    state.hasMore = false;
    state.nextCursor = null;
    state.noticeItems = [];
    state.replyTo = '';
    state.loadedKey = '';
    Core.renderHeader();
    Core.renderReplyBar();
    Core.renderNotices();
    Core.renderMessages();
    if (!state.spaceId || !R.deps || !state.channelsLoaded) { return Promise.resolve(); }
    return Core.loadMessages({ reset: true });
  };

  Core.payloadKeyFor = function payloadKeyFor(body, replyTo, attachments) {
    var refs = attachments.map(function (ref) {
      return String(ref.upload_id || '') + ':' + String(ref.sha256 || '');
    }).join(',');
    return [state.spaceId, state.activeChannelId, body, replyTo || '', refs].join('|');
  };

  Core.utf8ByteLength = function utf8ByteLength(text) {
    if (typeof TextEncoder !== 'undefined') {
      return new TextEncoder().encode(String(text || '')).length;
    }
    return unescape(encodeURIComponent(String(text || ''))).length;
  };

  Core.setSending = function setSending(sending) {
    state.sending = sending;
    var btn = Core.el('btn-chat-send');
    if (btn) { btn.disabled = sending; }
  };

  Core.clearDraft = function clearDraft() {
    var input = Core.el('chat-input');
    if (input) {
      input.value = '';
      input.style.height = 'auto';
    }
    state.pendingAttachments.forEach(Core.revokeItemUrls);
    state.replyTo = '';
    state.pendingAttachments = [];
    state.inputNonce = '';
    state.inputNonceKey = '';
    Core.renderReplyBar();
    Core.renderAttachmentBar();
    Core.syncSendButtonState();
  };

  Core.commitSentDraft = function commitSentDraft(sent) {
    var snapshot = sent || {};
    var input = Core.el('chat-input');
    var currentBody = input ? String(input.value || '') : '';
    var bodyStillSent = currentBody === String(snapshot.body || '');
    if (bodyStillSent && input) {
      input.value = '';
      input.style.height = 'auto';
    }
    var sentKeys = {};
    (snapshot.attachments || []).forEach(function (ref) {
      if (ref && ref.upload_id) {
        sentKeys[String(ref.upload_id) + ':' + String(ref.sha256 || '')] = true;
      }
    });
    var removed = [];
    state.pendingAttachments = state.pendingAttachments.filter(function (item) {
      var key = String(item && item.upload_id || '') + ':' + String(item && item.sha256 || '');
      if (sentKeys[key]) {
        removed.push(item);
        return false;
      }
      return true;
    });
    removed.forEach(function (item) { Core.revokeItemUrls(item); });
    if (state.replyTo === String(snapshot.replyTo || '')) {
      state.replyTo = '';
    }
    if (!bodyStillSent || state.pendingAttachments.length || state.replyTo) {
      state.inputNonce = '';
      state.inputNonceKey = '';
    } else if (!currentBody && !state.pendingAttachments.length && !state.replyTo) {
      state.inputNonce = '';
      state.inputNonceKey = '';
    }
    Core.renderReplyBar();
    Core.renderAttachmentBar();
    Core.syncSendButtonState();
  };

  Core.sendCurrent = function sendCurrent() {
    if (state.sending || !state.spaceId || !state.activeChannelId || !R.deps) { return; }
    var channel = Core.findChannel(state.activeChannelId);
    if (channel && channel.archived) {
      Core.showError('该频道已归档，不能发送消息。');
      return;
    }
    var input = Core.el('chat-input');
    var body = input ? String(input.value || '') : '';
    if (!body.trim() && !state.pendingAttachments.length) { return; }
    if (Array.from(body).length > Core.MAX_BODY_CHARS || Core.utf8ByteLength(body) > Core.MAX_BODY_BYTES) {
      Core.showError('消息内容过长（最多 4000 字符 / 16 KiB）。');
      return;
    }
    if (state.pendingAttachments.length > Core.MAX_ATTACHMENTS) {
      Core.showError('每条消息最多 4 个附件。');
      return;
    }
    var key = Core.payloadKeyFor(body, state.replyTo, state.pendingAttachments);
    if (state.inputNonceKey !== key || !state.inputNonce) {
      state.inputNonceKey = key;
      state.inputNonce = Core.randomHex32();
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
    Core.setSending(true);
    var sentDraft = {
      body: body,
      replyTo: state.replyTo,
      attachments: state.pendingAttachments.map(function (ref) {
        return { upload_id: ref.upload_id, sha256: ref.sha256 };
      })
    };
    Core.call('send_message', args).then(function (res) {
      if (state.spaceId !== args.space_id || state.activeChannelId !== args.channel_id) {
        Core.setSending(false);
        return;
      }
      if (!res || res.success === false) {
        Core.setSending(false);
        var code = res && res.code ? String(res.code) : '';
        Core.showError(Core.errorText(res, '发送消息失败'));
        if (code === 'nonce_conflict') {
          state.inputNonceKey = '';
          state.inputNonce = '';
        }
        if (code === 'channel_archived') {
          Core.loadChannels({ reloadMessages: true });
        }
        return;
      }
      Core.showError('');
      Core.setSending(false);
      var failedPeers = Array.isArray(res.failed_peers) ? res.failed_peers : [];
      var delivered = Array.isArray(res.delivered_peers) ? res.delivered_peers : [];
      Core.commitSentDraft(sentDraft);
      if (res.message && res.message.msg_id) {
        var exists = state.messages.some(function (msg) { return msg.msg_id === res.message.msg_id; });
        if (!exists) {
          state.messages.push(res.message);
          state.loadedKey = state.spaceId + ':' + state.activeChannelId;
          Core.renderMessages();
          Core.scrollToBottom();
        }
      }
      if (failedPeers.length) {
        state.noticeItems = [{
          level: 'warn',
          text: '消息已保存到本机，但以下设备尚未确认收到：' + failedPeers.map(String).join('、') +
            (delivered.length ? ('（已确认 ' + delivered.length + ' 台）') : '')
        }];
        Core.renderNotices();
      }
      Core.toast('消息已发送');
      Core.loadMessages({ reset: true });
    }).catch(function (err) {
      Core.setSending(false);
      Core.showError('发送消息失败：' + String(err && err.message ? err.message : err));
    });
  };

  Core.jumpToMessage = function jumpToMessage(msgId) {
    var box = Core.el('chat-messages');
    if (!box || !msgId) { return; }
    var target = box.querySelector('[data-msg-id="' + msgId.replace(/"/g, '\\"') + '"]');
    if (!target) {
      Core.toast('原消息不在当前窗口，可点顶部「加载更早消息」查看');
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
  };

  Core.applyOptimisticReaction = function applyOptimisticReaction(msg, emoji, me) {
    var list = Core.normalizeReactions(msg.reactions || (msg.local && msg.local.reactions), me);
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
  };

  Core.toggleReaction = function toggleReaction(msgId, emoji) {
    if (!state.spaceId || !state.activeChannelId || !msgId || !emoji || !R.deps) { return; }
    Core.recordRecentEmoji(emoji);
    Core.hideEmojiPopover();
    var msg = Core.findMessageById(msgId);
    if (!msg) { return; }
    var me = Core.myAccountPub();
    var prevReactions = msg.reactions;
    var prevLocalReactions = msg.local && msg.local.reactions;
    var opt = Core.applyOptimisticReaction(msg, emoji, me);
    msg.reactions = opt.next;
    if (!Core.patchMessageReactionsInDom(msgId)) { Core.renderMessages(); }
    Core.call('toggle_reaction', {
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
        if (!Core.patchMessageReactionsInDom(msgId)) { Core.renderMessages(); }
        var code = res && res.code ? String(res.code) : '';
        if (code === 'unsupported') {
          Core.toast('当前版本暂不支持表情回应');
        } else {
          Core.showError(Core.errorText(res, '切换表情回应失败'));
        }
        return;
      }
      if (Array.isArray(res.reactions) || (res.reactions && typeof res.reactions === 'object')) {
        msg.reactions = res.reactions;
        if (!Core.patchMessageReactionsInDom(msgId)) { Core.renderMessages(); }
      }
    }).catch(function () {
      msg.reactions = prevReactions;
      if (msg.local && prevLocalReactions !== undefined) {
        msg.local.reactions = prevLocalReactions;
      }
      if (!Core.patchMessageReactionsInDom(msgId)) { Core.renderMessages(); }
      Core.toast('当前版本暂不支持表情回应');
    });
  };

  Core.copyMessageText = function copyMessageText(msgId) {
    var msg = Core.findMessageById(msgId);
    if (!msg || !msg.body) { return; }
    if (R.deps && typeof R.deps.copyText === 'function') {
      R.deps.copyText(String(msg.body), '已复制消息内容');
      return;
    }
    if (navigator.clipboard && typeof navigator.clipboard.writeText === 'function') {
      navigator.clipboard.writeText(String(msg.body)).then(function () {
        Core.toast('已复制消息内容');
      }).catch(function () {});
    }
  };

  Core.setReplyTo = function setReplyTo(msgId) {
    state.replyTo = String(msgId || '');
    Core.renderReplyBar();
    var input = Core.el('chat-input');
    if (input) { input.focus(); }
  };
})();
