/**
 * group-mesh v2 「文件共享」频道分片（按空间隔离的共享文件夹、成员浏览、256 KiB 二进制传输、物化与镜像）。
 *
 * 装载期仅在 window 上注册 GroupMeshFiles，不直接访问 DOM；
 * 由 js/app.js 在 DOMContentLoaded 时注入依赖并驱动当前空间上下文切换。
 */
(function () {
  'use strict';

  var deps = null;
  var state = {
    spaceId: '',
    localShares: [],
    peers: [],
    selectedDeviceId: '',
    selectedShareId: '',
    selectedWritable: false,
    currentPath: '',
    entries: [],
    cacheSummary: null,
    activeUploadId: '',
    uploadPollTimer: null
  };

  function el(id) {
    return document.getElementById(id);
  }

  function esc(val) {
    return deps ? deps.escapeHtml(val) : String(val == null ? '' : val);
  }

  function icon(name) {
    return deps ? deps.iconHtml(name) : '';
  }

  function formatBytes(bytes) {
    return deps ? deps.formatSize(bytes) : String(bytes || 0) + ' B';
  }

  function stopUploadPoll() {
    if (state.uploadPollTimer) {
      clearTimeout(state.uploadPollTimer);
      state.uploadPollTimer = null;
    }
  }

  function setSpaceContext(spaceId, localShares) {
    var changedSpace = state.spaceId !== spaceId;
    state.spaceId = spaceId || '';
    state.localShares = Array.isArray(localShares) ? localShares : [];
    if (changedSpace) {
      stopUploadPoll();
      state.peers = [];
      state.selectedDeviceId = '';
      state.selectedShareId = '';
      state.selectedWritable = false;
      state.currentPath = '';
      state.entries = [];
      state.cacheSummary = null;
      state.activeUploadId = '';
    }
    renderLocalShares();
    if (changedSpace && state.spaceId) {
      renderPeers();
      renderEntries();
      refreshSpaceFiles(false);
    }
  }

  function renderLocalShares() {
    var box = el('local-shares-body');
    if (!box) { return; }
    if (!state.localShares.length) {
      box.innerHTML =
        '<div class="empty-state empty-state--inline">' +
          '<div class="empty-state-text">当前空间尚未共享本机文件夹</div>' +
          '<div class="empty-state-hint">在下方选择本机目录即可对该空间成员按权限开放读取或上传。</div>' +
        '</div>';
      return;
    }
    var aclLabels = { group: '全体成员', admins: '群主与管理员', owner: '仅我的账号' };
    box.innerHTML = '<div class="gm-row-list">' + state.localShares.map(function (item) {
      var acl = item.acl || {};
      var readLabel = aclLabels[acl.read] || acl.read || '全体成员';
      var writeLabel = aclLabels[acl.write] || acl.write || '仅我的账号';
      var usageParts = [];
      if (typeof item.file_count === 'number') {
        usageParts.push(item.file_count + ' 个文件');
      }
      if (typeof item.used_bytes === 'number') {
        usageParts.push(formatBytes(item.used_bytes));
      }
      var availBadge = item.available
        ? '<span class="gm-badge gm-badge-ok">可用</span>'
        : '<span class="gm-badge gm-badge-danger">目录不可访问</span>';
      return (
        '<div class="gm-row-item">' +
          '<div class="gm-row-main">' +
            '<div><strong>' + esc(item.share_id) + '</strong> ' + availBadge +
              ' <span class="gm-badge">读：' + esc(readLabel) + ' · 写：' + esc(writeLabel) + '</span>' +
              (usageParts.length ? ' <span class="gm-hint-inline">' + esc(usageParts.join(' · ')) + '</span>' : '') +
            '</div>' +
            '<div class="gm-row-sub">' + esc(item.path) + '</div>' +
          '</div>' +
          '<div class="gm-actions">' +
            '<button type="button" class="btn btn-sm btn-danger" data-remove-share="' + esc(item.share_id) + '">取消共享</button>' +
          '</div>' +
        '</div>'
      );
    }).join('') + '</div>';
  }

  function refreshLocalShareUsage() {
    if (!state.spaceId || !deps) { return; }
    deps.call('refresh_share_roots', { space_id: state.spaceId }).then(function (res) {
      if (!res || res.success === false) {
        deps.showError((res && res.error) || '扫描共享目录用量失败');
        return;
      }
      state.localShares = res.roots || [];
      renderLocalShares();
      deps.toast('已更新本空间共享目录用量');
    }).catch(function (err) {
      deps.showError(String(err));
    });
  }

  function refreshSpaceFiles(forceProbe) {
    if (!state.spaceId || !deps) { return Promise.resolve(); }
    var targetSid = state.spaceId;
    return Promise.all([
      deps.call('list_peers', { space_id: targetSid, refresh: Boolean(forceProbe) }),
      deps.call('remote_cache', { space_id: targetSid })
    ]).then(function (results) {
      if (state.spaceId !== targetSid) { return; }
      var peerRes = results[0];
      var cacheRes = results[1];
      if (peerRes && peerRes.success !== false) {
        state.peers = peerRes.peers || [];
        renderPeers();
        if (deps.onPeersCount) {
          deps.onPeersCount(state.peers.length);
        }
      }
      if (cacheRes && cacheRes.success !== false) {
        state.cacheSummary = cacheRes;
        renderCacheSummary();
      }
    }).catch(function () {
      /* 后台静默探测异常不弹阻断横幅 */
    });
  }

  function renderCacheSummary() {
    var node = el('remote-cache-summary');
    if (!node) { return; }
    var summary = state.cacheSummary;
    if (!summary || !Array.isArray(summary.items) || !summary.items.length) {
      node.textContent = '物化缓存为空';
      return;
    }
    node.textContent = '物化缓存：' + summary.items.length + ' 项 · ' + formatBytes(summary.total_bytes || 0);
  }

  function renderPeers() {
    var list = el('remote-peers-list');
    if (!list) { return; }
    if (!state.peers.length) {
      list.innerHTML =
        '<div class="empty-state empty-state--inline">' +
          '<div class="empty-state-text">暂无可浏览的成员共享</div>' +
          '<div class="empty-state-hint">邀请成员加入空间或绑定另一台设备后，对方开放的共享目录会显示在这里。</div>' +
        '</div>';
      return;
    }
    list.innerHTML = state.peers.map(function (peer) {
      var reachable = Boolean(peer.online);
      var reachLabel = reachable ? '上次探测可达' : '暂不可达';
      var shares = Array.isArray(peer.shares) ? peer.shares : [];
      var sharesHtml = shares.length
        ? shares.map(function (sh) {
          var sid = sh.share_id || '';
          var active = (state.selectedDeviceId === peer.device_id && state.selectedShareId === sid);
          return (
            '<button type="button" class="gm-share-btn' + (active ? ' is-active' : '') + '"' +
              ' data-peer-device="' + esc(peer.device_id) + '"' +
              ' data-peer-share="' + esc(sid) + '"' +
              ' data-peer-writable="' + (sh.writable ? '1' : '0') + '">' +
              '<span>' + icon('folder') + ' ' + esc(sid) + '</span>' +
              '<span class="gm-hint-inline">' + (sh.writable ? '可读写' : '只读') + '</span>' +
            '</button>'
          );
        }).join('')
        : '<div class="gm-hint-inline">无可见共享目录</div>';

      return (
        '<div class="gm-peer-group">' +
          '<div class="gm-peer-head">' +
            '<span><span class="gm-badge gm-badge-muted gm-peer-reach">' + esc(reachLabel) + '</span> ' +
              esc(peer.name || peer.device_id) + '</span>' +
            (peer.vip ? '<span class="gm-mono">' + esc(peer.vip) + '</span>' : '') +
          '</div>' +
          sharesHtml +
        '</div>'
      );
    }).join('');
  }

  function selectRemoteShare(deviceId, shareId, writable) {
    state.selectedDeviceId = deviceId;
    state.selectedShareId = shareId;
    state.selectedWritable = Boolean(writable);
    state.currentPath = '';
    renderPeers();
    loadRemoteDirectory('');
  }

  function loadRemoteDirectory(relPath) {
    if (!state.spaceId || !state.selectedDeviceId || !state.selectedShareId || !deps) {
      renderEntries();
      return;
    }
    var box = el('remote-entries-body');
    if (box) {
      box.innerHTML = '<div class="empty-state empty-state--inline"><div class="empty-state-text">正在读取远端目录…</div></div>';
    }
    deps.call('list_remote', {
      space_id: state.spaceId,
      device_id: state.selectedDeviceId,
      share_id: state.selectedShareId,
      path: relPath || ''
    }).then(function (res) {
      if (!res || res.success === false) {
        deps.showError((res && res.error) || '读取远端共享目录失败');
        renderEntries();
        return;
      }
      state.currentPath = res.path || '';
      state.entries = res.entries || [];
      renderEntries();
    }).catch(function (err) {
      deps.showError(String(err));
      renderEntries();
    });
  }

  function renderEntries() {
    var bar = el('remote-breadcrumb');
    var box = el('remote-entries-body');
    if (!bar || !box) { return; }

    if (!state.selectedDeviceId || !state.selectedShareId) {
      bar.innerHTML = '<span class="gm-hint-inline">在左侧选择一台成员设备下的共享目录</span>';
      box.innerHTML =
        '<div class="empty-state empty-state--inline">' +
          '<div class="empty-state-text">尚未选择远端共享目录</div>' +
        '</div>';
      return;
    }

    var parentPath = '';
    if (state.currentPath) {
      var segs = state.currentPath.split('/');
      segs.pop();
      parentPath = segs.join('/');
    }

    bar.innerHTML =
      '<div class="gm-actions">' +
        (state.currentPath
          ? '<button type="button" class="btn btn-sm" data-nav-dir="' + esc(parentPath) + '">' + icon('arrow-up') + ' 上级</button>'
          : '') +
        '<span class="gm-mono">' + esc(state.selectedShareId) + '/' + esc(state.currentPath) + '</span>' +
      '</div>' +
      '<div class="gm-actions">' +
        '<button type="button" class="btn btn-sm" id="btn-materialize-share">按需物化</button>' +
        '<button type="button" class="btn btn-sm" id="btn-open-mirror">完整镜像…</button>' +
        (state.selectedWritable
          ? '<button type="button" class="btn btn-sm btn-primary" id="btn-open-upload">上传文件…</button>'
          : '') +
      '</div>';

    if (!state.entries.length) {
      box.innerHTML =
        '<div class="empty-state empty-state--inline">' +
          '<div class="empty-state-text">此目录为空</div>' +
        '</div>';
      return;
    }

    box.innerHTML = state.entries.map(function (entry) {
      if (entry.is_dir) {
        return (
          '<div class="gm-entry-row">' +
            '<button type="button" class="gm-entry-link" data-nav-dir="' + esc(entry.path) + '">' +
              icon('folder-open') + ' <span>' + esc(entry.name) + '</span>' +
            '</button>' +
            '<span class="gm-hint-inline">文件夹</span>' +
          '</div>'
        );
      }
      return (
        '<div class="gm-entry-row">' +
          '<span>' + icon('file-text') + ' ' + esc(entry.name) + '</span>' +
          '<div class="gm-actions">' +
            '<span class="gm-hint-inline">' + esc(formatBytes(entry.size || 0)) + '</span>' +
            '<button type="button" class="btn btn-sm" data-download-path="' + esc(entry.path) + '">' +
              icon('download') + ' 取回' +
            '</button>' +
          '</div>' +
        '</div>'
      );
    }).join('');
  }

  function showTransferBar(html) {
    var bar = el('remote-transfer-status');
    if (!bar) { return; }
    if (!html) {
      bar.hidden = true;
      bar.innerHTML = '';
      return;
    }
    bar.hidden = false;
    bar.innerHTML = html;
  }

  function downloadFile(remotePath) {
    if (!state.spaceId || !deps) { return; }
    showTransferBar('<span>正在通过后量子二进制流下载 <code>' + esc(remotePath) + '</code>…</span>');
    deps.call('download_remote', {
      space_id: state.spaceId,
      device_id: state.selectedDeviceId,
      share_id: state.selectedShareId,
      path: remotePath,
      overwrite: true
    }).then(function (res) {
      showTransferBar('');
      if (!res || res.success === false) {
        deps.showError((res && res.error) || '下载文件失败');
        return;
      }
      deps.toast('已下载至：' + (res.local_path || remotePath));
    }).catch(function (err) {
      showTransferBar('');
      deps.showError(String(err));
    });
  }

  function materializeSelected() {
    if (!state.spaceId || !state.selectedDeviceId || !state.selectedShareId || !deps) { return; }
    showTransferBar('<span>正在同步目录结构与占位索引…</span>');
    deps.call('materialize_remote', {
      space_id: state.spaceId,
      device_id: state.selectedDeviceId,
      share_id: state.selectedShareId,
      path: state.currentPath || ''
    }).then(function (res) {
      showTransferBar('');
      if (!res || res.success === false) {
        deps.showError((res && res.error) || '物化远端目录失败');
        return;
      }
      deps.toast('已物化目录（' + (res.files || 0) + ' 个按需占位文件）：' + (res.root || ''));
      refreshSpaceFiles(false);
    }).catch(function (err) {
      showTransferBar('');
      deps.showError(String(err));
    });
  }

  function pollUploadTask(taskId) {
    stopUploadPoll();
    if (!state.spaceId || !taskId || !deps) { return; }
    deps.call('upload_status', { space_id: state.spaceId, task_id: taskId }).then(function (res) {
      if (!res || res.success === false || !res.task) {
        showTransferBar('');
        return;
      }
      var task = res.task;
      if (task.state === 'running') {
        showTransferBar(
          '<span>正在上传 <code>' + esc(task.remote_path) + '</code>：' +
            esc(String(task.percent || 0)) + '%（' + esc(formatBytes(task.sent || 0)) + ' / ' + esc(formatBytes(task.total || 0)) + '）</span>' +
          '<button type="button" class="btn btn-sm btn-danger" data-cancel-upload="' + esc(task.task_id) + '">取消上传</button>'
        );
        state.uploadPollTimer = setTimeout(function () { pollUploadTask(taskId); }, 400);
        return;
      }
      showTransferBar('');
      state.activeUploadId = '';
      if (task.state === 'done') {
        deps.toast('上传完成：' + task.remote_path);
        loadRemoteDirectory(state.currentPath);
      } else if (task.state === 'cancelled') {
        deps.toast('已取消上传任务');
      } else {
        deps.showError('上传失败：' + (task.error || task.state));
      }
    }).catch(function () {
      showTransferBar('');
    });
  }

  function bindEvents() {
    var browseBtn = el('btn-browse-share-dir');
    if (browseBtn) {
      browseBtn.addEventListener('click', function () {
        if (!window.FolderPicker || typeof window.FolderPicker.openDirBrowser !== 'function') { return; }
        var cur = (el('share-path-input') && el('share-path-input').value) || '';
        window.FolderPicker.openDirBrowser(cur).then(function (picked) {
          if (picked && el('share-path-input')) {
            el('share-path-input').value = picked;
            var idInput = el('share-id-input');
            if (idInput && !idInput.value.trim()) {
              var parts = String(picked).replace(/[\\/]+$/, '').split(/[\\/]/);
              idInput.value = (parts[parts.length - 1] || 'share').slice(0, 32);
            }
          }
        });
      });
    }

    var addBtn = el('btn-add-share');
    if (addBtn) {
      addBtn.addEventListener('click', function () {
        if (!state.spaceId) { return; }
        var sid = (el('share-id-input') && el('share-id-input').value || '').trim();
        var spath = (el('share-path-input') && el('share-path-input').value || '').trim();
        var readVal = (el('share-read-select') && el('share-read-select').value) || 'group';
        var writeVal = (el('share-write-select') && el('share-write-select').value) || 'owner';
        deps.call('add_share', {
          space_id: state.spaceId,
          share_id: sid,
          path: spath,
          read: readVal,
          write: writeVal
        }).then(function (res) {
          if (!res || res.success === false) {
            deps.showError((res && res.error) || '添加共享文件夹失败');
            return;
          }
          if (el('share-id-input')) { el('share-id-input').value = ''; }
          if (el('share-path-input')) { el('share-path-input').value = ''; }
          deps.toast('已共享文件夹：' + res.share_id);
          deps.refresh();
        }).catch(function (err) { deps.showError(String(err)); });
      });
    }

    var localBox = el('local-shares-body');
    if (localBox) {
      localBox.addEventListener('click', function (ev) {
        var btn = ev.target.closest('[data-remove-share]');
        if (!btn || !state.spaceId) { return; }
        var shareId = btn.getAttribute('data-remove-share') || '';
        deps.confirmAction('取消共享 "' + shareId + '"？（不会删除本地文件夹中的任何文件）', true).then(function (ok) {
          if (!ok) { return; }
          deps.call('remove_share', { space_id: state.spaceId, share_id: shareId }).then(function (res) {
            if (!res || res.success === false) {
              deps.showError((res && res.error) || '取消共享失败');
              return;
            }
            deps.toast('已取消共享：' + shareId);
            deps.refresh();
          });
        });
      });
    }

    var refreshLocalBtn = el('btn-refresh-local-shares');
    if (refreshLocalBtn) {
      refreshLocalBtn.addEventListener('click', refreshLocalShareUsage);
    }

    var refreshPeersBtn = el('btn-refresh-peers');
    if (refreshPeersBtn) {
      refreshPeersBtn.addEventListener('click', function () {
        refreshSpaceFiles(true);
      });
    }

    var clearCacheBtn = el('btn-clear-remote-cache');
    if (clearCacheBtn) {
      clearCacheBtn.addEventListener('click', function () {
        if (!state.spaceId) { return; }
        deps.call('clear_remote_cache', { space_id: state.spaceId }).then(function (res) {
          if (!res || res.success === false) {
            deps.showError((res && res.error) || '清理缓存失败');
            return;
          }
          deps.toast('已清理当前空间的远端物化缓存');
          refreshSpaceFiles(false);
        });
      });
    }

    var peersList = el('remote-peers-list');
    if (peersList) {
      peersList.addEventListener('click', function (ev) {
        var btn = ev.target.closest('[data-peer-share]');
        if (!btn) { return; }
        selectRemoteShare(
          btn.getAttribute('data-peer-device') || '',
          btn.getAttribute('data-peer-share') || '',
          btn.getAttribute('data-peer-writable') === '1'
        );
      });
    }

    var filesArea = el('panel-files');
    if (filesArea) {
      filesArea.addEventListener('click', function (ev) {
        var navBtn = ev.target.closest('[data-nav-dir]');
        if (navBtn) {
          loadRemoteDirectory(navBtn.getAttribute('data-nav-dir') || '');
          return;
        }
        var dlBtn = ev.target.closest('[data-download-path]');
        if (dlBtn) {
          downloadFile(dlBtn.getAttribute('data-download-path') || '');
          return;
        }
        var cancelBtn = ev.target.closest('[data-cancel-upload]');
        if (cancelBtn && state.spaceId) {
          var tid = cancelBtn.getAttribute('data-cancel-upload') || '';
          deps.call('cancel_upload', { space_id: state.spaceId, task_id: tid }).catch(function () {});
          return;
        }
        if (ev.target.closest('#btn-materialize-share')) {
          materializeSelected();
          return;
        }
        if (ev.target.closest('#btn-open-upload')) {
          var hint = el('upload-target-hint');
          if (hint) {
            hint.textContent = '目标共享：' + state.selectedShareId + (state.currentPath ? ('/' + state.currentPath) : '');
          }
          if (el('upload-remote-input')) {
            el('upload-remote-input').value = state.currentPath ? (state.currentPath + '/') : '';
          }
          deps.openModal('upload-modal');
          return;
        }
        if (ev.target.closest('#btn-open-mirror')) {
          var mhint = el('mirror-target-hint');
          if (mhint) {
            mhint.textContent = '将成员共享 "' + state.selectedShareId + '" 完整取回到本机文件夹（支持增量比对）。';
          }
          deps.openModal('mirror-modal');
        }
      });
    }

    var closeUp = el('btn-close-upload');
    if (closeUp) {
      closeUp.addEventListener('click', function () { deps.closeModal('upload-modal'); });
    }

    var submitUp = el('btn-submit-upload');
    if (submitUp) {
      submitUp.addEventListener('click', function () {
        if (!state.spaceId) { return; }
        var localPath = (el('upload-local-input') && el('upload-local-input').value || '').trim();
        var remotePath = (el('upload-remote-input') && el('upload-remote-input').value || '').trim();
        var overwrite = Boolean(el('upload-overwrite-checkbox') && el('upload-overwrite-checkbox').checked);
        deps.call('upload_remote', {
          space_id: state.spaceId,
          device_id: state.selectedDeviceId,
          share_id: state.selectedShareId,
          local_path: localPath,
          remote_path: remotePath,
          overwrite: overwrite
        }).then(function (res) {
          if (!res || res.success === false) {
            deps.showError((res && res.error) || '启动上传失败');
            return;
          }
          deps.closeModal('upload-modal');
          state.activeUploadId = res.task_id || '';
          pollUploadTask(state.activeUploadId);
        }).catch(function (err) { deps.showError(String(err)); });
      });
    }

    var browseMirror = el('btn-browse-mirror-dir');
    if (browseMirror) {
      browseMirror.addEventListener('click', function () {
        if (!window.FolderPicker || typeof window.FolderPicker.openDirBrowser !== 'function') { return; }
        var cur = (el('mirror-dest-input') && el('mirror-dest-input').value) || '';
        window.FolderPicker.openDirBrowser(cur).then(function (picked) {
          if (picked && el('mirror-dest-input')) {
            el('mirror-dest-input').value = picked;
          }
        });
      });
    }

    var closeMirror = el('btn-close-mirror');
    if (closeMirror) {
      closeMirror.addEventListener('click', function () { deps.closeModal('mirror-modal'); });
    }

    var submitMirror = el('btn-submit-mirror');
    if (submitMirror) {
      submitMirror.addEventListener('click', function () {
        if (!state.spaceId) { return; }
        var dest = (el('mirror-dest-input') && el('mirror-dest-input').value || '').trim();
        deps.closeModal('mirror-modal');
        showTransferBar('<span>正在镜像共享目录到本地 <code>' + esc(dest) + '</code>…</span>');
        deps.call('mirror_share', {
          space_id: state.spaceId,
          device_id: state.selectedDeviceId,
          share_id: state.selectedShareId,
          destination: dest
        }).then(function (res) {
          showTransferBar('');
          if (!res || res.success === false) {
            deps.showError((res && res.error) || '镜像共享目录失败');
            return;
          }
          deps.toast('镜像完成：新增/更新 ' + (res.fetched || 0) + ' 个文件，未变 ' + (res.unchanged || 0) + ' 个');
        }).catch(function (err) {
          showTransferBar('');
          deps.showError(String(err));
        });
      });
    }
  }

  window.GroupMeshFiles = {
    init: function (injected) {
      deps = injected;
      bindEvents();
    },
    setSpaceContext: setSpaceContext,
    refreshSpaceFiles: refreshSpaceFiles,
    stopPolling: stopUploadPoll
  };
})();
