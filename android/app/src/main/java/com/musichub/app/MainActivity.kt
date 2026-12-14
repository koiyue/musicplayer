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
import android.view.WindowInsets
import android.view.WindowInsetsController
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
import org.json.JSONObject
import java.net.HttpURLConnection
import java.net.Inet4Address
import java.net.URL
import java.util.Timer
import kotlin.concurrent.thread
import kotlin.concurrent.timer

/**
 * MusicHub Android 外壳: 在本地启动 Python 后端(127.0.0.1), 再用 WebView 加载前端页面.
 *
 * 桌面版专属能力(系统媒体卡片/托盘/桌面歌词/原生登录窗口)在移动端不可用,
 * 前端已有 window.pywebview 判空, 会自动降级.
 */
class MainActivity : Activity() {

    private lateinit var root: FrameLayout
    private lateinit var webView: WebView
    private lateinit var statusBarScrim: View
    private var customView: View? = null
    private var customViewCallback: WebChromeClient.CustomViewCallback? = null
    private var systemUiBeforeFullscreen: Int? = null
    private var videoImmersive = false
    private var statusBarLight = false
    private var statusBarAppearance = "classic"
    private var statusBarDarkOverlay = false
    private var safeTopPx = 0
    private var safeBottomPx = 0
    private var safeLeftPx = 0
    private var safeRightPx = 0
    private var imeOpenNow = false
    private var webPageLoaded = false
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
    private var backendPort = 0
    private var appStopped = false
    private var watchPollPath = ""
    private var watchHeartbeat: Timer? = null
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

        /** 根据当前页面主题明暗切换系统状态栏/导航栏图标颜色(light=true 时使用深色图标). */
        @JavascriptInterface
        fun setStatusBarLight(light: Boolean) {
            runOnUiThread {
                statusBarLight = light
                statusBarAppearance = if (light) "capsule-light" else "classic"
                statusBarDarkOverlay = false
                applySystemBarAppearance()
            }
        }

        /** 根据设置中的界面样式同步 50% 透明状态栏底色与深/浅图标颜色. */
        @JavascriptInterface
        fun setStatusBarStyle(appearance: String, darkOverlay: Boolean) {
            runOnUiThread {
                val norm = when (appearance) {
                    "capsule-light", "capsule", "classic" -> appearance
                    else -> "classic"
                }
                statusBarAppearance = norm
                statusBarDarkOverlay = darkOverlay
                statusBarLight = (norm == "capsule-light") && !darkOverlay
                applySystemBarAppearance()
            }
        }

        /** 返回当前系统安全区(CSS px), 顶部按需不留安全区间距(top=0). */
        @JavascriptInterface
        fun getSafeAreaInsets(): String {
            val d = resources.displayMetrics.density.coerceAtLeast(1f)
            val bottom = if (videoImmersive || imeOpenNow) 0f else (safeBottomPx / d)
            val left = if (videoImmersive) 0f else (safeLeftPx / d)
            val right = if (videoImmersive) 0f else (safeRightPx / d)
            return JSONObject()
                .put("top", 0.0)
                .put("bottom", Math.round(bottom * 10f) / 10.0)
                .put("left", Math.round(left * 10f) / 10.0)
                .put("right", Math.round(right * 10f) / 10.0)
                .toString()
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
        fun setWatchRoomActive(active: Boolean, pollPath: String?) {
            runOnUiThread {
                watchRoomActive = active
                watchPollPath = if (active) pollPath.orEmpty() else ""
                updateWatchHeartbeat()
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

        /** 调用系统安装器安装已下载的 APK 更新包 */
        @JavascriptInterface
        fun installApk(path: String): String {
            return try {
                val updatesDir = java.io.File(filesDir, "musichub/updates").canonicalFile
                val target = java.io.File(path).canonicalFile
                if (!target.path.startsWith(updatesDir.path + java.io.File.separator)
                    || !target.isFile || !target.name.endsWith(".apk", ignoreCase = true)
                ) {
                    return "err:invalid_apk"
                }
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O && !packageManager.canRequestPackageInstalls()) {
                    runOnUiThread {
                        try {
                            startActivity(
                                Intent(
                                    Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES,
                                    Uri.parse("package:$packageName")
                                )
                            )
                        } catch (_: Throwable) {}
                    }
                    return "need_permission"
                }
                val contentUri = ApkFileProvider.uriFor(target)
                runOnUiThread {
                    try {
                        val intent = Intent(Intent.ACTION_VIEW).apply {
                            setDataAndType(contentUri, "application/vnd.android.package-archive")
                            addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
                            addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
                        }
                        startActivity(intent)
                    } catch (_: Throwable) {}
                }
                "ok"
            } catch (t: Throwable) {
                "err:${t.message ?: t.javaClass.simpleName}"
            }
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
        // 原生 50% 透明状态栏遮罩层(不拦截点击, 随界面样式自动切换底色, 全机型兼容)
        statusBarScrim = View(this).apply {
            isClickable = false
            isFocusable = false
            setBackgroundColor(0x8012121A.toInt())
            visibility = View.GONE
        }
        root.addView(
            statusBarScrim,
            FrameLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT,
                0,
                Gravity.TOP
            )
        )
        setContentView(root)
        setupEdgeToEdge()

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
            override fun onPageFinished(view: WebView, url: String?) {
                webPageLoaded = true
                pushSafeAreaInsetsToWeb()
            }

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
                    val intent = params.createIntent()
                    val mimes = params.acceptTypes
                        ?.flatMap { it.split(",") }
                        ?.map { it.trim() }
                        ?.filter { it.isNotEmpty() && it != "*/*" }
                        ?.distinct()
                        .orEmpty()
                    if (mimes.size > 1) {
                        intent.type = "*/*"
                        intent.putExtra(Intent.EXTRA_MIME_TYPES, mimes.toTypedArray())
                    }
                    startActivityForResult(intent, REQ_FILE)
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
                    backendPort = port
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
    private fun setupEdgeToEdge() {
        window.statusBarColor = Color.TRANSPARENT
        window.navigationBarColor = Color.TRANSPARENT
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
            window.isStatusBarContrastEnforced = false
            window.isNavigationBarContrastEnforced = false
        }
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
            window.setDecorFitsSystemWindows(false)
        } else {
            window.decorView.systemUiVisibility = (
                View.SYSTEM_UI_FLAG_LAYOUT_STABLE
                    or View.SYSTEM_UI_FLAG_LAYOUT_FULLSCREEN
                    or View.SYSTEM_UI_FLAG_LAYOUT_HIDE_NAVIGATION
            )
        }
        applySystemBarAppearance()

        root.setOnApplyWindowInsetsListener { v, insets ->
            val imeBottom: Int
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
                val bars = insets.getInsets(
                    WindowInsets.Type.systemBars() or WindowInsets.Type.displayCutout()
                )
                val ime = insets.getInsets(WindowInsets.Type.ime())
                safeTopPx = bars.top
                safeBottomPx = bars.bottom
                safeLeftPx = bars.left
                safeRightPx = bars.right
                imeBottom = ime.bottom
            } else {
                val cut = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.P) insets.displayCutout else null
                val sysTop = insets.systemWindowInsetTop
                val sysBottom = insets.systemWindowInsetBottom
                val sysLeft = insets.systemWindowInsetLeft
                val sysRight = insets.systemWindowInsetRight
                val stableBottom = insets.stableInsetBottom
                safeTopPx = maxOf(sysTop, cut?.safeInsetTop ?: 0)
                safeLeftPx = maxOf(sysLeft, cut?.safeInsetLeft ?: 0)
                safeRightPx = maxOf(sysRight, cut?.safeInsetRight ?: 0)
                if (sysBottom > stableBottom + dp(80)) {
                    imeBottom = sysBottom
                    safeBottomPx = 0
                } else {
                    imeBottom = 0
                    safeBottomPx = maxOf(sysBottom, cut?.safeInsetBottom ?: 0)
                }
            }
            imeOpenNow = imeBottom > 0
            if (v.paddingBottom != imeBottom || v.paddingTop != 0 || v.paddingLeft != 0 || v.paddingRight != 0) {
                v.setPadding(0, 0, 0, imeBottom)
            }
            updateStatusBarScrim()
            pushSafeAreaInsetsToWeb()
            insets
        }
        root.requestApplyInsets()
    }

    private fun updateStatusBarScrim() {
        if (!::statusBarScrim.isInitialized) return
        val lp = statusBarScrim.layoutParams as? FrameLayout.LayoutParams
        if (lp != null && lp.height != safeTopPx) {
            lp.height = safeTopPx
            statusBarScrim.layoutParams = lp
        }
        val scrimColor = when {
            loginOverlay != null -> 0x8012121A.toInt()
            statusBarDarkOverlay -> 0x80000000.toInt()
            statusBarAppearance == "capsule-light" -> 0x80F9FBFF.toInt()
            statusBarAppearance == "capsule" -> 0x8013131D.toInt()
            else -> 0x8012121A.toInt()
        }
        statusBarScrim.setBackgroundColor(scrimColor)
        statusBarScrim.visibility = if (videoImmersive || safeTopPx <= 0) View.GONE else View.VISIBLE
    }

    @Suppress("DEPRECATION")
    private fun applySystemBarAppearance() {
        updateStatusBarScrim()
        val light = statusBarLight && !videoImmersive && loginOverlay == null
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
            val ctrl = window.insetsController ?: return
            val mask = WindowInsetsController.APPEARANCE_LIGHT_STATUS_BARS or
                WindowInsetsController.APPEARANCE_LIGHT_NAVIGATION_BARS
            ctrl.setSystemBarsAppearance(if (light) mask else 0, mask)
        } else {
            var flags = window.decorView.systemUiVisibility
            flags = if (light) {
                flags or View.SYSTEM_UI_FLAG_LIGHT_STATUS_BAR
            } else {
                flags and View.SYSTEM_UI_FLAG_LIGHT_STATUS_BAR.inv()
            }
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
                flags = if (light) {
                    flags or View.SYSTEM_UI_FLAG_LIGHT_NAVIGATION_BAR
                } else {
                    flags and View.SYSTEM_UI_FLAG_LIGHT_NAVIGATION_BAR.inv()
                }
            }
            window.decorView.systemUiVisibility = flags
        }
    }

    private fun pushSafeAreaInsetsToWeb() {
        if (!webPageLoaded || !::webView.isInitialized) return
        val d = resources.displayMetrics.density.coerceAtLeast(1f)
        val bottom = if (videoImmersive || imeOpenNow) 0.0 else (Math.round((safeBottomPx / d) * 10f) / 10.0)
        val left = if (videoImmersive) 0.0 else (Math.round((safeLeftPx / d) * 10f) / 10.0)
        val right = if (videoImmersive) 0.0 else (Math.round((safeRightPx / d) * 10f) / 10.0)
        val js = "(function(){var r=document.documentElement.style;" +
            "r.setProperty('--safe-top','0px');" +
            "r.setProperty('--safe-bottom','${bottom}px');" +
            "r.setProperty('--safe-left','${left}px');" +
            "r.setProperty('--safe-right','${right}px');" +
            "})()"
        webView.evaluateJavascript(js, null)
    }

    @Suppress("DEPRECATION")
    private fun setVideoSystemBarsHidden(hidden: Boolean) {
        videoImmersive = hidden
        val decor = window.decorView
        if (hidden) {
            requestedOrientation = ActivityInfo.SCREEN_ORIENTATION_SENSOR_LANDSCAPE
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
                window.insetsController?.apply {
                    systemBarsBehavior = WindowInsetsController.BEHAVIOR_SHOW_TRANSIENT_BARS_BY_SWIPE
                    hide(WindowInsets.Type.systemBars())
                }
            } else if (systemUiBeforeFullscreen == null) {
                systemUiBeforeFullscreen = decor.systemUiVisibility
                decor.systemUiVisibility = decor.systemUiVisibility or View.SYSTEM_UI_FLAG_FULLSCREEN or
                    View.SYSTEM_UI_FLAG_HIDE_NAVIGATION or View.SYSTEM_UI_FLAG_IMMERSIVE_STICKY
            }
        } else {
            requestedOrientation = ActivityInfo.SCREEN_ORIENTATION_UNSPECIFIED
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
                window.insetsController?.show(WindowInsets.Type.systemBars())
            } else {
                val previous = systemUiBeforeFullscreen
                systemUiBeforeFullscreen = null
                if (previous != null) {
                    decor.systemUiVisibility = previous
                }
            }
        }
        applySystemBarAppearance()
        pushSafeAreaInsetsToWeb()
        root.requestApplyInsets()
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
            setPadding(dp(12), safeTopPx + dp(8), dp(8), dp(8))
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
                // 只显示官方登录窗口, 不显示整站页面
                if (loginSource == "netease") hideNeteasePageChrome(view)
                else if (loginSource == "qq") hideQqPageChrome(view)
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
        applySystemBarAppearance()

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

    /** 网易云首页自动打开官方手机号登录表单, 并只保留登录卡片(隐藏整站内容). */
    private fun hideNeteasePageChrome(view: WebView) {
        val js = """
            (function () {
              if (window.__MH_NE_DRIVE__) return;
              window.__MH_NE_DRIVE__ = true;
              var step = 0, tries = 0, at = 0, startedAt = Date.now();
              try {
                if (document.body && !document.getElementById('__mh_ne_cover__')) {
                  var cv = document.createElement('div');
                  cv.id = '__mh_ne_cover__';
                  cv.textContent = '正在打开官方手机号登录…';
                  cv.style.cssText = 'position:fixed;inset:0;background:#fff;color:#8a8a8a;'
                    + 'display:flex;align-items:center;justify-content:center;'
                    + 'font:14px/1.6 sans-serif;z-index:2147483647';
                  document.body.appendChild(cv);
                }
              } catch (e) {}
              function clickText(txt) {
                var els = document.querySelectorAll('a,span,div,button,p,li');
                for (var i = 0; i < els.length; i++) {
                  if (((els[i].textContent) || '').trim() === txt && els[i].children.length === 0) {
                    els[i].click();
                    return true;
                  }
                }
                return false;
              }
              function consent() {
                var scope = document.querySelector('[class*=mrc-modal-container]') || document;
                var cb = scope.querySelector('input[type=checkbox]');
                if (!cb) return false;
                if (!cb.checked) cb.click();
                return true;
              }
              // 只保留目标节点这一条祖先链, 其它顶层节点全部隐藏
              function cropTo(node) {
                if (!node) return false;
                var keep = [], el = node;
                while (el) { keep.push(el); el = el.parentElement; }
                var kids = document.body.children;
                for (var j = 0; j < kids.length; j++) {
                  if (keep.indexOf(kids[j]) === -1) kids[j].style.display = 'none';
                }
                if (!document.getElementById('__mh_ne_style__')) {
                  var st = document.createElement('style');
                  st.id = '__mh_ne_style__';
                  st.textContent = 'html,body{background:#fff!important;overflow:hidden!important;height:100vh!important}';
                  (document.head || document.documentElement).appendChild(st);
                }
                var cover = document.getElementById('__mh_ne_cover__');
                if (cover) cover.remove();
                return true;
              }
              function crop() {
                try {
                  var box = document.getElementById('captcha-login-box');
                  var urs = document.querySelector('iframe[id^=x-URS-iframe]');
                  if (box && urs) { cropTo(box); return; }
                  // 兜底: 表单迟迟不出现时, 至少只显示官方登录卡片, 不显示整站
                  if (Date.now() - startedAt > 15000) {
                    var modal = document.querySelector('[class*=mrc-modal-container]');
                    if (modal) { cropTo(modal); return; }
                  }
                  var t = Date.now();
                  if (step === 0) {
                    if (clickText('登录')) { step = 1; at = t; }
                  } else if (step === 1 && t - at > 600) {
                    if (clickText('选择其他登录模式')) { step = 2; at = t; }
                  } else if (step === 2 && t - at > 500) {
                    if (consent()) { step = 3; at = t; }
                  } else if (step === 3 && t - at > 500) {
                    if (clickText('手机号登录/注册') || clickText('手机号登录')) {
                      step = 4; at = t; tries = 0;
                    }
                  } else if (step === 4) {
                    if (!box && t - at > 12000) {
                      tries++;
                      at = t;
                      if (tries > 4) { step = 0; tries = 0; }
                      else { clickText('手机号登录/注册') || clickText('手机号登录'); }
                    }
                  }
                } catch (e) {}
              }
              setInterval(crop, 400);
            })()
        """.trimIndent()
        view.evaluateJavascript(js, null)
    }

    /** QQ音乐桌面版: 自动点开登录弹窗, 并只保留这个弹窗(隐藏整站内容). */
    private fun hideQqPageChrome(view: WebView) {
        val js = """
            (function () {
              if (window.__MH_QQ_CROP__) return;
              window.__MH_QQ_CROP__ = true;
              var at = 0;
              function clickText(txt) {
                var els = document.querySelectorAll('a,span,div,button,p,li');
                for (var i = 0; i < els.length; i++) {
                  if (((els[i].textContent) || '').trim() === txt && els[i].children.length === 0) {
                    els[i].click();
                    return true;
                  }
                }
                return false;
              }
              function cropTo(node) {
                if (!node) return false;
                var keep = [], el = node;
                while (el) { keep.push(el); el = el.parentElement; }
                var kids = document.body.children;
                for (var j = 0; j < kids.length; j++) {
                  if (keep.indexOf(kids[j]) === -1) kids[j].style.display = 'none';
                }
                if (!document.getElementById('__mh_qq_style__')) {
                  var st = document.createElement('style');
                  st.id = '__mh_qq_style__';
                  st.textContent = 'html,body{background:#fff!important;overflow:hidden!important;height:100vh!important}';
                  (document.head || document.documentElement).appendChild(st);
                }
                return true;
              }
              function crop() {
                try {
                  var box = document.querySelector('.yqq-dialog .login-box') ||
                            document.querySelector('.login-box') ||
                            document.querySelector('.yqq-dialog');
                  if (!box) {
                    var t = Date.now();
                    if (t - at > 800) { at = t; clickText('登录'); }
                    return;
                  }
                  cropTo(box);
                } catch (e) {}
              }
              setInterval(crop, 400);
            })()
        """.trimIndent()
        view.evaluateJavascript(js, null)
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
            "qq" -> (has("uin") || has("p_uin") || has("luin") || has("wxuin")) &&
                listOf("qqmusic_key", "qm_keyst", "music_key", "skey", "qm36").any { has(it) }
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
        applySystemBarAppearance()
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

    // WebView 在后台可能冻结 JS 定时器。只访问本机事件代理，沿用其鉴权和房间地址校验。
    private fun updateWatchHeartbeat() {
        watchHeartbeat?.cancel()
        watchHeartbeat = null
        val host = watchPollPath.startsWith("/api/watch/events?")
        if (!appStopped || isDestroyed || backendPort == 0 ||
            (!host && !watchPollPath.startsWith("/api/watch/peer/events?"))) return
        val url = URL("http://127.0.0.1:$backendPort$watchPollPath")
        // 房主 20 秒未同步就会被标为重连中，成员 60 秒无轮询才离线。
        val interval = if (host) 10000L else 20000L
        watchHeartbeat = timer("mh-watch-heartbeat", daemon = true, initialDelay = 1000L, period = interval) {
            try {
                val connection = url.openConnection() as HttpURLConnection
                try {
                    connection.instanceFollowRedirects = false
                    connection.connectTimeout = 3000
                    connection.readTimeout = 10000
                    connection.useCaches = false
                    val body = connection.inputStream.bufferedReader().use { it.readText() }
                    when (JSONObject(body).optString("code")) {
                        "watch-session-ended", "watch-session-expired" -> cancel()
                    }
                } finally {
                    connection.disconnect()
                }
            } catch (_: Exception) {
                // 网络切换时等待下一轮，交由前台轮询处理房间状态。
            }
        }
    }

    override fun onResume() {
        super.onResume()
        appStopped = false
        updateWatchHeartbeat()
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
        appStopped = true
        updateWatchHeartbeat()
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
        watchHeartbeat?.cancel()
        watchHeartbeat = null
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
                // 首页登录入口: 注入脚本自动打开手机号登录表单并隐藏整站内容
                "https://music.163.com/",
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
                // 微信登录会跳到 open.weixin.qq.com, 该域上的 wxuin 也一起收
                listOf("https://y.qq.com/", "https://music.qq.com/", "https://open.weixin.qq.com/"),
                // 指定桌面版页面: 移动页没有电脑端扫码/微信登录入口
                desktopUa = true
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
