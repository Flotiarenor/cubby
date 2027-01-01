/**
 * group-mesh「文字频道」入口与对外 facade。
 *
 * 装载期只登记 window.GroupMeshChat，不直接访问 DOM；由 js/app.js 在
 * DOMContentLoaded 时注入依赖并驱动空间上下文切换。内部实现按职责拆在：
 *   chat-core.js        状态、常量、安全转义/格式化、DOM 与 Bridge 辅助
 *   chat-render.js      消息/附件渲染、滚动锚定与 DOM 协调更新
 *   chat-video.js       视频播放器与全屏交互
 *   chat-preview.js     文本只读预览与图片灯箱
 *   chat-attachments.js 上传/拉取/轮询/保存与草稿附件卡片
 *   chat-stickers.js    表情与表情包
 *   chat-session.js     频道/消息加载、已读、草稿与发送
 *   chat-events.js      频道管理弹窗与事件绑定
 *
 * 安全边界：
 *   - 所有消息正文、频道名/主题、附件文件名等外部字符串一律转义后渲染；
 *   - 正文链接只允许 http/https，其他协议作为纯文本；
 *   - 内联媒体只接受白名单 MIME，且在附件已完成缓存（cached）时按受控 URL 渲染。
 */
(function () {
  'use strict';

  var Core = window.GroupMeshChatInternal;
  var R = Core.runtime;
  var state = Core.state;

  window.GroupMeshChat = {
    init: function (injected) {
      R.deps = injected || {};
      Core.bindEvents();
    },
    setSpaceContext: Core.setSpaceContext,
    setActiveChannel: Core.setActiveChannel,
    getChannels: function () { return state.channels.slice(); },
    hasLoadedChannels: function () { return state.channelsLoaded; },
    hasChannel: function (channelId) { return Boolean(Core.findChannel(String(channelId || ''))); },
    isUsableChannel: Core.isUsableChannel,
    canManageChannels: function () { return state.canManage; },
    getActiveChannelId: function () { return state.activeChannelId; },
    currentChannel: function () { return Core.findChannel(state.activeChannelId); },
    openCreateChannelDialog: function () { Core.openChannelModal('create', ''); },
    openChannelModal: Core.openChannelModal,
    refreshFromChannels: function () { return Core.loadChannels({ reloadMessages: true }); },
    reloadMessages: function () { return Core.loadMessages({ reset: true }); },
    rerenderMessages: function () { Core.renderMessages(); },
    setVisible: function (visible) {
      var next = Boolean(visible);
      if (state.visible === next) { return; }
      state.visible = next;
      if (next) {
        Core.markReadIfVisible();
        Core.resumeAttachmentPolls();
      } else {
        Core.stopAllFetchTimers();
      }
    },
    stopPolling: function () {
      state.disposed = true;
      Core.stopAllFetchTimers();
      Core.closeLightbox();
      Core.closeAttachMenu();
      Core.hideEmojiPopover();
      Core.resetTextPreviewState();
      state.pendingAttachments.forEach(function (item) { Core.revokeItemUrls(item); });
      state.uploads.forEach(function (task) {
        task.aborted = true;
        Core.abortServerUpload(task);
        Core.revokeItemUrls(task);
      });
      state.uploads = [];
      state.pendingAttachments = [];
    },
    escapeHtml: Core.escapeHtml,
    sanitizeUrl: Core.sanitizeUrl,
    safeUrl: Core.sanitizeUrl,
    sanitizePreviewUrl: Core.sanitizePreviewUrl,
    sanitizeMediaUrl: Core.sanitizeMediaUrl,
    classifyAttachment: Core.classifyAttachment,
    formatDuration: Core.formatDuration,
    renderMessageBody: Core.renderMessageBody,
    renderMessageBodyHtml: Core.renderMessageBody,
    renderBodyHtml: Core.renderMessageBody,
    renderMessage: Core.renderMessage,
    renderMessageHtml: Core.renderMessage,
    isImagePreviewMime: Core.isImagePreviewMime,
    isVideoPreviewMime: Core.isVideoPreviewMime,
    isTextPreviewableAttachment: Core.isTextPreviewableAttachment,
    setStickerPacks: Core.setStickerPacks,
    getEmojiCount: function () {
      return Core.EMOJI_CATEGORIES.reduce(function (sum, cat) { return sum + cat.emojis.length; }, 0);
    }
  };
})();
