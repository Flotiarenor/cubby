// ===== LRC 歌词解析（支持同一行多时间标签） =====
class LyricsParser {
    static parse(lrcText) {
        if (!lrcText || !lrcText.trim()) return [];

        const result = [];
        for (const rawLine of lrcText.split(/\r?\n/)) {
            const tags = [];
            const re = /\[(\d{1,3}):(\d{2})(?:\.(\d{1,3}))?\]/g;
            let match;
            let lastIndex = 0;

            while ((match = re.exec(rawLine)) !== null) {
                const minutes = parseInt(match[1], 10);
                const seconds = parseInt(match[2], 10);
                const frac = match[3] ? parseInt(match[3].padEnd(3, '0'), 10) / 1000 : 0;
                tags.push(minutes * 60 + seconds + frac);
                lastIndex = match.index + match[0].length;
            }

            if (!tags.length) continue;
            const text = rawLine.slice(lastIndex).trim();
            if (!text) continue;

            for (const time of tags) {
                result.push({ time, text });
            }
        }

        result.sort((a, b) => a.time - b.time);
        return result;
    }
}

// ===== 音乐全屏沉浸页（左黑胶/封面 + 右标题歌词 + 底部通栏播控） =====
class MediaLyrics {
    constructor(app) {
        this.app = app;
        this._lines = [];
        this._currentIndex = -1;
        this._visible = false;
        this._suspended = false;
        this._userScrolling = false;
        this._scrollTimer = null;
        this._raf = null;
        this._loadSeq = 0;
        this._visualMode = this._readVisualMode();

        this._page = document.getElementById('lyrics-page');
        this._bg = document.getElementById('lyrics-page-bg');
        this._aurora = document.getElementById('lyrics-page-aurora');
        this._viz = document.getElementById('lyrics-viz-canvas');
        this._content = document.getElementById('lyrics-page-content');
        this._title = document.getElementById('lyrics-page-title');
        this._meta = document.getElementById('lyrics-page-meta');
        this._centerTitle = document.getElementById('lyrics-center-title');
        this._centerSub = document.getElementById('lyrics-center-sub');
        this._dockTitle = document.getElementById('lyrics-dock-title');
        this._dockArtist = document.getElementById('lyrics-dock-artist');
        this._qualityBadge = document.getElementById('lyrics-quality-badge');
        this._disc = document.getElementById('lyrics-disc');
        this._cover = document.getElementById('lyrics-cover');
        this._coverImg = document.getElementById('lyrics-cover-img');
        this._progressBar = document.getElementById('lyrics-progress-bar');
        this._timeCur = document.getElementById('lyrics-time-current');
        this._timeDur = document.getElementById('lyrics-time-duration');

        this._applyVisualMode();
        this._bindInteractions();
    }

    get settings() {
        return this.app.settings || {};
    }

    get mediaElement() {
        return this.app.core ? this.app.core.mediaElement : null;
    }

    get lines() {
        return this._lines;
    }

    get currentIndex() {
        return this._currentIndex;
    }

    _readVisualMode() {
        try {
            return localStorage.getItem('cubbyMediaLyricsVisual') === 'cover' ? 'cover' : 'vinyl';
        } catch (e) {
            return 'vinyl';
        }
    }

    _applyVisualMode() {
        if (this._page) this._page.dataset.visual = this._visualMode;
        const label = document.getElementById('lyrics-style-label');
        if (label) label.textContent = this._visualMode === 'vinyl' ? '黑胶' : '封面';
    }

    toggleVisualMode() {
        this._visualMode = this._visualMode === 'vinyl' ? 'cover' : 'vinyl';
        try {
            localStorage.setItem('cubbyMediaLyricsVisual', this._visualMode);
        } catch (e) { }
        this._applyVisualMode();
    }

    // ===== 样式 =====
    applyStyleVars() {
        if (!this._page) return;
        const s = this.settings;
        const fc = s.lyrics_font_color || '#ffffff';
        this._page.style.setProperty('--lyrics-font-color', fc + '52');
        this._page.style.setProperty('--lyrics-font-color-hover', fc + 'a6');
        this._page.style.setProperty('--lyrics-font-color-active', fc);
        this._page.style.setProperty('--lyrics-glow-color', fc + '66');
        this._page.style.setProperty('--lyrics-blur', `${s.lyrics_bg_blur ?? 56}px`);
        this._page.style.setProperty('--lyrics-brightness', String(s.lyrics_bg_brightness ?? 0.34));
    }

    applyBg(item) {
        if (!this._bg) return;
        const s = this.settings;
        if (item && item.cover_path) {
            this._bg.style.background = `url("${MPUtils.coverUrl(item)}") center / cover no-repeat`;
        } else {
            this._bg.style.background = s.lyrics_bg_color || 'linear-gradient(145deg, #101420, #191d30)';
        }
    }

    syncTrack(item) {
        const title = (item && item.title) || '未在播放';
        const artist = (item && item.artist) || '';
        const album = (item && item.album) || '';
        const metaParts = [];
        if (album) metaParts.push(`专辑：${album}`);
        if (artist) metaParts.push(`歌手：${artist}`);
        const metaText = metaParts.join('　·　');

        if (this._title) this._title.textContent = title;
        if (this._meta) this._meta.textContent = metaText;
        if (this._centerTitle) this._centerTitle.textContent = title;
        if (this._centerSub) this._centerSub.textContent = metaText || '纯音乐';
        if (this._dockTitle) this._dockTitle.textContent = title;
        if (this._dockArtist) this._dockArtist.textContent = artist || album || '';

        if (this._qualityBadge) {
            const ext = (item && item.ext ? String(item.ext).replace(/^\./, '').toUpperCase() : '');
            if (ext) {
                this._qualityBadge.textContent = ext;
                this._qualityBadge.classList.remove('hidden');
            } else {
                this._qualityBadge.textContent = '';
                this._qualityBadge.classList.add('hidden');
            }
        }

        if (this._cover && this._coverImg) {
            const url = item ? MPUtils.coverUrl(item) : '';
            if (url) {
                this._coverImg.src = url;
                this._coverImg.style.display = '';
                this._cover.classList.remove('no-cover');
                this._coverImg.onerror = () => {
                    this._coverImg.removeAttribute('src');
                    this._coverImg.style.display = 'none';
                    this._cover.classList.add('no-cover');
                };
            } else {
                this._coverImg.removeAttribute('src');
                this._coverImg.style.display = 'none';
                this._cover.classList.add('no-cover');
            }
        }
    }

    syncPlaybackState() {
        const playing = !!this.app._playing;
        if (this._page) this._page.classList.toggle('is-playing', playing);
        if (this._disc) {
            this._disc.classList.toggle('spinning', playing);
            this._disc.classList.toggle('paused', !playing);
        }

        const playBtn = document.getElementById('btn-lyrics-play');
        if (playBtn) {
            playBtn.innerHTML = MPUtils.icon(playing ? 'icon:pause' : 'icon:play');
            playBtn.title = playing ? '暂停' : '播放';
        }

        const modeBtn = document.getElementById('btn-lyrics-mode');
        if (modeBtn && this.app.core) {
            const icons = ['icon:repeat', 'icon:shuffle', 'icon:repeat-1'];
            const titles = ['顺序播放', '随机播放', '单曲循环'];
            modeBtn.innerHTML = MPUtils.icon(icons[this.app.core.playMode] || 'icon:repeat');
            modeBtn.title = titles[this.app.core.playMode] || '顺序播放';
        }

        const favBtn = document.getElementById('btn-lyrics-fav');
        const mainFav = document.getElementById('btn-toggle-fav');
        if (favBtn && mainFav) {
            const liked = mainFav.classList.contains('fav-active');
            favBtn.classList.toggle('fav-active', liked);
            favBtn.title = liked ? '取消喜欢' : '喜欢';
        }

        const volBar = document.getElementById('lyrics-volume-bar');
        const volIcon = document.getElementById('btn-lyrics-volume-icon');
        if (volBar && this.app.core) {
            const muted = !!(this.app.core._muted || this.app.core.volume === 0);
            const v = muted ? 0 : this.app.core.volume;
            volBar.value = v;
            MPUtils.setRangePercent(volBar, v * 100);
            if (volIcon) {
                volIcon.innerHTML = MPUtils.icon(
                    muted ? 'icon:volume-x' : (v < 0.5 ? 'icon:volume-1' : 'icon:volume-2')
                );
                volIcon.title = muted ? '取消静音' : '静音';
                volIcon.setAttribute('aria-label', muted ? '取消静音' : '静音');
            }
        }
        if (typeof this.app.updateSpeedUI === 'function') {
            this.app.updateSpeedUI();
        }
    }

    // ===== 数据 =====
    async loadForItem(item) {
        const seq = ++this._loadSeq;
        this._lines = [];
        this._currentIndex = -1;
        if (!item) {
            this.app.updateStageLyrics(-1);
            return;
        }
        try {
            let lrcText = '';
            if (item.ncm_encrypted_id) {
                const data = await Bridge.callPlugin('netease-music', 'get_lyric', item.ncm_encrypted_id);
                if (seq !== this._loadSeq) return;
                if (data && data.success && data.data) {
                    lrcText = data.data.lyric || data.data.txtLyric || '';
                }
            } else {
                const result = await Bridge.call('media_get_lyrics', item.id);
                if (seq !== this._loadSeq) return;
                if (result && result.lyrics) {
                    lrcText = result.lyrics;
                }
            }
            if (seq !== this._loadSeq) return;
            this._lines = LyricsParser.parse(lrcText);
        } catch (e) {
            if (seq !== this._loadSeq) return;
            this._lines = [];
        }
        if (this._visible) this._render();
        this.app.updateStageLyrics(this._currentIndex);
    }

    // ===== 播放更新 =====
    update(currentTime) {
        if (this._visible) this._syncProgressBar(currentTime);
        if (!this._lines.length) {
            this.app.updateStageLyrics(-1);
            return;
        }
        const idx = this._findLineIndex(currentTime);
        if (idx !== this._currentIndex) {
            this._currentIndex = idx;
            if (this._visible) this._highlightLine(idx);
            this.app.updateStageLyrics(idx);
        }
    }

    _findLineIndex(time) {
        let low = 0;
        let high = this._lines.length - 1;
        while (low <= high) {
            const mid = (low + high) >> 1;
            if (this._lines[mid].time <= time) low = mid + 1;
            else high = mid - 1;
        }
        return Math.max(0, high);
    }

    _syncProgressBar(currentTime) {
        if (!this._progressBar) return;
        const el = this.mediaElement;
        if (!el || !el.duration || !isFinite(el.duration)) return;
        this._progressBar.max = el.duration;
        this._progressBar.value = currentTime;
        MPUtils.setRangePercent(this._progressBar, (currentTime / el.duration) * 100);
        if (this._timeCur) this._timeCur.textContent = MPUtils.formatTime(currentTime);
        if (this._timeDur) this._timeDur.textContent = MPUtils.formatTime(el.duration);
    }

    // ===== 渲染 =====
    _render() {
        if (!this._content) return;
        const s = this.settings;
        const hasLyrics = this._lines.length > 0;
        if (this._page) this._page.classList.toggle('no-lyrics', !hasLyrics);

        if (!hasLyrics) {
            this._content.innerHTML = '<div class="mp-lyrics-empty">暂无歌词<br>可在同目录放置同名 .lrc 文件</div>';
            return;
        }

        const baseSize = Math.max(16, s.lyrics_font_size || 18);
        const lineHeight = s.lyrics_line_height || 1.65;
        const align = s.lyrics_align === 'center' ? 'text-align:center;' : 'text-align:left;';

        this._content.innerHTML = this._lines.map((line, i) => `
            <div class="mp-lyric-line" data-lyric-idx="${i}" data-lyric-time="${line.time}"
                 style="font-size:${baseSize}px;line-height:${lineHeight};${align}">${MPUtils.escapeHtml(line.text)}</div>
        `).join('');
        this._currentIndex = -1;
    }

    _bindInteractions() {
        if (!this._content) return;

        this._content.addEventListener('click', (e) => {
            const line = e.target.closest('.mp-lyric-line');
            if (!line) return;
            const time = parseFloat(line.dataset.lyricTime);
            if (isNaN(time) || !this.mediaElement) return;
            this.mediaElement.currentTime = time;
            this.mediaElement.play().catch(() => { });
        });

        const onScroll = () => {
            this._userScrolling = true;
            clearTimeout(this._scrollTimer);
            this._scrollTimer = setTimeout(() => { this._userScrolling = false; }, 2600);
        };
        this._content.addEventListener('scroll', onScroll, { passive: true });
        this._content.addEventListener('touchstart', onScroll, { passive: true });
    }

    _highlightLine(idx) {
        if (!this._content) return;
        const s = this.settings;
        const baseSize = Math.max(16, s.lyrics_font_size || 18);
        const activeSize = Math.max(baseSize + 4, s.lyrics_active_size || 24);

        const prev = this._content.querySelector('.mp-lyric-line.active');
        if (prev) {
            prev.classList.remove('active', 'glow');
            prev.style.fontSize = `${baseSize}px`;
        }

        const current = this._content.querySelector(`[data-lyric-idx="${idx}"]`);
        if (!current) return;

        current.classList.add('active');
        if (s.lyrics_glow !== false) current.classList.add('glow');
        current.style.fontSize = `${activeSize}px`;

        if (!this._userScrolling) {
            const target = current.offsetTop - this._content.offsetHeight * 0.36;
            this._content.scrollTo({ top: Math.max(0, target), behavior: 'smooth' });
        }
    }

    // ===== 底部克制频谱可视化 =====
    _startViz() {
        this._stopViz();
        const draw = () => {
            this._raf = requestAnimationFrame(draw);
            this._drawViz();
        };
        this._raf = requestAnimationFrame(draw);
    }

    _stopViz() {
        if (this._raf) {
            cancelAnimationFrame(this._raf);
            this._raf = null;
        }
        if (this._viz) {
            const ctx = this._viz.getContext('2d');
            if (ctx) ctx.clearRect(0, 0, this._viz.width, this._viz.height);
        }
    }

    _drawViz() {
        const canvas = this._viz;
        if (!canvas || !this._visible) return;
        const analyser = this.app.core.getAnalyser();
        if (!analyser) return;

        const width = canvas.width = canvas.offsetWidth || canvas.clientWidth || 800;
        const height = canvas.height = canvas.offsetHeight || canvas.clientHeight || 600;
        if (!width || !height) return;

        const ctx = canvas.getContext('2d');
        const data = new Uint8Array(analyser.frequencyBinCount);
        analyser.getByteFrequencyData(data);

        ctx.clearRect(0, 0, width, height);
        const bars = 64;
        const step = Math.floor(data.length / bars);
        const baseY = height - 86;
        for (let i = 0; i < bars; i++) {
            let value = 0;
            for (let j = 0; j < step; j++) {
                value = Math.max(value, data[i * step + j]);
            }
            const norm = value / 255;
            const barHeight = Math.max(2, norm * height * 0.16);
            const x = (i + 0.5) * (width / bars);
            ctx.fillStyle = `rgba(255, 255, 255, ${0.06 + norm * 0.16})`;
            const barW = Math.max(2, width / bars - 6);
            ctx.beginPath();
            ctx.roundRect(x - barW / 2, baseY - barHeight, barW, barHeight, barW / 2);
            ctx.fill();
        }
    }

    // ===== 显隐 =====
    show(item, titleText) {
        this._visible = true;
        this._userScrolling = false;
        this.applyStyleVars();
        this.applyBg(item);
        this.syncTrack(item || (titleText ? { title: titleText } : null));
        this.syncPlaybackState();
        this._render();
        this._page.classList.add('active');
        if (!this._suspended
            && this.app.core && this.app.core._audioCtx && this.app.core._audioCtx.state === 'running') {
            this._startViz();
        }
        this.update(this.mediaElement ? this.mediaElement.currentTime || 0 : 0);
    }

    hide() {
        this._visible = false;
        clearTimeout(this._scrollTimer);
        this._page.classList.remove('active');
        this._stopViz();
        this.app.updateStageLyrics(this._currentIndex);
    }

    toggle(item, titleText) {
        if (this._visible) this.hide();
        else this.show(item, titleText);
    }

    isVisible() {
        return this._visible;
    }

    suspend() {
        this._suspended = true;
        this._stopViz();
    }

    resume() {
        this._suspended = false;
        if (this._visible
            && this.app.core && this.app.core._audioCtx && this.app.core._audioCtx.state === 'running') {
            this._startViz();
        }
    }
}
