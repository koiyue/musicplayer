package com.musichub.app

import android.Manifest
import android.annotation.SuppressLint
import android.app.Activity
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.ContentValues
import android.content.Context
import android.content.Intent
import android.content.pm.ActivityInfo
import android.content.pm.PackageManager
import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.graphics.Color
import android.media.AudioManager
import android.media.MediaMetadata
import android.media.session.MediaSession
import android.media.session.PlaybackState
import android.net.ConnectivityManager
import android.net.NetworkCapabilities
import android.net.Uri
import android.net.wifi.WifiManager
import android.os.Build
import android.os.Bundle
import android.os.Environment
import android.os.Handler
import android.os.Looper
import android.provider.MediaStore
import android.provider.Settings
import android.util.Base64
import android.view.Gravity
import android.view.View
import android.view.ViewGroup
import android.view.WindowManager
import android.webkit.CookieManager
import android.webkit.JavascriptInterface
import android.webkit.ValueCallback
import android.webkit.WebChromeClient
import android.webkit.WebResourceRequest
import android.webkit.WebSettings
import android.webkit.WebView
import android.webkit.WebViewClient
import android.widget.Button
import android.widget.FrameLayout
import android.widget.LinearLayout
import android.widget.TextView
import android.widget.Toast
import com.chaquo.python.Python
import com.chaquo.python.android.AndroidPlatform
import java.net.Inet4Address
import kotlin.concurrent.thread

/**
 * MusicHub Android 外壳: 在本地启动 Python 后端(127.0.0.1), 再用 WebView 加载前端页面.
 *
 * 桌面版专属能力(系统媒体卡片/托盘/桌面歌词/原生登录窗口)在移动端不可用,
 * 前端已有 window.pywebview 判空, 会自动降级.
 */
class MainActivity : Activity() {

    private lateinit var root: FrameLayout
    private lateinit var webView: WebView
    private var customView: View? = null
    private var customViewCallback: WebChromeClient.CustomViewCallback? = null
    private var systemUiBeforeFullscreen: Int? = null
    private var watchMulticastLock: WifiManager.MulticastLock? = null
    private var watchDiscoveryRequested = false
    private var fileCallback: ValueCallback<Array<Uri>>? = null
    // 前端能否返回(有浮层/非首页); 由 JS 通过 MHNative 桥更新
    @Volatile
    private var backAvailable = false

    // 系统媒体通知 / 锁屏播放信息
    private var mediaSession: MediaSession? = null
    private data class MediaTrack(
        val revision: Int, val title: String, val artist: String,
        val durationMs: Long, val artwork: Bitmap? = null,
    )
    private var mediaTrack: MediaTrack? = null
    private var mediaPlaying = false
    private var watchRoomActive = false
    private var notifyAsked = false

    // 网页登录浮层(账号密码), 复用系统 WebView 的 CookieManager
    private var loginOverlay: LinearLayout? = null
    private var loginWebView: WebView? = null
    private var loginSource: String = ""
    private var loginSaving = false
    private var loginPoll: Runnable? = null
    private val uiHandler = Handler(Looper.getMainLooper())

    /** 给前端用的最小桥接: 返回状态上报 + 打开网页登录 */
    inner class JsBridge {
        @JavascriptInterface
        fun setBackAvailable(available: Boolean) {
            backAvailable = available
        }

        @JavascriptInterface
        fun setVideoImmersive(enabled: Boolean) {
            runOnUiThread { setVideoSystemBarsHidden(enabled) }
        }

        @JavascriptInterface
        fun setVideoLandscape(landscape: Boolean) {
            runOnUiThread {
                requestedOrientation = if (landscape) {
                    ActivityInfo.SCREEN_ORIENTATION_SENSOR_LANDSCAPE
                } else {
                    ActivityInfo.SCREEN_ORIENTATION_UNSPECIFIED
                }
            }
        }

        /** 读取当前窗口亮度(0..1); 未覆盖时读取系统亮度并归一化. */
        @JavascriptInterface
        fun getScreenBrightness(): Float {
            val cur = window.attributes.screenBrightness
            if (cur >= 0f) return cur.coerceIn(0.02f, 1.0f)
            return try {
                val sys = Settings.System.getInt(contentResolver, Settings.System.SCREEN_BRIGHTNESS, 128)
                (sys / 255f).coerceIn(0.02f, 1.0f)
            } catch (_: Throwable) {
                0.5f
            }
        }

        /** 设置当前窗口亮度(0.02..1.0; 传 < 0 恢复系统默认). */
        @JavascriptInterface
        fun setScreenBrightness(value: Float) {
            runOnUiThread {
                val lp = window.attributes
                lp.screenBrightness = if (value < 0f) {
                    WindowManager.LayoutParams.BRIGHTNESS_OVERRIDE_NONE
                } else {
                    value.coerceIn(0.02f, 1.0f)
                }
                window.attributes = lp
            }
        }

        /** 读取系统媒体音量比例(0..1). */
        @JavascriptInterface
        fun getMediaVolume(): Float {
            val am = getSystemService(Context.AUDIO_SERVICE) as? AudioManager ?: return 0.5f
            val max = am.getStreamMaxVolume(AudioManager.STREAM_MUSIC)
            if (max <= 0) return 0.5f
            return (am.getStreamVolume(AudioManager.STREAM_MUSIC).toFloat() / max.toFloat()).coerceIn(0f, 1f)
        }

        /** 设置系统媒体音量比例(0..1, 不弹出系统音量条由页面 HUD 展示). */
        @JavascriptInterface
        fun setMediaVolume(value: Float) {
            runOnUiThread {
                val am = getSystemService(Context.AUDIO_SERVICE) as? AudioManager ?: return@runOnUiThread
                val max = am.getStreamMaxVolume(AudioManager.STREAM_MUSIC)
                if (max <= 0) return@runOnUiThread
                val target = Math.round(value.coerceIn(0f, 1f) * max).coerceIn(0, max)
                am.setStreamVolume(AudioManager.STREAM_MUSIC, target, 0)
            }
        }

        @JavascriptInterface
        fun setWatchDiscovery(enabled: Boolean) {
            runOnUiThread {
                watchDiscoveryRequested = enabled
                setWatchMulticastLock(enabled)
            }
        }

        @JavascriptInterface
        fun setWatchRoomActive(active: Boolean) {
            runOnUiThread {
                watchRoomActive = active
                MediaPlaybackService.setWatchRoomActive(this@MainActivity, active, mediaSession?.sessionToken)
            }
        }

        @JavascriptInterface
        fun watchLanAddresses(): String {
            val connectivity = getSystemService(ConnectivityManager::class.java) ?: return ""
            val networks = listOfNotNull(connectivity.activeNetwork) + connectivity.allNetworks.toList()
            return networks.distinct().flatMap { network ->
                val capabilities = connectivity.getNetworkCapabilities(network)
                if (capabilities?.hasTransport(NetworkCapabilities.TRANSPORT_WIFI) != true &&
                    capabilities?.hasTransport(NetworkCapabilities.TRANSPORT_ETHERNET) != true) {
                    emptyList()
                } else {
                    connectivity.getLinkProperties(network)?.linkAddresses.orEmpty()
                }
            }.mapNotNull { link ->
                (link.address as? Inet4Address)?.takeIf { it.isSiteLocalAddress }?.hostAddress
            }.distinct().joinToString(",")
        }

        @JavascriptInterface
        fun openWebLogin(source: String) {
            runOnUiThread { this@MainActivity.openWebLogin(source) }
        }

        /** 音译: 汉字/假名/谚文转拉丁转写(拼音/罗马音), 并去掉声调符号. */
        @JavascriptInterface
        fun transliterate(text: String): String {
            if (text.isBlank()) return ""
            val t = latinTransliterator ?: return ""
            return try {
                t.transliterate(text)
            } catch (_: Throwable) {
                ""
            }
        }

        /** 更新系统通知/锁屏上的播放信息(前端在播放、暂停、切歌、进度变化时调用). */
        @JavascriptInterface
        fun updateMedia(title: String, artist: String, playing: Boolean,
                        positionMs: Double, durationMs: Double, revision: Int) {
            runOnUiThread {
                val art = mediaTrack?.takeIf { it.revision == revision }?.artwork
                val track = MediaTrack(revision, title.ifBlank { "未在播放" },
                    artist.ifBlank { "MusicHub" }, durationMs.toLong(), art)
                publishPlaybackState(playing, positionMs.toLong())
                publishTrack(track, playing)
            }
        }

        @JavascriptInterface
        fun setMediaArtwork(revision: Int, jpeg: String) {
            if (jpeg.length !in 1..180000) return
            val bytes = try {
                Base64.decode(jpeg, Base64.DEFAULT)
            } catch (_: IllegalArgumentException) { return }
            val bounds = BitmapFactory.Options().apply { inJustDecodeBounds = true }
            BitmapFactory.decodeByteArray(bytes, 0, bytes.size, bounds)
            if (bounds.outWidth !in 1..256 || bounds.outHeight !in 1..256) return
            val artwork = BitmapFactory.decodeByteArray(bytes, 0, bytes.size) ?: return
            runOnUiThread {
                val current = mediaTrack ?: return@runOnUiThread
                if (current.revision == revision) publishTrack(current.copy(artwork = artwork), mediaPlaying)
            }
        }

        /** 查询系统登记的通知，允许前端区分授权状态与实际发布状态。 */
        @JavascriptInterface
        fun notifyStatus(): String {
            val granted = Build.VERSION.SDK_INT < 33 ||
                checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) ==
                PackageManager.PERMISSION_GRANTED
            val nm = getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
            val enabled = nm.areNotificationsEnabled()
            fun channelState(id: String): String {
                if (Build.VERSION.SDK_INT < 26) return "enabled"
                val ch = nm.getNotificationChannel(id) ?: return "missing"
                return if (ch.importance == NotificationManager.IMPORTANCE_NONE) "blocked" else "enabled"
            }
            val active = nm.activeNotifications.map { it.id }
            return org.json.JSONObject().put("granted", granted).put("enabled", enabled)
                .put("mediaChannel", channelState(MediaPlaybackService.CHANNEL_ID))
                .put("listChannel", channelState(MediaPlaybackService.LIST_CHANNEL_ID))
                .put("separateList", Build.VERSION.SDK_INT >= 30)
                .put("mediaPosted", MediaPlaybackService.NOTIFY_ID in active)
                .put("listPosted", MediaPlaybackService.LIST_ID in active)
                .put("error", MediaPlaybackService.lastError).toString()
        }

        /** 调用系统分享面板分享视频标题与链接 */
        @JavascriptInterface
        fun shareText(title: String, text: String) {
            runOnUiThread {
                try {
                    val send = Intent(Intent.ACTION_SEND).apply {
                        type = "text/plain"
                        putExtra(Intent.EXTRA_SUBJECT, title)
                        putExtra(Intent.EXTRA_TEXT, text)
                    }
                    startActivity(Intent.createChooser(send, "分享视频"))
                } catch (_: Throwable) {}
            }
        }

        /** 保存视频截图 PNG 到系统相册 Pictures/MusicHub (Android 10+ 零权限) */
        @JavascriptInterface
        fun saveScreenshot(base64Data: String, fileName: String): String {
            return try {
                val pure = base64Data.substringAfter(",", base64Data)
                val bytes = Base64.decode(pure, Base64.DEFAULT)
                if (bytes.isEmpty()) return "err:empty"
                val safeName = fileName.replace(Regex("[^a-zA-Z0-9._-]"), "_")
                    .ifBlank { "MusicHub_${System.currentTimeMillis()}.png" }
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
                    val values = ContentValues().apply {
                        put(MediaStore.Images.Media.DISPLAY_NAME, safeName)
                        put(MediaStore.Images.Media.MIME_TYPE, "image/png")
                        put(MediaStore.Images.Media.RELATIVE_PATH, "${Environment.DIRECTORY_PICTURES}/MusicHub")
                        put(MediaStore.Images.Media.IS_PENDING, 1)
                    }
                    val resolver = contentResolver
                    val uri = resolver.insert(MediaStore.Images.Media.EXTERNAL_CONTENT_URI, values)
                        ?: return "err:insert"
                    resolver.openOutputStream(uri)?.use { it.write(bytes) }
                        ?: return "err:stream"
                    values.clear()
                    values.put(MediaStore.Images.Media.IS_PENDING, 0)
                    resolver.update(uri, values, null, null)
                    "ok:Pictures/MusicHub/$safeName"
                } else {
                    val dir = java.io.File(getExternalFilesDir(Environment.DIRECTORY_PICTURES), "MusicHub")
                    dir.mkdirs()
                    val out = java.io.File(dir, safeName)
                    out.writeBytes(bytes)
                    "ok:${out.name}"
                }
            } catch (e: Throwable) {
                "err:${e.message ?: "save"}"
            }
        }

        /** 跳到系统里本应用的通知设置页 */
        @JavascriptInterface
        fun openNotificationSettings() {
            runOnUiThread {
                try {
                    startActivity(Intent(android.provider.Settings.ACTION_APP_NOTIFICATION_SETTINGS)
                        .putExtra(android.provider.Settings.EXTRA_APP_PACKAGE, packageName))
                } catch (_: Throwable) {
                    try {
                        startActivity(Intent(
                            android.provider.Settings.ACTION_APPLICATION_DETAILS_SETTINGS,
                            Uri.parse("package:$packageName")))
                    } catch (_: Throwable) {}
                }
            }
        }
    }

    @SuppressLint("SetJavaScriptEnabled")
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)

        root = FrameLayout(this)
        webView = WebView(this)
        root.addView(
            webView,
            FrameLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT,
                ViewGroup.LayoutParams.MATCH_PARENT
            )
        )
        setContentView(root)

        webView.settings.apply {
            javaScriptEnabled = true
            domStorageEnabled = true
            databaseEnabled = true
            mediaPlaybackRequiresUserGesture = false
            cacheMode = WebSettings.LOAD_DEFAULT
            useWideViewPort = true
            loadWithOverviewMode = true
            setSupportZoom(false)
            mixedContentMode = WebSettings.MIXED_CONTENT_NEVER_ALLOW
        }

        webView.addJavascriptInterface(JsBridge(), "MHNative")

        setupMediaSession()

        webView.webViewClient = object : WebViewClient() {
            override fun shouldOverrideUrlLoading(
                view: WebView,
                request: WebResourceRequest
            ): Boolean {
                val host = request.url.host ?: return false
                if (host == "127.0.0.1" || host == "localhost") return false
                return try {
                    startActivity(Intent(Intent.ACTION_VIEW, request.url))
                    true
                } catch (_: Exception) {
                    true
                }
            }
        }

        webView.webChromeClient = object : WebChromeClient() {
            // 支持 <input type="file"> (皮肤上传等)
            override fun onShowFileChooser(
                view: WebView,
                callback: ValueCallback<Array<Uri>>,
                params: FileChooserParams
            ): Boolean {
                fileCallback?.onReceiveValue(null)
                fileCallback = callback
                return try {
                    startActivityForResult(params.createIntent(), REQ_FILE)
                    true
                } catch (_: Exception) {
                    fileCallback = null
                    false
                }
            }

            // 支持网页全屏(视频)
            override fun onShowCustomView(view: View, callback: CustomViewCallback) {
                if (customView != null) {
                    callback.onCustomViewHidden()
                    return
                }
                customView = view
                customViewCallback = callback
                root.addView(
                    view,
                    FrameLayout.LayoutParams(
                        ViewGroup.LayoutParams.MATCH_PARENT,
                        ViewGroup.LayoutParams.MATCH_PARENT
                    )
                )
                webView.visibility = View.GONE
                setVideoSystemBarsHidden(true)
            }

            override fun onHideCustomView() {
                val v = customView ?: return
                root.removeView(v)
                customView = null
                webView.visibility = View.VISIBLE
                val callback = customViewCallback
                customViewCallback = null
                setVideoSystemBarsHidden(false)
                callback?.onCustomViewHidden()
            }
        }

        // Chaquopy 必须先绑定 Android 平台, 否则 getInstance() 会报 GenericPlatform
        if (!Python.isStarted()) {
            Python.start(AndroidPlatform(applicationContext))
        }

        // 后端起在后台线程: 首次启动要解压 Python 运行时, 不能阻塞主线程
        Thread {
            try {
                val mod = Python.getInstance().getModule("android_entry")
                val port = mod.callAttr("start", "$filesDir/musichub").toInt()
                val baseUrl = try {
                    mod.callAttr("entry_url").toString().ifBlank { "http://127.0.0.1:$port/" }
                } catch (_: Throwable) {
                    "http://127.0.0.1:$port/"
                }
                // 把安装包版本带给前端, 用于核对当前运行的是哪一版
                val version = try {
                    packageManager.getPackageInfo(packageName, 0).versionName ?: ""
                } catch (_: Exception) {
                    ""
                }
                runOnUiThread {
                    webView.loadUrl(baseUrl + "?v=" + Uri.encode(version))
                }
            } catch (e: Throwable) {
                runOnUiThread {
                    Toast.makeText(this, "后端启动失败: ${e.message}", Toast.LENGTH_LONG).show()
                }
            }
        }.start()
    }

    @Suppress("DEPRECATION")
    private fun setVideoSystemBarsHidden(hidden: Boolean) {
        val decor = window.decorView
        if (hidden) {
            requestedOrientation = ActivityInfo.SCREEN_ORIENTATION_SENSOR_LANDSCAPE
            if (systemUiBeforeFullscreen == null) {
                systemUiBeforeFullscreen = decor.systemUiVisibility
                decor.systemUiVisibility = decor.systemUiVisibility or View.SYSTEM_UI_FLAG_FULLSCREEN or
                    View.SYSTEM_UI_FLAG_HIDE_NAVIGATION or View.SYSTEM_UI_FLAG_IMMERSIVE_STICKY
            }
        } else {
            requestedOrientation = ActivityInfo.SCREEN_ORIENTATION_UNSPECIFIED
            val previous = systemUiBeforeFullscreen ?: return
            systemUiBeforeFullscreen = null
            decor.systemUiVisibility = previous
        }
    }

    private fun setWatchMulticastLock(enabled: Boolean) {
        if (!enabled) {
            watchMulticastLock?.takeIf { it.isHeld }?.release()
            watchMulticastLock = null
        } else if (watchMulticastLock == null) {
            val wifi = applicationContext.getSystemService(WifiManager::class.java) ?: return
            watchMulticastLock = runCatching {
                wifi.createMulticastLock("MusicHub watch rooms").apply { acquire() }
            }.getOrNull()
        }
    }

    override fun onActivityResult(requestCode: Int, resultCode: Int, data: Intent?) {
        if (requestCode == REQ_FILE) {
            var uris: Array<Uri>? = null
            if (resultCode == RESULT_OK && data != null) {
                val clip = data.clipData
                uris = if (clip != null) {
                    Array(clip.itemCount) { i -> clip.getItemAt(i).uri }
                } else {
                    data.data?.let { arrayOf(it) }
                }
            }
            fileCallback?.onReceiveValue(uris)
            fileCallback = null
            return
        }
        super.onActivityResult(requestCode, resultCode, data)
    }

    // ---------- 网页登录(账号密码) ----------

    private fun dp(v: Int): Int = (v * resources.displayMetrics.density).toInt()

    private fun openWebLogin(source: String) {
        val cfg = WEB_LOGIN[source] ?: return
        if (loginOverlay != null) closeWebLogin()
        loginSource = source
        loginSaving = false

        val overlay = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
        }
        val bar = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
            setPadding(dp(12), dp(8), dp(8), dp(8))
            setBackgroundColor(Color.parseColor("#12121A"))
        }
        val title = TextView(this).apply {
            text = cfg.title
            setTextColor(Color.WHITE)
            textSize = 15f
            maxLines = 1
        }
        bar.addView(title, LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f))
        val cancel = Button(this).apply {
            text = "取消"
            setTextColor(Color.parseColor("#B9B9C8"))
        }
        val done = Button(this).apply {
            text = "完成"
            setTextColor(Color.parseColor("#7C8CFF"))
        }
        bar.addView(cancel)
        bar.addView(done)

        val wv = WebView(this)
        wv.settings.apply {
            javaScriptEnabled = true
            domStorageEnabled = true
            databaseEnabled = true
            mediaPlaybackRequiresUserGesture = false
            useWideViewPort = true
            loadWithOverviewMode = true
            setSupportZoom(true)
            builtInZoomControls = true
            displayZoomControls = false
            if (cfg.desktopUa) userAgentString = DESKTOP_UA
        }
        CookieManager.getInstance().setAcceptCookie(true)
        CookieManager.getInstance().setAcceptThirdPartyCookies(wv, true)

        wv.webViewClient = object : WebViewClient() {
            override fun onPageFinished(view: WebView, url: String?) {
                maybeSaveWebLogin()
            }
        }
        wv.webChromeClient = object : WebChromeClient() {
            override fun onProgressChanged(view: WebView, newProgress: Int) {
                if (newProgress >= 85) maybeSaveWebLogin()
            }
        }

        overlay.addView(bar, LinearLayout.LayoutParams(
            ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT))
        overlay.addView(wv, LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, 0, 1f))
        root.addView(overlay, FrameLayout.LayoutParams(
            ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT))
        loginOverlay = overlay
        loginWebView = wv
        webView.visibility = View.GONE

        cancel.setOnClickListener { closeWebLogin() }
        done.setOnClickListener {
            if (!saveWebLogin()) {
                Toast.makeText(this, "未检测到有效登录态，请先在页面完成登录", Toast.LENGTH_LONG).show()
            }
        }

        wv.loadUrl(cfg.url)
        // 登录成功通常只体现在 Cookie 上, 定时轮询自动收口
        loginPoll = object : Runnable {
            override fun run() {
                if (loginOverlay == null) return
                maybeSaveWebLogin()
                uiHandler.postDelayed(this, 1200)
            }
        }.also { uiHandler.postDelayed(it, 1500) }
    }

    private fun maybeSaveWebLogin() {
        if (loginSaving || loginOverlay == null) return
        val ck = collectCookies()
        if (ck.isEmpty() || !cookiesReady(ck)) return
        saveWebLogin()
    }

    /** 收集登录页涉及的站点 Cookie; 必需的登录键齐全时写入 Python 侧. */
    private fun saveWebLogin(): Boolean {
        if (loginSaving) return true
        val ck = collectCookies()
        if (ck.isEmpty() || !cookiesReady(ck)) return false
        loginSaving = true
        val source = loginSource
        Toast.makeText(this, "已获取登录信息，正在保存…", Toast.LENGTH_SHORT).show()
        Thread {
            val ok = try {
                Python.getInstance().getModule("android_entry")
                    .callAttr("save_cookie", source, ck)
                    .toBoolean()
            } catch (e: Throwable) {
                false
            }
            runOnUiThread {
                loginSaving = false
                if (ok) {
                    Toast.makeText(this, "登录成功", Toast.LENGTH_SHORT).show()
                    closeWebLogin()
                    webView.evaluateJavascript("window.mhLoginDone && window.mhLoginDone()", null)
                } else {
                    Toast.makeText(this, "登录信息不完整，请确认已在页面登录成功", Toast.LENGTH_LONG).show()
                }
            }
        }.start()
        return true
    }

    private fun collectCookies(): String {
        val cfg = WEB_LOGIN[loginSource] ?: return ""
        val cm = CookieManager.getInstance()
        val set = LinkedHashSet<String>()
        for (u in cfg.cookieUrls) {
            val raw = cm.getCookie(u) ?: continue
            for (seg in raw.split(";")) {
                val s = seg.trim()
                if (s.contains("=")) set.add(s)
            }
        }
        return set.joinToString("; ")
    }

    private fun cookiesReady(ck: String): Boolean {
        fun has(name: String) =
            Regex("(?:^|;\\s*)" + Regex.escape(name) + "=").containsMatchIn(ck)

        return when (loginSource) {
            "netease" -> has("MUSIC_U")
            "bilibili" -> has("SESSDATA") && has("bili_jct")
            "qq" -> has("uin") && listOf("qqmusic_key", "qm_keyst", "music_key",
                "skey", "qm36").any { has(it) }
            "douyin" -> has("sessionid") || has("sid_tt")
            "douyu" -> has("acf_uid") && (has("acf_auth") || has("acf_ltkid") || has("acf_stk"))
            else -> false
        }
    }

    private fun closeWebLogin() {
        loginPoll?.let { uiHandler.removeCallbacks(it) }
        loginPoll = null
        val wv = loginWebView
        val overlay = loginOverlay
        loginWebView = null
        loginOverlay = null
        if (wv != null) {
            try {
                wv.stopLoading()
                (wv.parent as? ViewGroup)?.removeView(wv)
                wv.destroy()
            } catch (_: Exception) {
            }
        }
        if (overlay != null) {
            try {
                root.removeView(overlay)
            } catch (_: Exception) {
            }
        }
        webView.visibility = View.VISIBLE
    }

    // ---------- 系统媒体通知 / 锁屏控制 ----------

    /** 在 WebView 中执行一段 JS(主线程) */
    private fun js(code: String) {
        runOnUiThread {
            try { webView.evaluateJavascript(code, null) } catch (_: Throwable) {}
        }
    }

    private fun setupMediaSession() {
        val s = MediaSession(this, "MusicHub")
        s.setFlags(MediaSession.FLAG_HANDLES_MEDIA_BUTTONS or
            MediaSession.FLAG_HANDLES_TRANSPORT_CONTROLS)
        s.setSessionActivity(openPlayerIntent(this))
        s.setCallback(object : MediaSession.Callback() {
            override fun onPlay() = js("window.mhPlay && window.mhPlay()")
            override fun onPause() = js("window.mhPause && window.mhPause()")
            override fun onSkipToNext() = js("window.mhNext && window.mhNext()")
            override fun onSkipToPrevious() = js("window.mhPrev && window.mhPrev()")
            override fun onSeekTo(pos: Long) =
                js("window.mhSeekAt && window.mhSeekAt(${pos / 1000.0})")
        })
        s.isActive = true
        mediaSession = s
    }

    override fun onResume() {
        super.onResume()
        setWatchMulticastLock(watchDiscoveryRequested)
        js("window.mhSetAppVisible && window.mhSetAppVisible(true)")
        MediaPlaybackService.refresh(this)
        if (Build.VERSION.SDK_INT >= 33 && !notifyAsked &&
            checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED) {
            notifyAsked = true
            requestPermissions(arrayOf(Manifest.permission.POST_NOTIFICATIONS), REQ_NOTIFY)
        }
    }

    override fun onStop() {
        setWatchMulticastLock(false)
        js("window.mhSetAppVisible && window.mhSetAppVisible(false)")
        super.onStop()
    }

    override fun onTrimMemory(level: Int) {
        super.onTrimMemory(level)
        if (level >= TRIM_MEMORY_UI_HIDDEN || level >= TRIM_MEMORY_RUNNING_LOW) {
            val aggressive = level >= TRIM_MEMORY_RUNNING_LOW
            js("window.mhTrimMemory && window.mhTrimMemory(${if (aggressive) "true" else "false"})")
            if (aggressive && !mediaPlaying && !watchRoomActive) {
                try { webView.clearCache(false) } catch (_: Throwable) {}
            }
            thread(name = "mh-trim-mem") {
                try {
                    if (Python.isStarted()) {
                        Python.getInstance().getModule("android_entry")
                            .callAttr("reclaim_memory", aggressive)
                    }
                } catch (_: Throwable) {}
            }
        }
    }

    override fun onLowMemory() {
        super.onLowMemory()
        onTrimMemory(TRIM_MEMORY_RUNNING_CRITICAL)
    }

    override fun onRequestPermissionsResult(requestCode: Int, permissions: Array<out String>,
                                            grantResults: IntArray) {
        super.onRequestPermissionsResult(requestCode, permissions, grantResults)
        if (requestCode == REQ_NOTIFY) {
            MediaPlaybackService.refresh(this)
        }
    }

    private fun publishTrack(track: MediaTrack, playing: Boolean) {
        val s = mediaSession ?: return
        if (track != mediaTrack) {
            val metadata = MediaMetadata.Builder()
                .putString(MediaMetadata.METADATA_KEY_TITLE, track.title)
                .putString(MediaMetadata.METADATA_KEY_ARTIST, track.artist)
                .putString(MediaMetadata.METADATA_KEY_ALBUM, "MusicHub")
                .putLong(MediaMetadata.METADATA_KEY_DURATION, track.durationMs)
            track.artwork?.let {
                metadata.putBitmap(MediaMetadata.METADATA_KEY_ALBUM_ART, it)
                metadata.putBitmap(MediaMetadata.METADATA_KEY_ART, it)
                metadata.putBitmap(MediaMetadata.METADATA_KEY_DISPLAY_ICON, it)
            }
            s.setMetadata(metadata.build())
            mediaTrack = track
        }
        mediaPlaying = playing
        MediaPlaybackService.push(this, MediaPlaybackService.Payload(
            title = track.title, artist = track.artist, playing = playing,
            token = s.sessionToken, artwork = track.artwork, watchActive = watchRoomActive))
    }

    private fun publishPlaybackState(playing: Boolean, positionMs: Long) {
        val s = mediaSession ?: return
        val actions = PlaybackState.ACTION_PLAY or PlaybackState.ACTION_PAUSE or
            PlaybackState.ACTION_PLAY_PAUSE or PlaybackState.ACTION_SKIP_TO_NEXT or
            PlaybackState.ACTION_SKIP_TO_PREVIOUS or PlaybackState.ACTION_SEEK_TO
        s.setPlaybackState(PlaybackState.Builder()
            .setActions(actions)
            .setState(
                if (playing) PlaybackState.STATE_PLAYING else PlaybackState.STATE_PAUSED,
                positionMs, if (playing) 1f else 0f)
            .build())
    }

    @Deprecated("Deprecated in Java")
    override fun onBackPressed() {
        if (customView != null) {
            webView.webChromeClient?.onHideCustomView()
            return
        }
        if (loginOverlay != null) {
            closeWebLogin()
            return
        }
        // 返回键与全面屏侧滑返回统一交给前端处理: 先关浮层/回首页, 无处可返回时才退出
        if (backAvailable) {
            webView.evaluateJavascript("window.mhBack && window.mhBack()", null)
            return
        }
        super.onBackPressed()
    }

    override fun onDestroy() {
        closeWebLogin()
        MediaPlaybackService.stop(this)
        mediaSession?.release()
        mediaSession = null
        webView.destroy()
        super.onDestroy()
    }

    private data class WebLoginCfg(
        val title: String,
        val url: String,
        val cookieUrls: List<String>,
        val desktopUa: Boolean = false
    )

    companion object {
        private const val REQ_FILE = 1001
        private const val REQ_NOTIFY = 1002
        fun openPlayerIntent(ctx: Context): PendingIntent = PendingIntent.getActivity(ctx, 1,
            Intent(ctx, MainActivity::class.java).setAction("com.musichub.app.OPEN"),
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE)

        // android.icu 的 Any-Latin 覆盖汉字->拼音、假名->罗马音、谚文->罗马字;
        // Latin-ASCII 去掉拼音声调符号, 便于跟唱
        private val latinTransliterator: android.icu.text.Transliterator? by lazy {
            try {
                android.icu.text.Transliterator.getInstance("Any-Latin; Latin-ASCII")
            } catch (_: Throwable) {
                null
            }
        }
        private const val DESKTOP_UA =
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 " +
                "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"

        // 官方网页登录地址: 账号/密码流程由官网自己处理(含验证码), 登录后回收 Cookie
        private val WEB_LOGIN = mapOf(
            "netease" to WebLoginCfg(
                "网易云登录",
                "https://music.163.com/#/login",
                listOf("https://music.163.com/"),
                desktopUa = true
            ),
            "bilibili" to WebLoginCfg(
                "哔哩哔哩登录",
                "https://passport.bilibili.com/login",
                listOf("https://www.bilibili.com/", "https://passport.bilibili.com/")
            ),
            "qq" to WebLoginCfg(
                "QQ音乐登录",
                "https://y.qq.com/",
                listOf("https://y.qq.com/", "https://music.qq.com/")
            ),
            "douyin" to WebLoginCfg(
                "抖音登录",
                "https://www.douyin.com/",
                listOf("https://www.douyin.com/")
            ),
            "douyu" to WebLoginCfg(
                "斗鱼登录",
                "https://passport.douyu.com/index/login",
                listOf("https://www.douyu.com/", "https://passport.douyu.com/"),
                desktopUa = true
            )
        )
    }
}
