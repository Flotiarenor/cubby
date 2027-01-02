/**
 * 聊天事件模块：频道管理弹窗、输入/拖放/表情/播放器事件绑定与弹窗动作。
 *
 * 依赖 chat-core.js 提供的 window.GroupMeshChatInternal；跨模块调用统一经 Core，
 * 不再持有第二份状态或重复实现工具函数。
 */
(function () {
  'use strict';

  var Core = window.GroupMeshChatInternal;
  var R = Core.runtime;
  var state = Core.state;

  Core.renderArchivedList = function renderArchivedList() {
    var box = Core.el('channel-archived-list');
    if (!box) { return; }
    var archived = state.channels.filter(function (ch) { return ch.archived; });
    if (!archived.length) {
      box.innerHTML = '<div class="gm-hint-inline">暂无已归档频道。</div>';
      return;
    }
    box.innerHTML = archived.map(function (ch) {
      return '<div class="gm-row-item">' +
        '<span>' + Core.escapeHtml(ch.name || ch.channel_id) +
          ' <span class="gm-hint-inline gm-mono">' + Core.escapeHtml(ch.channel_id) + '</span></span>' +
        '<button type="button" class="btn btn-sm" data-channel-unarchive="' + Core.escapeHtml(ch.channel_id) + '">取消归档</button>' +
      '</div>';
    }).join('');
  };

  Core.openChannelModal = function openChannelModal(mode, channelId) {
    state.channelModalMode = mode === 'manage' ? 'manage' : 'create';
    state.channelModalChannelId = mode === 'manage'
      ? String(channelId || state.activeChannelId || '')
      : '';
    var titleEl = Core.el('channel-modal-title');
    var createSection = Core.el('channel-create-section');
    var manageSection = Core.el('channel-manage-section');
    var archivedSection = Core.el('channel-archived-section');
    if (titleEl) {
      titleEl.textContent = state.channelModalMode === 'create' ? '新建文字频道' : '频道管理';
    }
    if (createSection) { createSection.hidden = state.channelModalMode !== 'create'; }
    if (manageSection) { manageSection.hidden = state.channelModalMode !== 'manage'; }
    if (archivedSection) { archivedSection.hidden = state.channelModalMode !== 'manage'; }
    if (Core.el('btn-channel-create')) { Core.el('btn-channel-create').hidden = state.channelModalMode !== 'create'; }
    if (Core.el('btn-channel-save')) { Core.el('btn-channel-save').hidden = state.channelModalMode !== 'manage'; }
    if (state.channelModalMode === 'create') {
      if (Core.el('channel-create-name')) { Core.el('channel-create-name').value = ''; }
      if (Core.el('channel-create-topic')) { Core.el('channel-create-topic').value = ''; }
    } else {
      var ch = Core.findChannel(state.channelModalChannelId);
      if (Core.el('channel-edit-name')) { Core.el('channel-edit-name').value = ch ? (ch.name || '') : ''; }
      if (Core.el('channel-edit-topic')) { Core.el('channel-edit-topic').value = ch ? (ch.topic || '') : ''; }
      if (Core.el('channel-edit-id')) { Core.el('channel-edit-id').textContent = state.channelModalChannelId; }
      var archiveBtn = Core.el('btn-channel-archive-toggle');
      if (archiveBtn) {
        var isGeneral = state.channelModalChannelId === 'general';
        archiveBtn.disabled = isGeneral;
        archiveBtn.textContent = ch && ch.archived ? '取消归档' : '归档频道';
        archiveBtn.title = isGeneral ? '综合频道不能归档' : '';
      }
      Core.renderArchivedList();
    }
    if (R.deps && typeof R.deps.openModal === 'function') { R.deps.openModal('channel-modal'); }
  };

  Core.closeChannelModal = function closeChannelModal() {
    if (R.deps && typeof R.deps.closeModal === 'function') { R.deps.closeModal('channel-modal'); }
  };

  Core.afterChannelMutation = function afterChannelMutation() {
    return Core.loadChannels({ reloadMessages: true });
  };

  Core.createChannelFromModal = function createChannelFromModal() {
    var name = (Core.el('channel-create-name') && Core.el('channel-create-name').value || '').trim();
    var topic = (Core.el('channel-create-topic') && Core.el('channel-create-topic').value || '').trim();
    if (!name || name.length > 60) {
      Core.showError('频道名称长度必须在 1..60 个字符之间。');
      return;
    }
    if (topic.length > 200) {
      Core.showError('频道主题最多 200 个字符。');
      return;
    }
    var args = { space_id: state.spaceId, name: name };
    if (topic) { args.topic = topic; }
    var head = Core.baseHeadId();
    if (head) { args.base_head_id = head; }
    Core.call('create_channel', args).then(function (res) {
      if (!res || res.success === false) {
        Core.showError(Core.errorText(res, '创建频道失败'));
        return;
      }
      Core.closeChannelModal();
      Core.toast('已创建频道：' + name);
      var createdId = res.channel && res.channel.channel_id ? res.channel.channel_id : '';
      Core.afterChannelMutation().then(function () {
        if (createdId && R.deps && typeof R.deps.onRequestView === 'function') {
          R.deps.onRequestView('chat:' + createdId);
        }
      });
    }).catch(function (err) {
      Core.showError('创建频道失败：' + String(err && err.message ? err.message : err));
    });
  };

  Core.updateChannelFromModal = function updateChannelFromModal(patch) {
    var cid = state.channelModalChannelId;
    if (!cid) { return; }
    var args = { space_id: state.spaceId, channel_id: cid };
    Object.keys(patch || {}).forEach(function (key) { args[key] = patch[key]; });
    var head = Core.baseHeadId();
    if (head) { args.base_head_id = head; }
    Core.call('update_channel', args).then(function (res) {
      if (!res || res.success === false) {
        Core.showError(Core.errorText(res, '更新频道失败'));
        return;
      }
      Core.closeChannelModal();
      Core.toast('已更新频道');
      Core.afterChannelMutation();
    }).catch(function (err) {
      Core.showError('更新频道失败：' + String(err && err.message ? err.message : err));
    });
  };

  Core.saveChannelFromModal = function saveChannelFromModal() {
    var name = (Core.el('channel-edit-name') && Core.el('channel-edit-name').value || '').trim();
    var topic = (Core.el('channel-edit-topic') && Core.el('channel-edit-topic').value || '').trim();
    if (!name || name.length > 60) {
      Core.showError('频道名称长度必须在 1..60 个字符之间。');
      return;
    }
    if (topic.length > 200) {
      Core.showError('频道主题最多 200 个字符。');
      return;
    }
    Core.updateChannelFromModal({ name: name, topic: topic });
  };

  Core.toggleArchiveFromModal = function toggleArchiveFromModal() {
    var cid = state.channelModalChannelId;
    if (!cid || cid === 'general') { return; }
    var ch = Core.findChannel(cid);
    var nextArchived = !(ch && ch.archived);
    var message = nextArchived
      ? '归档频道「' + (ch ? ch.name : cid) + '」？归档后普通导航隐藏它，历史消息仍可阅读，之后可取消归档。'
      : '取消归档频道「' + (ch ? ch.name : cid) + '」？';
    var confirmPromise = R.deps && typeof R.deps.confirmAction === 'function'
      ? R.deps.confirmAction(message, false)
      : Promise.resolve(true);
    confirmPromise.then(function (ok) {
      if (!ok) { return; }
      Core.updateChannelFromModal({ archived: nextArchived });
    });
  };

  Core.bindEvents = function bindEvents() {
    if (R.bound) { return; }
    R.bound = true;

    var input = Core.el('chat-input');
    if (input) {
      var resizeInput = function () {
        input.style.height = 'auto';
        input.style.height = Math.min(160, Math.max(24, input.scrollHeight)) + 'px';
        Core.syncSendButtonState();
      };
      input.addEventListener('compositionstart', function () { state.isComposing = true; });
      input.addEventListener('compositionend', function () { state.isComposing = false; });
      input.addEventListener('input', resizeInput);
      input.addEventListener('keydown', function (ev) {
        if (ev.key === 'Enter' && !ev.shiftKey && !state.isComposing && !ev.isComposing && ev.keyCode !== 229) {
          ev.preventDefault();
          Core.sendCurrent();
          input.style.height = 'auto';
          Core.syncSendButtonState();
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
          Core.handleFiles(files);
        }
      });
    }
    var sendBtn = Core.el('btn-chat-send');
    if (sendBtn) { sendBtn.addEventListener('click', Core.sendCurrent); }
    var emojiBtn = Core.el('btn-chat-emoji');
    if (emojiBtn) {
      emojiBtn.addEventListener('click', function (ev) {
        ev.stopPropagation();
        if (emojiBtn.disabled) { return; }
        Core.openComposerEmojiPopover(emojiBtn);
      });
    }
    var attachBtn = Core.el('btn-chat-attach');
    var fileInput = Core.el('chat-file-input');
    var mediaInput = Core.el('chat-media-input');
    var docInput = Core.el('chat-doc-input');
    if (attachBtn) {
      attachBtn.addEventListener('click', function (ev) {
        ev.stopPropagation();
        if (attachBtn.disabled) { return; }
        Core.toggleAttachMenu(attachBtn);
      });
    }
    if (fileInput) {
      fileInput.addEventListener('change', function () { Core.handleFiles(fileInput.files); });
    }
    if (mediaInput) {
      mediaInput.addEventListener('change', function () { Core.handleFiles(mediaInput.files); });
    }
    if (docInput) {
      docInput.addEventListener('change', function () { Core.handleFiles(docInput.files); });
    }
    var attachMenu = Core.el('chat-attach-menu');
    if (attachMenu) {
      attachMenu.addEventListener('click', function (ev) {
        var target = ev.target;
        if (!target || typeof target.closest !== 'function') { return; }
        var item = target.closest('[data-attach-pick]');
        if (!item) { return; }
        var pick = item.getAttribute('data-attach-pick');
        Core.closeAttachMenu();
        if (pick === 'media' && mediaInput) {
          mediaInput.click();
        } else if (pick === 'file' && docInput) {
          docInput.click();
        }
      });
    }
    var chatSurface = Core.el('chat-surface');
    var dropOverlay = Core.el('chat-drop-overlay');
    if (chatSurface && dropOverlay) {
      var hasFilesDrag = function (ev) {
        var types = ev.dataTransfer && ev.dataTransfer.types;
        if (!types) { return false; }
        return Array.prototype.indexOf.call(types, 'Files') >= 0;
      };
      chatSurface.addEventListener('dragenter', function (ev) {
        if (!hasFilesDrag(ev) || !state.spaceId) { return; }
        ev.preventDefault();
        R.dragCounter += 1;
        dropOverlay.hidden = false;
      });
      chatSurface.addEventListener('dragover', function (ev) {
        if (!hasFilesDrag(ev) || !state.spaceId) { return; }
        ev.preventDefault();
      });
      chatSurface.addEventListener('dragleave', function (ev) {
        if (!hasFilesDrag(ev)) { return; }
        R.dragCounter = Math.max(0, R.dragCounter - 1);
        if (R.dragCounter === 0) { dropOverlay.hidden = true; }
      });
      chatSurface.addEventListener('drop', function (ev) {
        if (!hasFilesDrag(ev) || !state.spaceId) { return; }
        ev.preventDefault();
        R.dragCounter = 0;
        dropOverlay.hidden = true;
        var ch = Core.findChannel(state.activeChannelId);
        if (ch && ch.archived) { return; }
        if (ev.dataTransfer && ev.dataTransfer.files && ev.dataTransfer.files.length) {
          Core.handleFiles(ev.dataTransfer.files);
        }
      });
    }
    var manageBtn = Core.el('btn-chat-manage');
    if (manageBtn) {
      manageBtn.addEventListener('click', function () {
        Core.openChannelModal('manage', state.activeChannelId);
      });
    }
    var archivedBtn = Core.el('btn-chat-archived');
    if (archivedBtn) {
      archivedBtn.addEventListener('click', function () {
        Core.openChannelModal('manage', state.activeChannelId);
      });
    }
    var messagesBox = Core.el('chat-messages');
    if (messagesBox) {
      messagesBox.addEventListener('scroll', function () {
        if (R.suppressScrollTrack) { return; }
        var distFromBottom = messagesBox.scrollHeight - messagesBox.clientHeight - messagesBox.scrollTop;
        R.chatPinToBottom = distFromBottom <= 48;
        R.activeScrollAnchor = R.chatPinToBottom ? null : Core.captureScrollAnchor(messagesBox);
      }, { passive: true });
      messagesBox.addEventListener('click', function (ev) {
        var target = ev.target;
        if (!target || typeof target.closest !== 'function') { return; }
        var jumpBtn = target.closest('[data-chat-jump]');
        if (jumpBtn) {
          Core.jumpToMessage(jumpBtn.getAttribute('data-chat-jump') || '');
          return;
        }
        var reactBtn = target.closest('[data-chat-react]');
        if (reactBtn) {
          Core.toggleReaction(
            reactBtn.getAttribute('data-chat-react-msg') || '',
            reactBtn.getAttribute('data-chat-react') || ''
          );
          return;
        }
        var stickerImg = target.closest('.gm-media-sticker');
        if (stickerImg) {
          ev.stopPropagation();
          Core.openStickerPackPreviewFromChat(stickerImg);
          return;
        }
        var emojiMenuBtn = target.closest('[data-chat-emoji-menu]');
        if (emojiMenuBtn) {
          ev.stopPropagation();
          Core.openEmojiPopover(emojiMenuBtn.getAttribute('data-chat-emoji-menu') || '', emojiMenuBtn);
          return;
        }
        var copyBtn = target.closest('[data-chat-copy-msg]');
        if (copyBtn) {
          Core.copyMessageText(copyBtn.getAttribute('data-chat-copy-msg') || '');
          return;
        }
        var replyBtn = target.closest('[data-chat-reply]');
        if (replyBtn) {
          Core.setReplyTo(replyBtn.getAttribute('data-chat-reply') || '');
          return;
        }
        var collectBtn = target.closest('[data-chat-collect-sticker]');
        if (collectBtn) {
          ev.stopPropagation();
          Core.collectStickerFromChat(collectBtn.getAttribute('data-chat-collect-sticker') || '');
          return;
        }
        var lightboxBtn = target.closest('[data-chat-lightbox]');
        if (lightboxBtn) {
          Core.openLightbox(lightboxBtn.getAttribute('data-chat-lightbox') || '');
          return;
        }
        var fetchBtn = target.closest('[data-chat-fetch]');
        if (fetchBtn) {
          Core.fetchAttachment(fetchBtn.getAttribute('data-chat-fetch') || '');
          return;
        }
        var textPreviewBtn = target.closest('[data-chat-text-preview]');
        if (textPreviewBtn) {
          Core.openTextPreview(textPreviewBtn.getAttribute('data-chat-text-preview') || '');
          return;
        }
        var saveBtn = target.closest('[data-chat-save]');
        if (saveBtn) {
          Core.saveAttachment(saveBtn.getAttribute('data-chat-save') || '');
          return;
        }
        if (target.closest('#btn-chat-load-earlier')) {
          Core.loadMessages({ reset: false });
        }
      });
    }
    var emojiPop = Core.el('chat-emoji-popover');
    if (emojiPop) {
      emojiPop.addEventListener('click', function (ev) {
        var target = ev.target;
        if (!target || typeof target.closest !== 'function') { return; }
        var tabBtn = target.closest('[data-ep-tab]');
        if (tabBtn) {
          ev.stopPropagation();
          var nextTab = tabBtn.getAttribute('data-ep-tab');
          if (nextTab === 'stickers' && R.emojiPopoverMode !== 'insert') { return; }
          if (nextTab === 'emoji' || nextTab === 'stickers') {
            R.emojiPopoverTab = nextTab;
            Core.renderEmojiPopoverContent();
            if (nextTab === 'stickers' && !R.stickerPacksLoaded) {
              Core.loadStickerPacks({ force: true });
            }
          }
          return;
        }
        var retryBtn = target.closest('[data-ep-pack-retry]');
        if (retryBtn) {
          ev.stopPropagation();
          Core.loadStickerPacks({ force: true });
          return;
        }
        var importBtn = target.closest('[data-ep-pack-import]');
        if (importBtn) {
          ev.stopPropagation();
          Core.importStickerFolderInteractive();
          return;
        }
        var deletePackBtn = target.closest('[data-ep-pack-delete]');
        if (deletePackBtn) {
          ev.stopPropagation();
          Core.deleteStickerPack(deletePackBtn.getAttribute('data-ep-pack-delete') || '');
          return;
        }
        var removeStickerBtn = target.closest('[data-sticker-remove-sha]');
        if (removeStickerBtn) {
          ev.stopPropagation();
          Core.removeStickerFromPack(
            removeStickerBtn.getAttribute('data-sticker-remove-pack') || '',
            removeStickerBtn.getAttribute('data-sticker-remove-sha') || ''
          );
          return;
        }
        var sendStickerBtn = target.closest('[data-chat-sticker]');
        if (sendStickerBtn) {
          ev.stopPropagation();
          Core.sendSticker(sendStickerBtn.getAttribute('data-chat-sticker') || '');
          return;
        }
        var catBtn = target.closest('[data-ep-cat]');
        if (catBtn) {
          ev.stopPropagation();
          var catId = catBtn.getAttribute('data-ep-cat') || '';
          R.emojiActiveCat = catId;
          R.emojiScrollLockUntil = Date.now() + 250;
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
          if (pid && pid !== R.stickerSelectedPackId) {
            R.stickerSelectedPackId = pid;
            Core.renderEmojiPopoverContent();
          }
          return;
        }
        var insertBtn = target.closest('[data-chat-insert-emoji]');
        if (insertBtn) {
          Core.insertEmojiAtCursor(insertBtn.getAttribute('data-chat-insert-emoji') || '');
          return;
        }
        var reactBtn = target.closest('[data-chat-react]');
        if (reactBtn) {
          Core.toggleReaction(
            reactBtn.getAttribute('data-chat-react-msg') || '',
            reactBtn.getAttribute('data-chat-react') || ''
          );
        }
      });
    }
    document.addEventListener('click', function (ev) {
      var target = ev.target;
      var pop = Core.el('chat-emoji-popover');
      if (pop && !pop.hidden) {
        var insideEmoji = target && typeof target.closest === 'function' && (
          target.closest('#chat-emoji-popover') ||
          target.closest('[data-chat-emoji-menu]') ||
          target.closest('#btn-chat-emoji')
        );
        if (!insideEmoji) { Core.hideEmojiPopover(); }
      }
      var menu = Core.el('chat-attach-menu');
      if (menu && !menu.hidden) {
        var insideMenu = target && typeof target.closest === 'function' && (
          target.closest('#chat-attach-menu') ||
          target.closest('#btn-chat-attach')
        );
        if (!insideMenu) { Core.closeAttachMenu(); }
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
        if (R.sharedLightbox && typeof R.sharedLightbox.isOpen === 'function' && R.sharedLightbox.isOpen()) {
          return;
        }
        if (R.fallbackLightboxEl && !R.fallbackLightboxEl.hidden) {
          Core.closeLightbox();
          ev.stopPropagation();
          return;
        }
        Core.hideEmojiPopover();
        Core.closeAttachMenu();
      }
    });
    var replyBar = Core.el('chat-reply-bar');
    if (replyBar) {
      replyBar.addEventListener('click', function (ev) {
        var target = ev.target;
        if (target && typeof target.closest === 'function' && target.closest('#btn-chat-cancel-reply')) {
          state.replyTo = '';
          Core.renderReplyBar();
        }
      });
    }
    var attachmentBar = Core.el('chat-attachment-bar');
    if (attachmentBar) {
      attachmentBar.addEventListener('click', function (ev) {
        var target = ev.target;
        if (!target || typeof target.closest !== 'function') { return; }
        var cancelBtn = target.closest('[data-chat-cancel-upload]');
        if (cancelBtn) {
          Core.cancelUpload(cancelBtn.getAttribute('data-chat-cancel-upload') || '');
          return;
        }
        var removeBtn = target.closest('[data-chat-remove-attachment]');
        if (removeBtn) {
          var index = Number(removeBtn.getAttribute('data-chat-remove-attachment'));
          if (isFinite(index) && index >= 0 && index < state.pendingAttachments.length) {
            Core.revokeItemUrls(state.pendingAttachments[index]);
            state.pendingAttachments.splice(index, 1);
            Core.renderAttachmentBar();
          }
        }
      });
    }

    var textPreviewModal = Core.el('chat-text-preview-modal');
    if (textPreviewModal) {
      textPreviewModal.addEventListener('modal:close', function () {
        Core.resetTextPreviewState();
      });
    }
    var textPreviewCopyBtn = Core.el('btn-text-preview-copy');
    if (textPreviewCopyBtn) {
      textPreviewCopyBtn.addEventListener('click', function () {
        if (textPreviewCopyBtn.disabled) { return; }
        var okMsg = R.textPreviewState.truncated ? '已复制当前预览内容（前 512 KiB）' : '已复制全文';
        if (R.deps && typeof R.deps.copyText === 'function') {
          R.deps.copyText(R.textPreviewState.text, okMsg);
          return;
        }
        if (navigator.clipboard && typeof navigator.clipboard.writeText === 'function') {
          navigator.clipboard.writeText(R.textPreviewState.text).then(function () {
            Core.toast(okMsg);
          }).catch(function () {});
        }
      });
    }
    var textPreviewSaveBtn = Core.el('btn-text-preview-save');
    if (textPreviewSaveBtn) {
      textPreviewSaveBtn.addEventListener('click', function () {
        if (R.textPreviewState.sha) {
          Core.saveAttachment(R.textPreviewState.sha);
        }
      });
    }

    var createBtn = Core.el('btn-channel-create');
    if (createBtn) { createBtn.addEventListener('click', Core.createChannelFromModal); }
    var saveBtn2 = Core.el('btn-channel-save');
    if (saveBtn2) { saveBtn2.addEventListener('click', Core.saveChannelFromModal); }
    var archiveBtn2 = Core.el('btn-channel-archive-toggle');
    if (archiveBtn2) { archiveBtn2.addEventListener('click', Core.toggleArchiveFromModal); }
    var closeBtn = Core.el('btn-close-channel');
    if (closeBtn) { closeBtn.addEventListener('click', Core.closeChannelModal); }
    var cancelBtn = Core.el('btn-cancel-channel');
    if (cancelBtn) { cancelBtn.addEventListener('click', Core.closeChannelModal); }
    var archivedList = Core.el('channel-archived-list');
    if (archivedList) {
      archivedList.addEventListener('click', function (ev) {
        var target = ev.target;
        if (!target || typeof target.closest !== 'function') { return; }
        var btn = target.closest('[data-channel-unarchive]');
        if (!btn) { return; }
        var cid = btn.getAttribute('data-channel-unarchive') || '';
        if (!cid) { return; }
        Core.call('update_channel', (function () {
          var args = { space_id: state.spaceId, channel_id: cid, archived: false };
          var head = Core.baseHeadId();
          if (head) { args.base_head_id = head; }
          return args;
        })()).then(function (res) {
          if (!res || res.success === false) {
            Core.showError(Core.errorText(res, '取消归档失败'));
            return;
          }
          Core.toast('已取消归档');
          Core.renderArchivedList();
          Core.afterChannelMutation();
        }).catch(function (err) {
          Core.showError('取消归档失败：' + String(err && err.message ? err.message : err));
        });
      });
    }

    document.addEventListener('click', function (ev) {
      var target = ev.target;
      if (!target || typeof target.closest !== 'function') { return; }
      var addBtn = target.closest('#sticker-peer-modal [data-ep-pack-add]');
      if (addBtn) {
        ev.preventDefault();
        Core.addPeerStickerPack(
          addBtn.getAttribute('data-peer-device') || '',
          addBtn.getAttribute('data-peer-pack-id') || ''
        );
      }
    });
  };
})();
