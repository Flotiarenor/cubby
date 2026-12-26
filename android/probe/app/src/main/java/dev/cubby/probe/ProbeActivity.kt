package dev.cubby.probe

import android.content.ActivityNotFoundException
import android.content.Context
import android.content.Intent
import android.content.res.ColorStateList
import android.graphics.Color
import android.net.Uri
import android.os.Bundle
import android.util.Log
import android.util.TypedValue
import android.view.Gravity
import android.view.View
import android.view.ViewGroup
import android.webkit.ConsoleMessage
import android.webkit.CookieManager
import android.webkit.RenderProcessGoneDetail
import android.webkit.ValueCallback
import android.webkit.WebChromeClient
import android.webkit.WebResourceError
import android.webkit.WebResourceRequest
import android.webkit.WebSettings
import android.webkit.WebView
import android.webkit.WebViewClient
import android.widget.Button
import android.widget.FrameLayout
import android.widget.LinearLayout
import android.widget.PopupMenu
import android.widget.TextView
import androidx.activity.OnBackPressedCallback
import androidx.appcompat.app.AppCompatActivity
import androidx.appcompat.widget.AppCompatTextView
import androidx.core.content.ContextCompat
import androidx.core.graphics.Insets
import androidx.core.view.GravityCompat
import androidx.core.view.ViewCompat
import androidx.core.view.WindowCompat
import androidx.core.view.WindowInsetsCompat
import androidx.core.view.WindowInsetsControllerCompat
import androidx.drawerlayout.widget.DrawerLayout
import androidx.webkit.WebMessageCompat
import androidx.webkit.WebViewCompat
import androidx.webkit.WebViewFeature
import com.google.android.material.appbar.MaterialToolbar
import com.google.android.material.navigation.NavigationView
import com.google.android.material.tabs.TabLayout
import com.chaquo.python.Python
import com.chaquo.python.android.AndroidPlatform
import org.json.JSONObject
import java.util.Locale

/**
 * Debug host for the Android shell experiment. Vue remains the state owner;
 * this activity renders the standardized app/plugin chrome natively and keeps
 * only the plugin content area in WebView.
 */
class ProbeActivity : AppCompatActivity() {
    private lateinit var drawerLayout: DrawerLayout
    private lateinit var toolbar: MaterialToolbar
    private lateinit var tabLayout: TabLayout
    private lateinit var navigationView: NavigationView
    private lateinit var webView: WebView
    private lateinit var errorPanel: View
    private lateinit var errorText: TextView

    private var pendingFileChooser: ValueCallback<Array<Uri>>? = null
    private var morePopup: PopupMenu? = null
    private var startUrl: String = DEFAULT_EMBEDDED_URL
    private var allowedOrigin: String = DEFAULT_EMBEDDED_ORIGIN
    private var drawerInitialized = false
    private var updatingTabs = false
    private var awaitingBack = false
    private var shellState = NativeState.empty()

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        if (intent.getStringExtra("screen") == "storage") {
            showStorageProbe()
            return
        }
        val explicitUrl = intent.getStringExtra("url")?.takeIf { it.isNotBlank() }
        val backendMode = intent.getStringExtra("backend")?.takeIf { it.isNotBlank() }
            ?: if (explicitUrl == null) "embedded" else "hello"
        startUrl = explicitUrl ?: if (backendMode == "embedded") DEFAULT_EMBEDDED_URL else DEFAULT_REMOTE_URL
        if (!isLoopback(Uri.parse(startUrl))) {
            showFatalScreen("只允许回环地址", "探测宿主只加载 http://127.0.0.1:<端口>/")
            return
        }
        allowedOrigin = originOf(Uri.parse(startUrl))
        buildShell()
        registerBack()
        val embedded = backendMode == "embedded"
        startEmbeddedPythonProbe(embedded)
        if (!embedded) loadStartUrl()
    }

    private fun startEmbeddedPythonProbe(embedded: Boolean) {
        Thread({
            try {
                if (!Python.isStarted()) {
                    Python.start(AndroidPlatform(applicationContext))
                }
                val module = Python.getInstance().getModule("cubby_bootstrap")
                val environment = module.callAttr("environment").toString()
                Log.i(TAG, "embedded Python environment: $environment")
                if (embedded) {
                    val workspace = intent.getStringExtra("workspace")
                        ?.takeIf { it.isNotBlank() } ?: DEFAULT_WORKSPACE
                    val port = Uri.parse(startUrl).port
                    val home = java.io.File(filesDir, "cubby-home").absolutePath
                    val imageLibrary = java.io.File(applicationInfo.nativeLibraryDir, "libcubby_image.so").absolutePath
                    val result = module.callAttr("start_backend", workspace, home, port, imageLibrary).toString()
                    Log.i(TAG, "embedded backend: $result")
                    val status = JSONObject(result)
                    if (status.optString("state") == "ready") {
                        Log.i(TAG, "embedded image runtime: ${module.callAttr("image_status")}")
                        val sample = intent.getStringExtra("imageSample")
                            ?: "/sdcard/Documents/CubbyProbe/sample.jpg"
                        Log.i(TAG, "embedded image probe: ${module.callAttr("image_probe", sample)}")
                        runOnUiThread { if (!isFinishing) loadStartUrl() }
                    } else {
                        val detail = status.optString("error").take(1600)
                        runOnUiThread { showError("Android 后端启动失败", detail) }
                    }
                } else {
                    val url = module.callAttr("start_hello", 18082).toString()
                    Log.i(TAG, "embedded Python hello server: $url")
                }
            } catch (error: Throwable) {
                Log.e(TAG, "embedded Python failed", error)
                if (embedded) {
                    val detail = error.stackTraceToString().take(1600)
                    runOnUiThread { showError("Android 后端启动失败", detail) }
                }
            }
        }, "cubby-python-bootstrap").start()
    }

    @Suppress("DEPRECATION")
    private fun showStorageProbe() {
        val root = FrameLayout(this).apply { setBackgroundColor(0xFFF7F7F7.toInt()) }
        applyInsets(root, Color.rgb(247, 247, 247), lightSystemBars = true)
        root.addView(
            StorageProbeScreen(this),
            FrameLayout.LayoutParams(MATCH, MATCH),
        )
        setContentView(root)
    }

    private fun buildShell() {
        val outer = FrameLayout(this).apply {
            setBackgroundColor(Color.rgb(18, 24, 33))
        }
        applyInsets(outer, Color.rgb(18, 24, 33), lightSystemBars = false)
        drawerLayout = DrawerLayout(this).apply {
            setBackgroundColor(Color.rgb(18, 24, 33))
            setScrimColor(0x99000000.toInt())
            setDrawerElevation(dp(8).toFloat())
        }

        val content = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setBackgroundColor(Color.rgb(18, 24, 33))
            isMotionEventSplittingEnabled = false
        }
        toolbar = createToolbar()
        content.addView(toolbar, LinearLayout.LayoutParams(MATCH, dp(52)))

        val frame = FrameLayout(this)
        webView = WebView(this).apply { setBackgroundColor(Color.rgb(18, 24, 33)) }
        frame.addView(webView, FrameLayout.LayoutParams(MATCH, MATCH))
        errorPanel = createErrorPanel()
        errorPanel.visibility = View.GONE
        frame.addView(errorPanel, FrameLayout.LayoutParams(MATCH, MATCH))
        content.addView(frame, LinearLayout.LayoutParams(MATCH, 0, 1f))

        tabLayout = TabLayout(this).apply {
            tabMode = TabLayout.MODE_SCROLLABLE
            tabGravity = TabLayout.GRAVITY_START
            setInlineLabel(true)
            setSelectedTabIndicatorColor(Color.rgb(59, 130, 246))
            setTabTextColors(Color.rgb(174, 185, 200), Color.WHITE)
            setBackgroundColor(Color.rgb(20, 28, 39))
            visibility = View.GONE
            addOnTabSelectedListener(object : TabLayout.OnTabSelectedListener {
                override fun onTabSelected(tab: TabLayout.Tab) {
                    if (updatingTabs) return
                    val viewId = tab.tag as? String ?: return
                    val plugin = shellState.activePlugin ?: return
                    sendIntent(
                        JSONObject()
                            .put("intent", "selectView")
                            .put("plugin", plugin)
                            .put("view", viewId),
                    )
                }

                override fun onTabUnselected(tab: TabLayout.Tab) = Unit

                override fun onTabReselected(tab: TabLayout.Tab) {
                    if (updatingTabs) return
                    onTabSelected(tab)
                }
            })
        }
        content.addView(tabLayout, LinearLayout.LayoutParams(MATCH, dp(44)))

        navigationView = NavigationView(this).apply {
            setBackgroundColor(Color.rgb(30, 42, 58))
            setItemTextColor(ContextCompat.getColorStateList(this@ProbeActivity, R.color.nav_item_color))
            setItemIconTintList(ContextCompat.getColorStateList(this@ProbeActivity, R.color.nav_item_color))
            setItemBackgroundResource(R.drawable.nav_item_background)
            setPadding(0, 0, 0, dp(12))
        }
        navigationView.addHeaderView(
            AppCompatTextView(this).apply {
                text = "格子铺"
                setTextColor(Color.WHITE)
                setTextSize(TypedValue.COMPLEX_UNIT_SP, 21f)
                setTypeface(typeface, android.graphics.Typeface.BOLD)
                setPadding(dp(24), dp(24), dp(24), dp(18))
            },
        )
        navigationView.setNavigationItemSelectedListener { item ->
            val app = shellState.apps.getOrNull(item.itemId - APP_MENU_BASE)
            Log.i(TAG, "drawer item id=${item.itemId} title=${item.title} mapped=${app?.name}")
            when {
                app != null -> {
                    sendIntent(JSONObject().put("intent", "selectRoute").put("route", app.route))
                    drawerLayout.closeDrawers()
                    true
                }
                item.itemId == MENU_GLOBAL_SETTINGS -> {
                    sendIntent(JSONObject().put("intent", "selectRoute").put("route", "/settings"))
                    drawerLayout.closeDrawers()
                    true
                }
                else -> false
            }
        }

        drawerLayout.addView(content, DrawerLayout.LayoutParams(MATCH, MATCH))
        drawerLayout.addView(
            navigationView,
            DrawerLayout.LayoutParams(dp(288), MATCH, GravityCompat.START),
        )
        outer.addView(drawerLayout, FrameLayout.LayoutParams(MATCH, MATCH))
        setContentView(outer)
        configureWebView(webView)
    }

    private fun createToolbar(): MaterialToolbar = MaterialToolbar(this).apply {
        setBackgroundColor(Color.rgb(24, 33, 46))
        elevation = dp(2).toFloat()
        setTitleTextColor(Color.WHITE)
        setSubtitleTextColor(Color.rgb(174, 185, 200))
        title = "格子铺"
        setTitleTextAppearance(context, R.style.CubbyToolbarTitle)
        setSubtitleTextAppearance(context, R.style.CubbyToolbarSubtitle)
        setNavigationIcon(R.drawable.ic_menu)
        navigationIcon?.setTint(Color.WHITE)
        setOnMenuItemClickListener { item ->
            when (item.itemId) {
                MENU_SETTINGS -> {
                    val plugin = shellState.activePlugin ?: return@setOnMenuItemClickListener true
                    sendIntent(
                        JSONObject()
                            .put("intent", "runAction")
                            .put("plugin", plugin)
                            .put("action", "settings"),
                    )
                    true
                }
                MENU_MORE -> {
                    showMoreMenu()
                    true
                }
                else -> false
            }
        }
        setNavigationOnClickListener { drawerLayout.openDrawer(GravityCompat.START) }
    }

    private fun applyInsets(root: View, background: Int, lightSystemBars: Boolean) {
        WindowCompat.setDecorFitsSystemWindows(window, false)
        window.statusBarColor = Color.TRANSPARENT
        window.navigationBarColor = Color.TRANSPARENT
        WindowInsetsControllerCompat(window, window.decorView).apply {
            isAppearanceLightStatusBars = lightSystemBars
            isAppearanceLightNavigationBars = lightSystemBars
        }
        root.setBackgroundColor(background)
        ViewCompat.setOnApplyWindowInsetsListener(root) { view, insets ->
            val bars: Insets = insets.getInsets(
                WindowInsetsCompat.Type.systemBars() or WindowInsetsCompat.Type.ime(),
            )
            view.setPadding(bars.left, bars.top, bars.right, bars.bottom)
            insets
        }
        ViewCompat.requestApplyInsets(root)
    }

    private fun configureWebView(view: WebView) {
        WebView.setWebContentsDebuggingEnabled(true)
        view.settings.apply {
            javaScriptEnabled = true
            domStorageEnabled = true
            allowFileAccess = false
            allowContentAccess = true
            mixedContentMode = WebSettings.MIXED_CONTENT_NEVER_ALLOW
            mediaPlaybackRequiresUserGesture = true
            javaScriptCanOpenWindowsAutomatically = false
            setSupportMultipleWindows(false)
            // 页面整体不参与 WebView 的视觉视口缩放；图片放大由灯箱自己处理手势，
            // 否则二指手势会把相册网格、原生缩放补偿一起放大。
            setSupportZoom(false)
            setBuiltInZoomControls(false)
            setDisplayZoomControls(false)
            setUseWideViewPort(true)
            setLoadWithOverviewMode(false)
        }
        CookieManager.getInstance().apply {
            setAcceptCookie(true)
            setAcceptThirdPartyCookies(view, false)
        }
        if (!WebViewFeature.isFeatureSupported(WebViewFeature.WEB_MESSAGE_LISTENER)
            || !WebViewFeature.isFeatureSupported(WebViewFeature.DOCUMENT_START_SCRIPT)
        ) {
            showError("WebView 版本过旧", "当前系统 WebView 不支持原生壳消息通道，请先更新 Android System WebView。")
            return
        }
        val inverse = String.format(Locale.US, "%.8f", 1.0 / CONTENT_SCALE)
        val scale = String.format(Locale.US, "%.2f", CONTENT_SCALE)
        val bootstrap = "window.__CUBBY_NATIVE_SHELL__=true;" +
            "(()=>{const d=document.documentElement;if(!d)return;" +
            "d.style.zoom='$scale';d.style.setProperty('--native-content-inverse','$inverse');})();"
        WebViewCompat.addDocumentStartJavaScript(
            view,
            bootstrap,
            setOf(allowedOrigin),
        )
        WebViewCompat.addWebMessageListener(
            view,
            NATIVE_OBJECT,
            setOf(allowedOrigin),
            object : WebViewCompat.WebMessageListener {
                override fun onPostMessage(
                    webView: WebView,
                    message: WebMessageCompat,
                    sourceOrigin: Uri,
                    isMainFrame: Boolean,
                    replyProxy: androidx.webkit.JavaScriptReplyProxy,
                ) {
                    if (isMainFrame) receiveFromWeb(message.data)
                }
            },
        )

        view.webViewClient = object : WebViewClient() {
            override fun shouldOverrideUrlLoading(
                host: WebView?,
                request: WebResourceRequest?,
            ): Boolean {
                val uri = request?.url ?: return true
                if (isLoopback(uri)) return false
                if (request.isForMainFrame) openExternal(uri)
                return true
            }

            override fun onPageFinished(host: WebView?, url: String?) {
                Log.i(TAG, "page finished: ${url?.let { sanitized(Uri.parse(it)) }}")
                applyContentScale()
            }

            override fun onReceivedError(
                host: WebView?,
                request: WebResourceRequest?,
                error: WebResourceError?,
            ) {
                if (request?.isForMainFrame == true) {
                    showError(
                        "页面加载失败",
                        "${error?.description}（错误码 ${error?.errorCode}）",
                    )
                }
            }

            override fun onRenderProcessGone(
                host: WebView?,
                detail: RenderProcessGoneDetail?,
            ): Boolean {
                showError(
                    "WebView 渲染进程退出",
                    if (detail?.didCrash() == true) "渲染进程崩溃" else "渲染进程被系统回收",
                )
                return true
            }
        }
        view.webChromeClient = object : WebChromeClient() {
            override fun onConsoleMessage(message: ConsoleMessage?): Boolean {
                message?.let {
                    val text = it.message().let { raw -> if (raw.length > 500) raw.take(500) + "…" else raw }
                    Log.i("$TAG/Web", "${it.messageLevel()} ${it.sourceId()}:${it.lineNumber()} $text")
                }
                return true
            }

            override fun onShowFileChooser(
                host: WebView?,
                callback: ValueCallback<Array<Uri>>?,
                params: FileChooserParams?,
            ): Boolean {
                if (callback == null || params == null) return false
                pendingFileChooser?.onReceiveValue(null)
                pendingFileChooser = callback
                return try {
                    val chooser = params.createIntent().apply {
                        if (params.mode == FileChooserParams.MODE_OPEN_MULTIPLE) {
                            putExtra(Intent.EXTRA_ALLOW_MULTIPLE, true)
                        }
                    }
                    @Suppress("DEPRECATION")
                    startActivityForResult(chooser, FILE_CHOOSER_REQUEST)
                    true
                } catch (error: RuntimeException) {
                    pendingFileChooser = null
                    callback.onReceiveValue(null)
                    false
                }
            }
        }
    }

    private fun receiveFromWeb(raw: String?) {
        if (raw.isNullOrBlank()) return
        try {
            val message = JSONObject(raw)
            if (message.optString("type") == "backResult") {
                val handled = message.optBoolean("handled")
                val wasAwaiting = awaitingBack
                awaitingBack = false
                if (wasAwaiting && !handled) finishAfterTransition()
                return
            }
            if (message.optString("type") != "state") return
            val state = parseState(message.getJSONObject("state"))
            shellState = state
            renderShell(state)
        } catch (error: Exception) {
            Log.w(TAG, "bad native-shell state", error)
        }
    }

    private fun parseState(json: JSONObject): NativeState {
        val apps = mutableListOf<AppEntry>()
        val appArray = json.optJSONArray("apps") ?: org.json.JSONArray()
        for (i in 0 until appArray.length()) {
            val item = appArray.getJSONObject(i)
            apps += AppEntry(
                name = item.optString("name"),
                label = item.optString("label"),
                icon = item.optString("icon"),
                route = item.optString("route"),
                active = item.optBoolean("active"),
            )
        }
        val nav = mutableListOf<NavGroup>()
        val navArray = json.optJSONArray("nav") ?: org.json.JSONArray()
        for (i in 0 until navArray.length()) {
            val group = navArray.getJSONObject(i)
            val items = mutableListOf<NavEntry>()
            val itemArray = group.optJSONArray("items") ?: org.json.JSONArray()
            for (j in 0 until itemArray.length()) {
                val item = itemArray.getJSONObject(j)
                items += NavEntry(
                    id = item.optString("id"),
                    label = item.optString("label"),
                    icon = item.optString("icon"),
                    badge = item.optString("badge").takeIf { it.isNotBlank() },
                )
            }
            nav += NavGroup(section = group.optString("section"), items = items)
        }
        val actions = mutableListOf<ActionEntry>()
        val actionArray = json.optJSONArray("actions") ?: org.json.JSONArray()
        for (i in 0 until actionArray.length()) {
            val action = actionArray.getJSONObject(i)
            actions += ActionEntry(
                id = action.optString("id"),
                label = action.optString("label"),
                disabled = action.optBoolean("disabled"),
            )
        }
        val startup = json.optJSONObject("startup") ?: JSONObject()
        return NativeState(
            ready = json.optBoolean("ready"),
            screen = json.optString("screen", "loading"),
            activePlugin = if (json.isNull("activePlugin")) null else json.optString("activePlugin"),
            title = json.optString("title", "格子铺"),
            subtitle = json.optString("subtitle"),
            icon = json.optString("icon", "icon:package"),
            view = json.optString("view"),
            apps = apps,
            nav = nav,
            actions = actions,
            openDrawerOnLaunch = startup.optBoolean("openDrawerOnLaunch"),
        )
    }

    private fun renderShell(state: NativeState) {
        toolbar.title = state.title
        toolbar.subtitle = state.subtitle.takeIf { it.isNotBlank() }
        toolbar.setLogo(iconRes(state.icon))
        renderDrawer(state)
        renderToolbarActions(state)
        renderTabs(state)
        maybeOpenInitialDrawer(state)
    }

    private fun renderDrawer(state: NativeState) {
        val menu = navigationView.menu
        menu.clear()
        state.apps.forEachIndexed { index, app ->
            menu.add(MENU_GROUP_MAIN, APP_MENU_BASE + index, index, app.label)
                .setIcon(iconRes(app.icon))
                .setCheckable(true)
                .setChecked(app.active)
        }
        menu.add(MENU_GROUP_MAIN, MENU_GLOBAL_SETTINGS, 100, "设置")
            .setIcon(R.drawable.ic_settings)
            .setCheckable(true)
            .setChecked(state.screen == "settings")
    }

    private fun renderToolbarActions(state: NativeState) {
        toolbar.menu.clear()
        if (state.screen != "plugin" || state.activePlugin == null) return
        val settings = state.actions.firstOrNull { it.id == "settings" && !it.disabled }
        if (settings != null) {
            toolbar.menu.add(MENU_GROUP_TOP, MENU_SETTINGS, 0, settings.label)
                .setIcon(R.drawable.ic_settings)
                .setShowAsAction(android.view.MenuItem.SHOW_AS_ACTION_ALWAYS)
        }
        if (state.actions.any { it.id != "settings" && !it.disabled }) {
            toolbar.menu.add(MENU_GROUP_TOP, MENU_MORE, 1, "更多")
                .setIcon(R.drawable.ic_more_vert)
                .setShowAsAction(android.view.MenuItem.SHOW_AS_ACTION_ALWAYS)
        }
    }

    private fun renderTabs(state: NativeState) {
        updatingTabs = true
        tabLayout.removeAllTabs()
        if (state.screen == "plugin" && state.nav.isNotEmpty()) {
            var selected = -1
            var count = 0
            for (group in state.nav) {
                for (item in group.items) {
                    val label = if (item.badge.isNullOrBlank()) item.label else "${item.label}  ${item.badge}"
                    val labelView = AppCompatTextView(this).apply {
                        text = label
                        setTextSize(TypedValue.COMPLEX_UNIT_SP, 13f)
                        setTextColor(ContextCompat.getColorStateList(this@ProbeActivity, R.color.tab_text_color))
                        setPadding(dp(12), 0, dp(12), 0)
                        gravity = Gravity.CENTER
                        isSingleLine = true
                    }
                    val tab = tabLayout.newTab().setCustomView(labelView).setTag(item.id)
                    tabLayout.addTab(tab)
                    if (item.id == state.view) selected = count
                    count++
                }
            }
            if (selected >= 0) tabLayout.getTabAt(selected)?.select()
            tabLayout.visibility = View.VISIBLE
        } else {
            tabLayout.visibility = View.GONE
        }
        updatingTabs = false
    }

    private fun maybeOpenInitialDrawer(state: NativeState) {
        if (drawerInitialized || !state.ready || state.apps.isEmpty()) return
        drawerInitialized = true
        val prefs = getSharedPreferences("native_shell", Context.MODE_PRIVATE)
        val firstUse = !prefs.getBoolean("drawer_first_shown", false)
        if (firstUse || state.openDrawerOnLaunch) {
            drawerLayout.openDrawer(GravityCompat.START)
            prefs.edit().putBoolean("drawer_first_shown", true).apply()
        }
    }

    private fun showMoreMenu() {
        morePopup?.dismiss()
        val state = shellState
        val plugin = state.activePlugin ?: return
        val actions = state.actions.filter { it.id != "settings" && !it.disabled }
        if (actions.isEmpty()) return
        morePopup = PopupMenu(this, toolbar).apply {
            actions.forEachIndexed { index, action ->
                menu.add(0, index, index, action.label)
            }
            setOnMenuItemClickListener { item ->
                val action = actions[item.itemId]
                sendIntent(
                    JSONObject()
                        .put("intent", "runAction")
                        .put("plugin", plugin)
                        .put("action", action.id),
                )
                true
            }
            show()
        }
    }

    private fun sendIntent(intent: JSONObject) {
        if (!::webView.isInitialized) return
        try {
            val message = intent.put("type", "intent").toString()
            Log.i(TAG, "send intent $message")
            // 原生 → 网页走页面内的自定义事件。插件内容与壳同源，仍由 Vue 的状态机
            // 决定是否执行；WebMessageListener 只承担网页 → 原生的状态上报。
            webView.evaluateJavascript(
                "window.dispatchEvent(new CustomEvent('cubby:native-shell',{detail:${JSONObject.quote(message)}}))",
                null,
            )
        } catch (error: Exception) {
            Log.w(TAG, "native intent failed", error)
        }
    }

    private fun registerBack() {
        onBackPressedDispatcher.addCallback(this, object : OnBackPressedCallback(true) {
            override fun handleOnBackPressed() {
                if (drawerLayout.isDrawerOpen(GravityCompat.START)) {
                    drawerLayout.closeDrawer(GravityCompat.START)
                    return
                }
                morePopup?.dismiss()
                morePopup = null
                if (!shellState.ready || !::webView.isInitialized) {
                    finishAfterTransition()
                    return
                }
                awaitingBack = true
                sendIntent(JSONObject().put("intent", "back"))
            }
        })
    }

    private fun applyContentScale() {
        if (!::webView.isInitialized) return
        val scale = String.format(Locale.US, "%.2f", CONTENT_SCALE)
        val inverse = String.format(Locale.US, "%.8f", 1.0 / CONTENT_SCALE)
        webView.evaluateJavascript(
            "(()=>{const d=document.documentElement;if(!d)return;" +
                "let m=document.querySelector('meta[name=\"viewport\"]');" +
                "if(!m){m=document.createElement('meta');m.name='viewport';(document.head||d).appendChild(m);}" +
                "m.content='width=device-width, initial-scale=1.0, maximum-scale=1.0, user-scalable=no';" +
                "d.style.zoom='$scale';d.style.setProperty('--native-content-inverse','$inverse');})()",
            null,
        )
    }

    private fun loadStartUrl() {
        if (!::webView.isInitialized) return
        errorPanel.visibility = View.GONE
        Log.i(TAG, "loading ${sanitized(Uri.parse(startUrl))}")
        webView.loadUrl(startUrl)
    }

    private fun createErrorPanel(): View {
        val panel = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            gravity = Gravity.CENTER
            setBackgroundColor(Color.rgb(18, 24, 33))
            setPadding(dp(28), dp(28), dp(28), dp(28))
        }
        panel.addView(AppCompatTextView(this).apply {
            text = "Cubby Probe"
            setTextColor(Color.WHITE)
            setTextSize(TypedValue.COMPLEX_UNIT_SP, 22f)
            gravity = Gravity.CENTER
        })
        errorText = AppCompatTextView(this).apply {
            setTextColor(Color.rgb(196, 205, 217))
            setTextSize(TypedValue.COMPLEX_UNIT_SP, 15f)
            gravity = Gravity.CENTER
        }
        panel.addView(errorText, LinearLayout.LayoutParams(MATCH, WRAP).apply { topMargin = dp(14) })
        panel.addView(
            Button(this).apply {
                text = "重试"
                setOnClickListener { loadStartUrl() }
            },
            LinearLayout.LayoutParams(WRAP, WRAP).apply { topMargin = dp(18) },
        )
        return panel
    }

    private fun showError(title: String, detail: String) {
        if (!::errorPanel.isInitialized) {
            showFatalScreen(title, detail)
            return
        }
        errorText.text = "$title\n\n$detail\n\n目标：${sanitized(Uri.parse(startUrl))}"
        errorPanel.visibility = View.VISIBLE
        Log.w(TAG, "$title: $detail")
    }

    private fun showFatalScreen(title: String, detail: String) {
        val root = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            gravity = Gravity.CENTER
            setBackgroundColor(Color.rgb(18, 24, 33))
            setPadding(dp(28), dp(28), dp(28), dp(28))
        }
        root.addView(AppCompatTextView(this).apply {
            text = title
            setTextColor(Color.WHITE)
            setTextSize(TypedValue.COMPLEX_UNIT_SP, 22f)
        })
        root.addView(AppCompatTextView(this).apply {
            text = detail
            setTextColor(Color.rgb(196, 205, 217))
            setTextSize(TypedValue.COMPLEX_UNIT_SP, 15f)
        }, LinearLayout.LayoutParams(MATCH, WRAP).apply { topMargin = dp(12) })
        setContentView(root)
    }

    private fun openExternal(uri: Uri) {
        val scheme = uri.scheme
        if (!"http".equals(scheme, ignoreCase = true) && !"https".equals(scheme, ignoreCase = true)) {
            return
        }
        try {
            startActivity(Intent(Intent.ACTION_VIEW, uri))
        } catch (_: ActivityNotFoundException) {
            Log.w(TAG, "no activity for ${sanitized(uri)}")
        }
    }

    private fun iconRes(name: String): Int = when (name.removePrefix("icon:")) {
        "book-open" -> R.drawable.ic_book_open
        "network" -> R.drawable.ic_network
        "library" -> R.drawable.ic_library
        "headphones" -> R.drawable.ic_headphones
        "images" -> R.drawable.ic_images
        "settings" -> R.drawable.ic_settings
        else -> R.drawable.ic_package
    }

    @Deprecated("Activity result API migration belongs to the next slice")
    override fun onActivityResult(requestCode: Int, resultCode: Int, data: Intent?) {
        super.onActivityResult(requestCode, resultCode, data)
        if (requestCode != FILE_CHOOSER_REQUEST) return
        val callback = pendingFileChooser
        pendingFileChooser = null
        callback ?: return
        var result: Array<Uri>? = null
        if (resultCode == RESULT_OK && data != null) {
            val uris = ArrayList<Uri>()
            val clip = data.clipData
            if (clip != null) {
                for (index in 0 until clip.itemCount) clip.getItemAt(index).uri?.let { uris.add(it) }
            } else {
                data.data?.let { uris.add(it) }
            }
            if (uris.isNotEmpty()) result = uris.toTypedArray()
        }
        callback.onReceiveValue(result)
    }

    override fun onDestroy() {
        morePopup?.dismiss()
        pendingFileChooser?.onReceiveValue(null)
        pendingFileChooser = null
        if (::webView.isInitialized) webView.destroy()
        super.onDestroy()
    }

    private fun dp(value: Int): Int =
        (value * resources.displayMetrics.density).toInt().coerceAtLeast(1)

    data class AppEntry(val name: String, val label: String, val icon: String, val route: String, val active: Boolean)
    data class NavEntry(val id: String, val label: String, val icon: String, val badge: String?)
    data class NavGroup(val section: String, val items: List<NavEntry>)
    data class ActionEntry(val id: String, val label: String, val disabled: Boolean)
    data class NativeState(
        val ready: Boolean,
        val screen: String,
        val activePlugin: String?,
        val title: String,
        val subtitle: String,
        val icon: String,
        val view: String,
        val apps: List<AppEntry>,
        val nav: List<NavGroup>,
        val actions: List<ActionEntry>,
        val openDrawerOnLaunch: Boolean,
    ) {
        companion object {
            fun empty() = NativeState(
                false, "loading", null, "格子铺", "", "icon:package", "",
                emptyList(), emptyList(), emptyList(), false,
            )
        }
    }

    companion object {
        private const val TAG = "CubbyProbe"
        private const val DEFAULT_EMBEDDED_URL = "http://127.0.0.1:18083/"
        private const val DEFAULT_EMBEDDED_ORIGIN = "http://127.0.0.1:18083"
        private const val DEFAULT_REMOTE_URL = "http://127.0.0.1:18080/"
        private const val FILE_CHOOSER_REQUEST = 4101
        private const val NATIVE_OBJECT = "cubbyNative"
        private const val CONTENT_SCALE = 0.85f
        private const val DEFAULT_WORKSPACE = "/sdcard/Documents/Cubby"
        private const val APP_MENU_BASE = 1000
        private const val MENU_GLOBAL_SETTINGS = 900
        private const val MENU_SETTINGS = 901
        private const val MENU_MORE = 902
        private const val MATCH = ViewGroup.LayoutParams.MATCH_PARENT
        private const val WRAP = ViewGroup.LayoutParams.WRAP_CONTENT
        private const val MENU_GROUP_MAIN = 1
        private const val MENU_GROUP_TOP = 2

        private fun isLoopback(uri: Uri?): Boolean {
            if (uri == null || !"http".equals(uri.scheme, ignoreCase = true) || uri.userInfo != null) return false
            val host = uri.host
            return ("127.0.0.1" == host || "localhost".equals(host, ignoreCase = true)) &&
                uri.port in 1..65535
        }

        private fun originOf(uri: Uri): String = "${uri.scheme}://${uri.host}:${uri.port}"

        private fun sanitized(uri: Uri?): String {
            if (uri == null) return ""
            val port = if (uri.port >= 0) ":${uri.port}" else ""
            return "${uri.scheme}://${uri.host}$port${uri.encodedPath ?: ""}"
        }
    }
}
