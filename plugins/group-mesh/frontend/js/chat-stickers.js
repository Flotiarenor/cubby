/**
 * 表情与表情包模块：Emoji 分类、最近使用、表情包导入/发送与选择器。
 *
 * 依赖 chat-core.js 提供的 window.GroupMeshChatInternal；跨模块调用统一经 Core，
 * 不再持有第二份状态或重复实现工具函数。
 */
(function () {
  'use strict';

  var Core = window.GroupMeshChatInternal;
  var R = Core.runtime;
  var state = Core.state;

  Core.readRecentEmojis = function readRecentEmojis() {
    try {
      if (typeof window === 'undefined' || !window.localStorage) { return []; }
      var raw = window.localStorage.getItem(Core.RECENT_EMOJIS_KEY);
      if (!raw) { return []; }
      var parsed = JSON.parse(raw);
      if (!Array.isArray(parsed)) { return []; }
      return parsed.filter(function (item) {
        return typeof item === 'string' && item.length > 0;
      }).slice(0, Core.MAX_RECENT_EMOJIS);
    } catch (_e) {
      return [];
    }
  };

  Core.recordRecentEmoji = function recordRecentEmoji(emoji) {
    if (!emoji) { return; }
    try {
      if (typeof window === 'undefined' || !window.localStorage) { return; }
      var list = Core.readRecentEmojis().filter(function (item) { return item !== emoji; });
      list.unshift(emoji);
      window.localStorage.setItem(Core.RECENT_EMOJIS_KEY, JSON.stringify(list.slice(0, Core.MAX_RECENT_EMOJIS)));
    } catch (_e) {
      /* 忽略 localStorage 不可用或配额限制 */
    }
  };

  Core.hideEmojiPopover = function hideEmojiPopover() {
    R.emojiPopoverMsgId = '';
    R.emojiPopoverMode = 'react';
    var pop = Core.el('chat-emoji-popover');
    if (pop) { pop.hidden = true; }
    var btn = Core.el('btn-chat-emoji');
    if (btn) { btn.setAttribute('aria-expanded', 'false'); }
  };

  Core.positionPopoverNear = function positionPopoverNear(pop, anchorEl, estWidth, estHeight) {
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
  };

  Core.renderEmojiTabContent = function renderEmojiTabContent(pop) {
    var recent = Core.readRecentEmojis();
    var isInsert = R.emojiPopoverMode === 'insert';
    var sectionsHtml = Core.EMOJI_CATEGORIES.map(function (cat) {
      var list = cat.id === 'recent' ? recent : cat.emojis;
      if (cat.id === 'recent' && !list.length) {
        return (
          '<section class="gm-ep-section" data-ep-section="recent">' +
            '<div class="gm-ep-section-title">' + Core.escapeHtml(cat.label) + '</div>' +
            '<div class="gm-ep-empty-hint">点击常用表情后会自动记入这里</div>' +
          '</section>'
        );
      }
      var btns = list.map(function (emoji) {
        if (isInsert) {
          return '<button type="button" class="gm-emoji-pick-btn"' +
            ' data-chat-insert-emoji="' + Core.escapeHtml(emoji) + '"' +
            ' aria-label="插入 ' + Core.escapeHtml(emoji) + '">' +
            Core.escapeHtml(emoji) +
          '</button>';
        }
        return '<button type="button" class="gm-emoji-pick-btn"' +
          ' data-chat-react="' + Core.escapeHtml(emoji) + '"' +
          ' data-chat-react-msg="' + Core.escapeHtml(R.emojiPopoverMsgId) + '"' +
          ' aria-label="回应 ' + Core.escapeHtml(emoji) + '">' +
          Core.escapeHtml(emoji) +
        '</button>';
      }).join('');
      return (
        '<section class="gm-ep-section" data-ep-section="' + Core.escapeHtml(cat.id) + '">' +
          '<div class="gm-ep-section-title">' + Core.escapeHtml(cat.label) + '</div>' +
          '<div class="gm-ep-grid">' + btns + '</div>' +
        '</section>'
      );
    }).join('');
    var defaultCat = recent.length ? 'recent' : 'smileys';
    R.emojiActiveCat = defaultCat;
    var catBtns = Core.EMOJI_CATEGORIES.map(function (cat) {
      var cls = 'gm-ep-cat-btn' + (cat.id === defaultCat ? ' is-active' : '');
      return '<button type="button" class="' + cls + '" data-ep-cat="' + Core.escapeHtml(cat.id) + '"' +
        ' title="' + Core.escapeHtml(cat.label) + '" aria-label="' + Core.escapeHtml(cat.label) + '">' +
        Core.iconSvg(cat.icon) +
      '</button>';
    }).join('');
    return (
      '<div class="gm-ep-body gm-ep-body--emoji">' +
        '<div class="gm-ep-scroll obx-scroll">' + sectionsHtml + '</div>' +
        '<div class="gm-ep-cats" role="tablist" aria-label="表情分类">' + catBtns + '</div>' +
      '</div>'
    );
  };

  Core.normalizeStickerPack = function normalizeStickerPack(raw) {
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
    }).filter(function (item) { return Boolean(item.sha256 && Core.sanitizePreviewUrl(item.url)); });
    return {
      pack_id: packId,
      name: String(p.name || (p.is_default ? '收藏' : '表情包')),
      is_default: Boolean(p.is_default),
      cover_sha256: String(p.cover_sha256 || ''),
      cover_url: String(p.cover_url || ''),
      count: typeof p.count === 'number' ? p.count : items.length,
      items: items
    };
  };

  Core.ensureSelectedStickerPack = function ensureSelectedStickerPack() {
    if (!R.stickerPacks.length) {
      R.stickerSelectedPackId = '';
      return null;
    }
    for (var i = 0; i < R.stickerPacks.length; i += 1) {
      if (R.stickerPacks[i].pack_id === R.stickerSelectedPackId) {
        return R.stickerPacks[i];
      }
    }
    R.stickerSelectedPackId = R.stickerPacks[0].pack_id;
    return R.stickerPacks[0];
  };

  Core.rerenderStickerPopoverIfOpen = function rerenderStickerPopoverIfOpen() {
    var pop = Core.el('chat-emoji-popover');
    if (pop && !pop.hidden && R.emojiPopoverTab === 'stickers') {
      Core.renderEmojiPopoverContent();
    }
  };

  Core.loadStickerPacks = function loadStickerPacks(options) {
    var opts = options || {};
    if (!R.deps) { return Promise.resolve(); }
    if (R.stickerPacksLoading && !opts.force) { return Promise.resolve(); }
    var seq = R.stickerFetchSeq + 1;
    R.stickerFetchSeq = seq;
    R.stickerPacksLoading = true;
    R.stickerPacksError = '';
    Core.rerenderStickerPopoverIfOpen();
    return Core.call('list_sticker_packs', {}).then(function (res) {
      if (R.stickerFetchSeq !== seq) { return; }
      R.stickerPacksLoading = false;
      R.stickerPacksLoaded = true;
      if (!res || res.success === false) {
        var code = res && res.code ? String(res.code) : '';
        R.stickerPacksUnsupported = code === 'unsupported';
        R.stickerPacksError = R.stickerPacksUnsupported
          ? '当前版本尚未接入表情包接口'
          : Core.errorText(res, '加载表情包失败');
        Core.rerenderStickerPopoverIfOpen();
        return;
      }
      R.stickerPacksUnsupported = false;
      var rawPacks = Array.isArray(res.packs) ? res.packs : [];
      R.stickerPacks = rawPacks.map(Core.normalizeStickerPack).filter(function (p) { return Boolean(p.pack_id); });
      if (opts.selectPackId) {
        R.stickerSelectedPackId = String(opts.selectPackId);
      }
      Core.ensureSelectedStickerPack();
      Core.rerenderStickerPopoverIfOpen();
    }).catch(function () {
      if (R.stickerFetchSeq !== seq) { return; }
      R.stickerPacksLoading = false;
      R.stickerPacksLoaded = true;
      R.stickerPacksUnsupported = true;
      R.stickerPacksError = '当前版本尚未接入表情包接口';
      Core.rerenderStickerPopoverIfOpen();
    });
  };

  Core.pickStickerFolder = function pickStickerFolder() {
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
  };

  Core.importStickerFolderInteractive = function importStickerFolderInteractive() {
    if (!R.deps) { return; }
    Core.pickStickerFolder().then(function (folderPath) {
      var clean = String(folderPath || '').trim();
      if (!clean) { return; }
      var parts = clean.replace(/[\\/]+$/, '').split(/[\\/]/);
      var folderName = (parts[parts.length - 1] || '新表情包').slice(0, 40);
      Core.call('import_sticker_folder', { folder_path: clean, name: folderName }).then(function (res) {
        if (!res || res.success === false) {
          Core.showError(Core.errorText(res, '导入表情包文件夹失败'));
          return;
        }
        var imported = res.pack || {};
        var newPackId = String(imported.pack_id || imported.id || res.pack_id || '');
        var addedCount = typeof res.added === 'number'
          ? res.added
          : (typeof imported.count === 'number' ? imported.count : 0);
        Core.toast(addedCount > 0 ? ('已导入表情包（' + addedCount + ' 张）') : '已导入表情包文件夹');
        Core.loadStickerPacks({ force: true, selectPackId: newPackId });
      }).catch(function (err) {
        Core.showError('导入表情包文件夹失败：' + String(err && err.message ? err.message : err));
      });
    });
  };

  Core.sendSticker = function sendSticker(sha) {
    var targetSha = String(sha || '');
    if (!targetSha || !state.spaceId || !state.activeChannelId || !R.deps) { return; }
    var channel = Core.findChannel(state.activeChannelId);
    if (channel && channel.archived) {
      Core.showError('该频道已归档，不能发送表情包。');
      return;
    }
    var args = {
      space_id: state.spaceId,
      channel_id: state.activeChannelId,
      sha256: targetSha,
      client_nonce: Core.randomHex32(),
      pack_id: String(R.stickerSelectedPackId || '')
    };
    if (state.replyTo) { args.reply_to = state.replyTo; }
    Core.hideEmojiPopover();
    Core.call('send_sticker', args).then(function (res) {
      if (state.spaceId !== args.space_id || state.activeChannelId !== args.channel_id) { return; }
      if (!res || res.success === false) {
        Core.showError(Core.errorText(res, '发送表情包失败'));
        return;
      }
      if (args.reply_to && state.replyTo === args.reply_to) {
        state.replyTo = '';
        Core.renderReplyBar();
      }
      if (res.message && res.message.msg_id) {
        var exists = state.messages.some(function (msg) { return msg.msg_id === res.message.msg_id; });
        if (!exists) {
          state.messages.push(res.message);
          state.loadedKey = state.spaceId + ':' + state.activeChannelId;
          Core.renderMessages();
          Core.scrollToBottom();
        }
      }
      Core.loadMessages({ reset: true });
    }).catch(function (err) {
      Core.showError('发送表情包失败：' + String(err && err.message ? err.message : err));
    });
  };

  Core.collectStickerFromChat = function collectStickerFromChat(sha) {
    var targetSha = String(sha || '');
    if (!targetSha || !state.spaceId || !R.deps) { return; }
    Core.call('add_sticker_from_chat', {
      space_id: state.spaceId,
      sha256: targetSha
    }).then(function (res) {
      if (!res || res.success === false) {
        Core.showError(Core.errorText(res, '收藏表情包失败'));
        return;
      }
      R.stickerPacksLoaded = false;
      Core.toast(res.already_exists ? '该表情已在收藏中' : '已收藏到表情包');
      var pop = Core.el('chat-emoji-popover');
      if (pop && !pop.hidden && R.emojiPopoverTab === 'stickers') {
        Core.loadStickerPacks({ force: true });
      }
    }).catch(function (err) {
      Core.showError('收藏表情包失败：' + String(err && err.message ? err.message : err));
    });
  };

  Core.removeStickerFromPack = function removeStickerFromPack(packId, sha) {
    var pid = String(packId || '');
    var targetSha = String(sha || '');
    if (!pid || !targetSha || !R.deps) { return; }
    Core.call('remove_sticker', { pack_id: pid, sha256: targetSha }).then(function (res) {
      if (!res || res.success === false) {
        Core.showError(Core.errorText(res, '移除表情失败'));
        return;
      }
      Core.toast('已从表情包移除');
      Core.loadStickerPacks({ force: true, selectPackId: pid });
    }).catch(function (err) {
      Core.showError('移除表情失败：' + String(err && err.message ? err.message : err));
    });
  };

  Core.deleteStickerPack = function deleteStickerPack(packId) {
    var pid = String(packId || '');
    if (!pid || !R.deps) { return; }
    var pack = null;
    for (var i = 0; i < R.stickerPacks.length; i += 1) {
      if (R.stickerPacks[i].pack_id === pid) { pack = R.stickerPacks[i]; break; }
    }
    if (!pack || pack.is_default) { return; }
    var message = '删除表情包组「' + pack.name + '」？不会删除已发送的聊天消息。';
    var confirmPromise = typeof R.deps.confirmAction === 'function'
      ? R.deps.confirmAction(message, true)
      : Promise.resolve(true);
    confirmPromise.then(function (ok) {
      if (!ok) { return; }
      Core.call('delete_sticker_pack', { pack_id: pid }).then(function (res) {
        if (!res || res.success === false) {
          Core.showError(Core.errorText(res, '删除表情包组失败'));
          return;
        }
        Core.toast('已删除表情包组');
        R.stickerSelectedPackId = '';
        Core.loadStickerPacks({ force: true });
      }).catch(function (err) {
        Core.showError('删除表情包组失败：' + String(err && err.message ? err.message : err));
      });
    });
  };

  var stickerPreviewState = {
    selected: null,
    busy: false,
    seq: 0
  };
  Core._stickerPreviewState = stickerPreviewState;

  function openStickerPreviewModal() {
    var modal = Core.el('sticker-peer-modal');
    if (!modal) { return; }
    if (window.GroupMeshApp && typeof window.GroupMeshApp.openModal === 'function') {
      window.GroupMeshApp.openModal('sticker-peer-modal');
    } else {
      modal.classList.add('active');
    }
    var box = modal.querySelector('.gm-sticker-peer-modal-box');
    if (box) {
      if (!box.hasAttribute('tabindex')) { box.setAttribute('tabindex', '-1'); }
      setTimeout(function () {
        if (!box.isConnected) { return; }
        try { box.focus({ preventScroll: true }); } catch (_e) {
          try { box.focus(); } catch (_e2) { /* 忽略不支持 focus 的环境 */ }
        }
      }, 0);
    }
  }

  function peerStickerSafeMime(mime) {
    return /^image\/(png|jpeg|webp|gif)$/i.test(String(mime || '').trim());
  }

  Core.openStickerPackPreviewFromChat = function openStickerPackPreviewFromChat(img) {
    if (!state.spaceId || !R.deps) {
      Core.showError('请先进入空间并打开一个文字频道');
      return;
    }
    if (!img || typeof img.getAttribute !== 'function') { return; }
    var author = String(img.getAttribute('data-sticker-author') || '');
    var packId = String(img.getAttribute('data-sticker-pack') || '');
    var sha = String(img.getAttribute('data-sticker-sha') || '');
    if (!author) {
      Core.showError('无法识别该表情的发送设备');
      return;
    }
    stickerPreviewState.seq += 1;
    var seq = stickerPreviewState.seq;
    stickerPreviewState.selected = null;
    stickerPreviewState.busy = false;
    var title = Core.el('sticker-peer-title');
    var sub = Core.el('sticker-peer-sub');
    var body = Core.el('sticker-peer-body');
    if (title) { title.textContent = '表情包'; }
    if (sub) { sub.textContent = '正在读取整套表情…'; }
    if (body) {
      body.innerHTML = '<div class="gm-sticker-peer-state">' +
        Core.iconSvg('loader', 'gm-spin') + '<span>正在读取整套表情…</span></div>';
    }
    openStickerPreviewModal();
    Core.call('get_peer_sticker_pack', {
      space_id: state.spaceId,
      peer_device_key: author,
      pack_id: packId,
      sha256: sha
    }).then(function (res) {
      if (seq !== stickerPreviewState.seq) { return; }
      if (!res || res.success === false || !res.pack) {
        if (body) {
          body.innerHTML = '<div class="gm-sticker-peer-state">' +
            '<div class="gm-sticker-peer-state-icon">' + Core.iconSvg('images') + '</div>' +
            '<div>' + Core.escapeHtml(Core.errorText(res, '这张表情没有可复制的整套表情包')) + '</div>' +
            '<div class="gm-sticker-peer-state-hint">单张收藏表情或旧消息里的表情可能不在可分享的表情包中</div>' +
          '</div>';
        }
        return;
      }
      var pack = res.pack;
      stickerPreviewState.selected = {
        deviceKey: author,
        pack: pack,
        packId: String(pack.pack_id || ''),
        alreadyExists: Boolean(res.already_exists)
      };
      stickerPreviewState.busy = false;
      Core.renderPeerStickerDetail();
    }).catch(function (err) {
      if (seq !== stickerPreviewState.seq) { return; }
      if (body) {
        body.innerHTML = '<div class="gm-sticker-peer-state is-error">' +
          Core.escapeHtml(String(err && err.message ? err.message : err)) + '</div>';
      }
    });
  };

  function queuePeerStickerImage(img, deviceKey, sha, seq, done) {
    Core.call('get_peer_sticker_blob', {
      space_id: state.spaceId,
      peer_device_key: deviceKey,
      sha256: sha
    }).then(function (res) {
      if (done) { done(); }
      if (seq !== stickerPreviewState.seq || !img.isConnected) { return; }
      if (!res || res.success === false || !peerStickerSafeMime(res.mime)) {
        img.classList.add('is-failed');
        return;
      }
      var b64 = String(res.data_b64 || '');
      if (!/^[A-Za-z0-9+/=]+$/.test(b64)) {
        img.classList.add('is-failed');
        return;
      }
      img.src = 'data:' + String(res.mime).toLowerCase() + ';base64,' + b64;
      img.classList.add('is-loaded');
    }).catch(function () {
      if (done) { done(); }
      img.classList.add('is-failed');
    });
  }

  Core.renderPeerStickerDetail = function renderPeerStickerDetail() {
    var selected = stickerPreviewState.selected;
    var body = Core.el('sticker-peer-body');
    var title = Core.el('sticker-peer-title');
    var sub = Core.el('sticker-peer-sub');
    if (!selected || !body) { return; }
    var pack = selected.pack || {};
    var items = Array.isArray(pack.items) ? pack.items : [];
    var count = Number(pack.count || items.length || 0);
    if (title) { title.textContent = String(pack.name || '表情包'); }
    if (sub) {
      sub.textContent = '整套表情 · ' + String(count) + ' 张' +
        (selected.alreadyExists ? ' · 已在本地表情库' : '');
    }
    var cells = items.map(function (item, idx) {
      var sha = String(item.sha256 || '');
      var name = String(item.name || '表情');
      return '<div class="gm-sticker-peer-cell">' +
        '<img data-peer-sticker-img="1" data-peer-sha="' + Core.escapeHtml(sha) + '"' +
          ' alt="' + Core.escapeHtml(name) + '" loading="lazy">' +
      '</div>';
    }).join('');
    body.innerHTML =
      '<div class="gm-sticker-peer-detail">' +
        '<div class="gm-sticker-peer-grid obx-scroll">' + cells + '</div>' +
        '<button type="button" class="btn btn-primary gm-sticker-peer-add' +
          (selected.alreadyExists ? ' is-added' : '') + '"' +
          ' data-ep-pack-add="1"' +
          ' data-peer-device="' + Core.escapeHtml(selected.deviceKey) + '"' +
          ' data-peer-pack-id="' + Core.escapeHtml(selected.packId) + '"' +
          (stickerPreviewState.busy || selected.alreadyExists ? ' disabled' : '') + '>' +
          Core.escapeHtml(
            stickerPreviewState.busy
              ? '正在添加…'
              : (selected.alreadyExists ? '已添加 · 在本地表情库中' : ('添加表情包 ' + String(count)))
          ) +
        '</button>' +
      '</div>';
    var imgs = body.querySelectorAll('img[data-peer-sticker-img="1"]');
    var seq = stickerPreviewState.seq;
    var index = 0;
    var active = 0;
    var next = function () {
      while (active < 6 && index < imgs.length) {
        (function (img) {
          active += 1;
          queuePeerStickerImage(
            img,
            selected.deviceKey,
            img.getAttribute('data-peer-sha') || '',
            seq,
            function () {
            active -= 1;
            if (seq === stickerPreviewState.seq) { next(); }
            }
          );
        })(imgs[index]);
        index += 1;
      }
    };
    next();
  };

  Core.addPeerStickerPack = function addPeerStickerPack(deviceKey, packId) {
    var selected = stickerPreviewState.selected;
    if (!selected || stickerPreviewState.busy || !state.spaceId) { return; }
    stickerPreviewState.busy = true;
    Core.renderPeerStickerDetail();
    Core.call('add_peer_sticker_pack', {
      space_id: state.spaceId,
      peer_device_key: String(deviceKey || selected.deviceKey || ''),
      pack_id: String(packId || selected.packId || '')
    }).then(function (res) {
      stickerPreviewState.busy = false;
      if (!res || res.success === false) {
        Core.showError(Core.errorText(res, '添加成员表情包失败'));
        Core.renderPeerStickerDetail();
        return;
      }
      var pack = res.pack || {};
      var count = Number(pack.count || 0);
      if (res.already_exists) {
        if (stickerPreviewState.selected) {
          stickerPreviewState.selected.alreadyExists = true;
        }
        Core.renderPeerStickerDetail();
        return;
      }
      Core.toast('已添加表情包（' + count + ' 张）');
      var modal = Core.el('sticker-peer-modal');
      if (modal) {
        if (window.GroupMeshApp && typeof window.GroupMeshApp.closeModal === 'function') {
          window.GroupMeshApp.closeModal('sticker-peer-modal');
        } else {
          modal.classList.remove('active');
        }
      }
      Core.loadStickerPacks({ force: true, selectPackId: String(pack.pack_id || '') });
    }).catch(function (err) {
      stickerPreviewState.busy = false;
      Core.showError('添加成员表情包失败：' + String(err && err.message ? err.message : err));
      Core.renderPeerStickerDetail();
    });
  };

  Core.renderStickerTabContent = function renderStickerTabContent() {
    var selected = Core.ensureSelectedStickerPack();
    var bodyHtml = '';
    if (R.stickerPacksLoading && !R.stickerPacks.length) {
      bodyHtml =
        '<div class="gm-ep-sticker-state">' +
          Core.iconSvg('loader', 'gm-spin') +
          '<span>正在加载表情包…</span>' +
        '</div>';
    } else if (R.stickerPacksError && !R.stickerPacks.length) {
      bodyHtml =
        '<div class="gm-ep-sticker-state">' +
          '<div class="gm-ep-sticker-notice-icon">' + Core.iconSvg('images') + '</div>' +
          '<div class="gm-ep-sticker-notice-text">' + Core.escapeHtml(R.stickerPacksError) + '</div>' +
          (!R.stickerPacksUnsupported
            ? '<button type="button" class="btn btn-sm" data-ep-pack-retry="1">重试</button>'
            : '') +
        '</div>';
    } else if (!selected) {
      bodyHtml =
        '<div class="gm-ep-sticker-state">' +
          '<div class="gm-ep-sticker-notice-icon">' + Core.iconSvg('images') + '</div>' +
          '<div class="gm-ep-sticker-notice-text">还没有表情包，点击右下角 + 导入本地图片/GIF 文件夹</div>' +
          '<button type="button" class="btn btn-sm btn-primary" data-ep-pack-import="1">' +
            Core.iconSvg('plus') + '<span>导入文件夹</span>' +
          '</button>' +
        '</div>';
    } else {
      var items = Array.isArray(selected.items) ? selected.items : [];
      var headerHtml =
        '<div class="gm-ep-pack-head">' +
          '<div class="gm-ep-pack-title-wrap">' +
            '<span class="gm-ep-pack-title">' + Core.escapeHtml(selected.name) + '</span>' +
            '<span class="gm-ep-pack-count">' + Core.escapeHtml(String(selected.count || items.length)) + '</span>' +
          '</div>' +
          (!selected.is_default
            ? '<button type="button" class="gm-ep-pack-del-btn" data-ep-pack-delete="' + Core.escapeHtml(selected.pack_id) + '"' +
                ' title="删除表情包组" aria-label="删除表情包组">' +
                Core.iconSvg('trash-2') +
              '</button>'
            : '') +
        '</div>';
      if (!items.length) {
        bodyHtml = headerHtml +
          '<div class="gm-ep-sticker-state gm-ep-sticker-state--compact">' +
            '<div class="gm-ep-sticker-notice-icon">' + Core.iconSvg(selected.is_default ? 'star' : 'images') + '</div>' +
            '<div class="gm-ep-sticker-notice-text">' +
              (selected.is_default
                ? '悬停聊天里的表情贴纸或小图，点星标即可收藏到这里'
                : '这个表情包组暂时是空的') +
            '</div>' +
          '</div>';
      } else {
        var gridHtml = items.map(function (st) {
          var safe = Core.sanitizePreviewUrl(st.url);
          if (!safe) { return ''; }
          return (
            '<div class="gm-ep-sticker-cell">' +
              '<button type="button" class="gm-ep-sticker-item"' +
                ' data-chat-sticker="' + Core.escapeHtml(st.sha256) + '"' +
                ' title="' + Core.escapeHtml(st.name) + '" aria-label="发送表情 ' + Core.escapeHtml(st.name) + '">' +
                '<img src="' + Core.escapeHtml(safe) + '" alt="' + Core.escapeHtml(st.name) + '" loading="lazy">' +
              '</button>' +
              '<button type="button" class="gm-ep-sticker-remove"' +
                ' data-sticker-remove-pack="' + Core.escapeHtml(selected.pack_id) + '"' +
                ' data-sticker-remove-sha="' + Core.escapeHtml(st.sha256) + '"' +
                ' title="从包内移除" aria-label="从包内移除">' +
                Core.iconSvg('x') +
              '</button>' +
            '</div>'
          );
        }).join('');
        bodyHtml = headerHtml + '<div class="gm-ep-sticker-grid">' + gridHtml + '</div>';
      }
    }

    var railItems = R.stickerPacks.map(function (pack) {
      var active = selected && pack.pack_id === selected.pack_id;
      var coverUrl = Core.sanitizePreviewUrl(pack.cover_url);
      if (!coverUrl && pack.items && pack.items.length) {
        coverUrl = Core.sanitizePreviewUrl(pack.items[0].url);
      }
      var thumbInner = coverUrl
        ? ('<img src="' + Core.escapeHtml(coverUrl) + '" alt="">')
        : Core.iconSvg(pack.is_default ? 'star' : 'images');
      return '<button type="button" class="gm-ep-pack-btn' + (active ? ' is-active' : '') + '"' +
        ' data-ep-pack-select="' + Core.escapeHtml(pack.pack_id) + '"' +
        ' title="' + Core.escapeHtml(pack.name) + '" aria-label="' + Core.escapeHtml(pack.name) + '">' +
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
            Core.iconSvg('plus') +
          '</button>' +
        '</div>' +
      '</div>'
    );
  };

  Core.renderEmojiPopoverContent = function renderEmojiPopoverContent() {
    var pop = Core.el('chat-emoji-popover');
    if (!pop) { return; }
    var isInsert = R.emojiPopoverMode === 'insert';
    if (!isInsert) { R.emojiPopoverTab = 'emoji'; }
    var tabsHtml = (
      '<div class="gm-ep-tabs" role="tablist" aria-label="面板切换">' +
        '<button type="button" class="gm-ep-tab' + (R.emojiPopoverTab === 'emoji' ? ' is-active' : '') + '"' +
          ' role="tab" data-ep-tab="emoji" aria-selected="' + (R.emojiPopoverTab === 'emoji' ? 'true' : 'false') + '">Emoji</button>' +
        (isInsert
          ? '<button type="button" class="gm-ep-tab' + (R.emojiPopoverTab === 'stickers' ? ' is-active' : '') + '"' +
              ' role="tab" data-ep-tab="stickers" aria-selected="' + (R.emojiPopoverTab === 'stickers' ? 'true' : 'false') + '">表情包</button>'
          : '') +
      '</div>'
    );
    var bodyHtml = R.emojiPopoverTab === 'stickers'
      ? Core.renderStickerTabContent(pop)
      : Core.renderEmojiTabContent(pop);
    pop.classList.toggle('is-react-mode', !isInsert);
    pop.innerHTML = tabsHtml + bodyHtml;
    var scrollEl = pop.querySelector('.gm-ep-scroll');
    if (scrollEl && R.emojiPopoverTab === 'emoji') {
      scrollEl.addEventListener('scroll', function () {
        if (Date.now() < R.emojiScrollLockUntil) { return; }
        var sections = scrollEl.querySelectorAll('[data-ep-section]');
        var top = scrollEl.scrollTop + 28;
        var atBottom = scrollEl.scrollHeight > 0 &&
          (scrollEl.scrollTop + scrollEl.clientHeight >= scrollEl.scrollHeight - 4);
        var current = R.emojiActiveCat;
        if (atBottom && sections.length) {
          current = sections[sections.length - 1].getAttribute('data-ep-section') || current;
        } else {
          Array.prototype.forEach.call(sections, function (sec) {
            if (sec.offsetTop <= top) {
              current = sec.getAttribute('data-ep-section') || current;
            }
          });
        }
        if (current !== R.emojiActiveCat) {
          R.emojiActiveCat = current;
          Array.prototype.forEach.call(pop.querySelectorAll('[data-ep-cat]'), function (btn) {
            btn.classList.toggle('is-active', btn.getAttribute('data-ep-cat') === current);
          });
        }
      });
    }
  };

  Core.openEmojiPopover = function openEmojiPopover(msgId, anchorEl) {
    Core.closeAttachMenu();
    var pop = Core.el('chat-emoji-popover');
    if (!pop) { return; }
    if (!pop.hidden && R.emojiPopoverMode === 'react' && R.emojiPopoverMsgId === msgId) {
      Core.hideEmojiPopover();
      return;
    }
    R.emojiPopoverMode = 'react';
    R.emojiPopoverTab = 'emoji';
    R.emojiPopoverMsgId = msgId;
    pop.setAttribute('aria-label', '选择表情回应');
    Core.renderEmojiPopoverContent();
    pop.hidden = false;
    Core.positionPopoverNear(pop, anchorEl, 348, 360);
  };

  Core.openComposerEmojiPopover = function openComposerEmojiPopover(anchorEl) {
    Core.closeAttachMenu();
    var pop = Core.el('chat-emoji-popover');
    if (!pop) { return; }
    if (!pop.hidden && R.emojiPopoverMode === 'insert') {
      Core.hideEmojiPopover();
      return;
    }
    R.emojiPopoverMode = 'insert';
    R.emojiPopoverTab = 'emoji';
    R.emojiPopoverMsgId = '';
    pop.setAttribute('aria-label', '插入表情或表情包');
    Core.renderEmojiPopoverContent();
    pop.hidden = false;
    var btn = Core.el('btn-chat-emoji');
    if (btn) { btn.setAttribute('aria-expanded', 'true'); }
    Core.positionPopoverNear(pop, anchorEl, 348, 372);
  };

  Core.setStickerPacks = function setStickerPacks(packs) {
    R.stickerPacks = Array.isArray(packs) ? packs.map(Core.normalizeStickerPack) : [];
    R.stickerPacksLoaded = true;
    R.stickerPacksError = '';
    Core.ensureSelectedStickerPack();
    Core.rerenderStickerPopoverIfOpen();
  };

  Core.insertEmojiAtCursor = function insertEmojiAtCursor(emoji) {
    var input = Core.el('chat-input');
    if (!input || input.disabled || !emoji) { return; }
    Core.recordRecentEmoji(emoji);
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
    Core.syncSendButtonState();
    Core.hideEmojiPopover();
  };

  Core.closeAttachMenu = function closeAttachMenu() {
    var menu = Core.el('chat-attach-menu');
    if (menu) { menu.hidden = true; }
    var btn = Core.el('btn-chat-attach');
    if (btn) { btn.setAttribute('aria-expanded', 'false'); }
  };

  Core.toggleAttachMenu = function toggleAttachMenu(anchorEl) {
    Core.hideEmojiPopover();
    var menu = Core.el('chat-attach-menu');
    if (!menu) { return; }
    var willOpen = menu.hidden;
    if (!willOpen) {
      Core.closeAttachMenu();
      return;
    }
    menu.hidden = false;
    var btn = Core.el('btn-chat-attach');
    if (btn) { btn.setAttribute('aria-expanded', 'true'); }
    Core.positionPopoverNear(menu, anchorEl, 180, 96);
  };
})();
