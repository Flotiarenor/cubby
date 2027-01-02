// ============================================================
// 格子铺图片相册 — 返回导航栈、相册右键菜单、统计与新建相册
//
// 本文件是 ImageViewer.prototype 的一个分片：类骨架与构造函数在 app.js，
// 这里用 Object.assign 把方法扩回同一个原型。**加载顺序是硬约束** —— 必须在
// app.js 之后、实例化之前（见 index.html），契约由 tests/js/image_viewer_app_split.mjs 把关。
// ============================================================

Object.assign(ImageViewer.prototype, {

    _handleBack() {
        // 灯箱盖在图片层之上：壳返回先关它，本次返回不改变层级。
        if (this._closeLightbox()) return;
        if (this.mode === 'images') {
            this._cancelSlideshow();
            // 时间线「按图片」层是相册层的下钻，返回目标固定是按时分组的相册卡片：
            // 不消费 navStack（那是混合瀑布流逐层点入的栈），也不动 currentView。
            if (this._recentActive) {
                this.timelineMode = 'albums';
                this._recentActive = false;
                this.currentPath = '';
                this.showAlbums();
                this._restoreScroll();
                return;
            }
            if (this.navStack.length) {
                const prev = this._popNavStack();
                if (prev === '') {
                    this.mode = 'albums';
                    this.childParentPath = '';
                    this.currentPath = '';
                    this.fromChildren = false;
                    this.showAlbums();
                    this._restoreScroll();
                } else {
                    this._showFolder(prev);
                }
                return;
            }
            if (this.fromChildren && this.childParentPath) {
                this.mode = 'children';
                this.currentPath = this.childParentPath;
                this.showAlbums();
                this._restoreScroll();
            } else {
                this.mode = 'albums';
                this.childParentPath = '';
                this.currentPath = '';
                this.fromChildren = false;
                this.showAlbums();
                this._restoreScroll();
            }
        } else if (this.mode === 'children') {
            if (this.navStack.length) {
                const prev = this._popNavStack();
                if (prev === '') {
                    this.mode = 'albums';
                    this.childParentPath = '';
                    this.currentPath = '';
                    this.fromChildren = false;
                    this.showAlbums();
                    this._restoreScroll();
                } else {
                    this._showFolder(prev);
                }
            } else {
                // 子相册可以多层嵌套：返回上一级子相册，只有顶层子相册才回全部相册。
                const parent = this._parentChildrenPath();
                if (parent) {
                    this.mode = 'children';
                    this.childParentPath = parent;
                    this.currentPath = parent;
                    this.fromChildren = true;
                    this.showAlbums();
                    this._restoreScroll();
                } else {
                    this.mode = 'albums';
                    this.childParentPath = '';
                    this.currentPath = '';
                    this.fromChildren = false;
                    this.showAlbums();
                    this._restoreScroll();
                }
            }
        }
    },

    /** 当前子相册层的父目录；顶层子相册返回空串（表示再返回就是全部相册）。 */
    _parentChildrenPath() {
        const path = this.childParentPath;
        if (!path) return '';
        const album = this.albums.find(a => a.path === path);
        if (album && album.parent) return album.parent;
        return path.split('/').slice(0, -1).join('/');
    },

    showAlbumMenu(path, e) {
        this._closeAlbumMenu();
        const album = this.albums.find(a => a.path === path);
        if (!album) return;
        const promoted = this.albumConfig.promoted || [];
        const visibleEmpty = this.albumConfig.visible_empty_dirs || [];
        const items = [];
        // 子相册默认折叠：顶层容器目录与额外根 / 网络位置根的命名空间节点
        // 给出「展开/收纳」切换；更深层的目录由祖先决定是否可见，不在这里单独展开
        if (this._canToggleChildren(album)) {
            const isCollapsed = this._isCollapsed(album);
            items.push({
                label: isCollapsed ? '展开子相册' : '收纳子相册',
                action: isCollapsed ? 'expand' : 'collapse'
            });
        }
        if (album.depth > 1) {
            items.push({
                label: promoted.includes(path) ? '收回父相册' : '提升到全部相册',
                action: promoted.includes(path) ? 'unpromote' : 'promote'
            });
        }
        // 「新建相册」建出来的空目录：可从视图中移除（目录本身保留）
        if (!album.readable && visibleEmpty.includes(path)) {
            items.push({
                label: '不再显示此空相册',
                action: 'forget-empty',
                danger: true
            });
        }
        items.push({
            label: '重建此相册缩略图',
            action: 'rebuild'
        });
        if (!items.length) return;
        const menuEl = document.createElement('div');
        menuEl.className = 'iv-context-menu';
        menuEl.innerHTML = items.map(it => `<button data-act="${it.action}">${it.label}</button>`).join('');
        menuEl.style.left = `${Math.min(e.clientX, window.innerWidth - 160)}px`;
        menuEl.style.top = `${Math.min(e.clientY, window.innerHeight - 90)}px`;
        document.body.appendChild(menuEl);
        this._albumMenuEl = menuEl;
        menuEl.addEventListener('click', async (ev) => {
            const act = ev.target.dataset.act;
            this._closeAlbumMenu();
            if (act === 'rebuild') {
                this.rebuildFolder(path);
                return;
            }
            if (act === 'forget-empty') {
                try {
                    const result = await Bridge.call('delete_folder', path);
                    if (result && result.success) {
                        Toast.success('空相册已从视图移除');
                        await this.loadAlbums();
                    } else {
                        Toast.error((result && result.error) || '操作失败');
                    }
                } catch (err) {
                    Toast.error('操作失败');
                }
                return;
            }
            try {
                const result = await Bridge.call('set_album_config', path, act);
                if (result && result.success) {
                    this.albumConfig = result.config;
                    Toast.success(act === 'collapse' ? '子相册已收纳' : act === 'expand' ? '子相册已展开' : act === 'promote' ? '已提升到全部相册' : '已收回父相册');
                    this.showAlbums();
                }
            } catch (err) {
                Toast.error('操作失败');
            }
        });
    },

    _closeAlbumMenu() {
        if (this._albumMenuEl) {
            this._albumMenuEl.remove();
            this._albumMenuEl = null;
        }
    },

    _updateStats() {
        const visible = this._filterVisibleAlbums(this.albums);
        // 张数取**合成根**（`albums.py` 里 path 为 '' 的那个节点）的递归总数：
        // 把可见相册的 direct_count 相加只算到"直接摊在顶层目录里的图"，而把
        // image_count 相加又会在嵌套目录上重复计入（父的 image_count 已含子）。
        // 实测同一棵树（根 1 张 + A 1 张 + A/sub 2 张 + B 1 张，真值 5）：
        // direct 相加 = 4，image_count 相加 = 6，合成根 = 5。
        const root = (this.albums || []).find(a => a.path === '');
        const total = root
            ? (root.image_count || 0)
            : visible.reduce((sum, a) => sum + (a.direct_count || 0), 0);
        this._statusText = `${visible.length} 个相册 · ${total} 张图片`;
        this._statusState = 'ok';
        // 状态栏由壳按 `_pushChrome()` 上报的数据渲染。
    },

    // ===== 图片文件夹（多根目录）=====
    // 列表本身（渲染 / 增删 / 去重 / 目录选择器）是 Shell 共享组件
    // window.FolderPicker（shell/frontend/public/shell/folder-picker.js），
    // 插件只保留「保存时把列表写回 root_dir / extra_roots」这一件事。

    _resetRootsList() {
        const box = document.getElementById('setting-roots');
        if (!box) return;
        const picker = window.FolderPicker.createList({
            paths: [],
            placeholder: String.raw`输入目录绝对路径，如 D:\图库`,
            emptyText: '未添加任何目录，将使用默认数据目录（./data）',
        });
        box.replaceChildren(picker.element);
        this.rootsPicker = picker;
    },

    /** 列表里的全部路径（唯一真源是共享组件的 paths 数组）。 */
    _rootPaths() {
        return this.rootsPicker ? this.rootsPicker.getPaths() : [];
    },


    // ============================================================
    // 新建相册
    // ============================================================

    openNewAlbumModal() {
        document.getElementById('iv-new-album-name').value = '';
        document.getElementById('new-album-modal').classList.add('active');
        setTimeout(() => document.getElementById('iv-new-album-name').focus(), 40);
    },

    closeNewAlbumModal() {
        document.getElementById('new-album-modal').classList.remove('active');
    },

    async createAlbum() {
        const name = document.getElementById('iv-new-album-name').value.trim();
        if (!name) {
            Toast.warning('请输入相册名称');
            return;
        }
        try {
            const result = await Bridge.call('create_folder', name);
            if (result.success) {
                this.closeNewAlbumModal();
                Toast.success(`相册「${name}」已创建`);
                await this.loadAlbums();
            } else {
                Toast.error(result.error || '创建失败');
            }
        } catch (e) {
            Toast.error('创建相册失败');
        }
    },
});
