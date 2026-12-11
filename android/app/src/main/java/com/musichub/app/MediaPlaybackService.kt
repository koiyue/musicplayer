package com.musichub.app

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.content.pm.ServiceInfo
import android.content.res.Configuration
import android.graphics.Bitmap
import android.graphics.drawable.Icon
import android.media.AudioManager
import android.media.session.MediaController
import android.media.session.MediaSession
import android.net.wifi.WifiManager
import android.os.Build
import android.os.IBinder
import android.os.PowerManager
import android.util.Log
import android.widget.RemoteViews

class MediaPlaybackService : Service() {

    data class Payload(
        val title: String,
        val artist: String,
        val playing: Boolean,
        val token: MediaSession.Token,
        val artwork: Bitmap?,
        val watchActive: Boolean = false,
    )

    private val notifications by lazy { getSystemService(NotificationManager::class.java) }
    private var published: Payload? = null
    private var listIconColor: Int? = null
    private var wakeLock: PowerManager.WakeLock? = null
    private var wifiLock: WifiManager.WifiLock? = null
    private val audioRouteReceiver = object : BroadcastReceiver() {
        override fun onReceive(context: Context, intent: Intent) {
            if (intent.action != AudioManager.ACTION_AUDIO_BECOMING_NOISY) return
            val playback = pending ?: return
            if (playback.playing) {
                MediaController(context, playback.token).transportControls.pause()
            }
        }
    }

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onCreate() {
        super.onCreate()
        val filter = IntentFilter(AudioManager.ACTION_AUDIO_BECOMING_NOISY)
        if (Build.VERSION.SDK_INT >= 33) {
            registerReceiver(audioRouteReceiver, filter, Context.RECEIVER_NOT_EXPORTED)
        } else {
            registerReceiver(audioRouteReceiver, filter)
        }
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        startRequested = false
        instance = this
        val p = pending
        if (p == null) {
            stopSelf(startId)
            return START_NOT_STICKY
        }
        publish(p)
        val action = intent?.action
        if (action != null) {
            val controls = MediaController(this, p.token).transportControls
            when (action) {
                ACT_PREV -> controls.skipToPrevious()
                ACT_PLAY -> controls.play()
                ACT_PAUSE -> controls.pause()
                ACT_NEXT -> controls.skipToNext()
            }
        }
        return START_NOT_STICKY
    }

    override fun onDestroy() {
        releaseKeepAlive()
        unregisterReceiver(audioRouteReceiver)
        notifications.cancel(LIST_ID)
        stopForeground(STOP_FOREGROUND_REMOVE)
        if (instance === this) instance = null
        super.onDestroy()
    }

    private fun updateKeepAlive(needAwake: Boolean) {
        if (needAwake) {
            try {
                if (wakeLock == null) {
                    val pm = applicationContext.getSystemService(Context.POWER_SERVICE) as? PowerManager
                    wakeLock = pm?.newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "MusicHub::PlaybackWakeLock")?.apply {
                        setReferenceCounted(false)
                    }
                }
                wakeLock?.acquire(4L * 60L * 60L * 1000L)
            } catch (_: Throwable) {}
            try {
                if (wifiLock == null) {
                    val wm = applicationContext.getSystemService(Context.WIFI_SERVICE) as? WifiManager
                    @Suppress("DEPRECATION")
                    val mode = if (Build.VERSION.SDK_INT >= 29) WifiManager.WIFI_MODE_FULL_LOW_LATENCY
                    else WifiManager.WIFI_MODE_FULL_HIGH_PERF
                    wifiLock = wm?.createWifiLock(mode, "MusicHub::PlaybackWifiLock")?.apply {
                        setReferenceCounted(false)
                    }
                }
                if (wifiLock?.isHeld == false) wifiLock?.acquire()
            } catch (_: Throwable) {}
        } else {
            releaseKeepAlive()
        }
    }

    private fun releaseKeepAlive() {
        try {
            if (wakeLock?.isHeld == true) wakeLock?.release()
        } catch (_: Throwable) {}
        try {
            if (wifiLock?.isHeld == true) wifiLock?.release()
        } catch (_: Throwable) {}
    }

    override fun onConfigurationChanged(newConfig: Configuration) {
        super.onConfigurationChanged(newConfig)
        val p = published ?: return
        if (listIconColor != null && listIconColor != getColor(R.color.notification_control_icon) &&
            notifications.activeNotifications.any { it.id == LIST_ID }) {
            notifications.notify(LIST_ID, listPlayer(p))
        }
    }

    private fun publish(p: Payload) {
        updateKeepAlive(p.playing || p.watchActive || watchRoomActive)
        if (published == p) return
        try {
            ensureChannels()
            val media = builder(p, CHANNEL_ID)
                .setLargeIcon(p.artwork)
                .setCategory(Notification.CATEGORY_TRANSPORT)
                .addAction(action(R.drawable.ic_notif_prev, "上一首", ACT_PREV))
                .addAction(if (p.playing) action(R.drawable.ic_notif_pause, "暂停", ACT_PAUSE)
                    else action(R.drawable.ic_notif_play, "播放", ACT_PLAY))
                .addAction(action(R.drawable.ic_notif_next, "下一首", ACT_NEXT))
                .setStyle(Notification.MediaStyle().setMediaSession(p.token)
                    .setShowActionsInCompactView(0, 1, 2))
            if (Build.VERSION.SDK_INT >= 31) {
                media.setForegroundServiceBehavior(Notification.FOREGROUND_SERVICE_IMMEDIATE)
            }
            // 带会话 token 的媒体通知可在 Android 13+ 普通通知未授权时发布。
            if (Build.VERSION.SDK_INT >= 29) {
                startForeground(NOTIFY_ID, media.build(), ServiceInfo.FOREGROUND_SERVICE_TYPE_MEDIA_PLAYBACK)
            } else {
                startForeground(NOTIFY_ID, media.build())
            }
        } catch (e: RuntimeException) {
            lastError = "媒体服务启动失败"
            Log.e(TAG, "Cannot promote playback service", e)
            stopSelf()
            return
        }

        try {
            // Android 11+ 的 SystemUI 可将 MediaStyle 通知移到快捷设置播放器。
            // 用独立的静默渠道在普通通知列表中显示当前播放的歌曲。
            if (Build.VERSION.SDK_INT >= 30) {
                if (notifications.areNotificationsEnabled() &&
                    channelEnabled(CHANNEL_ID) && channelEnabled(LIST_CHANNEL_ID)) {
                    notifications.notify(LIST_ID, listPlayer(p))
                } else {
                    notifications.cancel(LIST_ID)
                }
            }
            published = p
            lastError = null
        } catch (e: RuntimeException) {
            lastError = "通知列表更新失败"
            Log.e(TAG, "Cannot update playback list notification", e)
        }
    }

    private fun channelEnabled(id: String) = Build.VERSION.SDK_INT < 26 ||
        notifications.getNotificationChannel(id)?.importance != NotificationManager.IMPORTANCE_NONE

    @Suppress("DEPRECATION")
    private fun builder(p: Payload, channelId: String): Notification.Builder {
        val b = if (Build.VERSION.SDK_INT >= 26) Notification.Builder(this, channelId)
        else Notification.Builder(this)
        return b.setSmallIcon(R.drawable.ic_notif_play)
            .setContentTitle(p.title)
            .setContentText(p.artist)
            .setContentIntent(MainActivity.openPlayerIntent(this))
            .setOngoing(p.playing || p.watchActive || watchRoomActive)
            .setOnlyAlertOnce(true)
            .setShowWhen(false)
            .setVisibility(Notification.VISIBILITY_PUBLIC)
    }

    private fun listPlayer(p: Payload): Notification {
        val iconColor = getColor(R.color.notification_control_icon)
        listIconColor = iconColor
        val views = RemoteViews(packageName, R.layout.playback_notification).apply {
            setTextViewText(R.id.track_title, p.title)
            setTextViewText(R.id.track_artist, p.artist)
            if (p.artwork != null) setImageViewBitmap(R.id.cover, p.artwork)
            else setImageViewResource(R.id.cover, R.mipmap.ic_launcher)
            setImageViewResource(R.id.play_pause, if (p.playing) R.drawable.ic_notif_pause
                else R.drawable.ic_notif_play)
            setContentDescription(R.id.play_pause, if (p.playing) "暂停" else "播放")
            for (button in intArrayOf(R.id.previous, R.id.play_pause, R.id.next_track)) {
                setInt(button, "setColorFilter", iconColor)
            }
            setOnClickPendingIntent(R.id.previous, transportIntent(ACT_PREV))
            setOnClickPendingIntent(R.id.play_pause, transportIntent(if (p.playing) ACT_PAUSE else ACT_PLAY))
            setOnClickPendingIntent(R.id.next_track, transportIntent(ACT_NEXT))
        }
        return builder(p, LIST_CHANNEL_ID)
            .setStyle(Notification.DecoratedCustomViewStyle())
            .setCustomContentView(views)
            .setCustomBigContentView(views)
            .build()
    }

    @Suppress("DEPRECATION")
    private fun action(icon: Int, label: String, command: String): Notification.Action =
        if (Build.VERSION.SDK_INT >= 23) {
            Notification.Action.Builder(Icon.createWithResource(this, icon), label, transportIntent(command)).build()
        } else {
            Notification.Action.Builder(icon, label, transportIntent(command)).build()
        }

    private fun transportIntent(action: String): PendingIntent {
        val i = Intent(this, MediaPlaybackService::class.java).setAction(action)
        return PendingIntent.getService(this, 0, i,
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE)
    }

    private fun ensureChannels() {
        if (Build.VERSION.SDK_INT >= 26) {
            val media = NotificationChannel(CHANNEL_ID, "播放控制", NotificationManager.IMPORTANCE_DEFAULT)
            media.setShowBadge(false)
            media.setSound(null, null)
            notifications.createNotificationChannel(media)
            if (Build.VERSION.SDK_INT >= 30) {
                val list = NotificationChannel(LIST_CHANNEL_ID, "通知列表中的播放信息", NotificationManager.IMPORTANCE_LOW)
                list.setShowBadge(false)
                notifications.createNotificationChannel(list)
            }
        }
    }

    companion object {
        const val CHANNEL_ID = "musichub_media2"
        const val LIST_CHANNEL_ID = "musichub_now_playing"
        const val NOTIFY_ID = 2001
        const val LIST_ID = 2002
        private const val TAG = "MusicHubPlayback"
        private const val ACT_PREV = "com.musichub.app.PREV"
        private const val ACT_NEXT = "com.musichub.app.NEXT"
        private const val ACT_PLAY = "com.musichub.app.PLAY"
        private const val ACT_PAUSE = "com.musichub.app.PAUSE"

        @Volatile var lastError: String? = null
            private set
        private var instance: MediaPlaybackService? = null
        private var pending: Payload? = null
        private var startRequested = false
        @Volatile private var watchRoomActive = false

        // Activity 和 Service 生命周期回调以及 push 都在主线程上。
        fun push(ctx: Context, p: Payload) {
            val effective = if (p.watchActive == watchRoomActive) p else p.copy(watchActive = watchRoomActive)
            val previous = pending
            if (previous == null && !effective.playing && !effective.watchActive) return
            pending = effective
            val service = instance
            if (service != null) {
                service.publish(effective)
            } else if (!startRequested) {
                try {
                    val i = Intent(ctx, MediaPlaybackService::class.java)
                    if (Build.VERSION.SDK_INT >= 26) ctx.startForegroundService(i)
                    else ctx.startService(i)
                    startRequested = true
                    lastError = null
                } catch (e: RuntimeException) {
                    lastError = "媒体服务启动失败"
                    Log.e(TAG, "Cannot start playback service", e)
                }
            }
        }

        fun setWatchRoomActive(ctx: Context, active: Boolean, token: MediaSession.Token?) {
            watchRoomActive = active
            val cur = pending
            if (cur != null) {
                push(ctx, cur.copy(watchActive = active))
            } else if (active && token != null) {
                push(ctx, Payload(
                    title = "一起看房间已连接",
                    artist = "MusicHub 后台保持同步",
                    playing = false,
                    token = token,
                    artwork = null,
                    watchActive = true,
                ))
            } else if (!active) {
                instance?.updateKeepAlive(false)
            }
        }

        fun refresh(ctx: Context) {
            instance?.published = null
            pending?.let { push(ctx, it) }
        }

        fun stop(ctx: Context) {
            watchRoomActive = false
            pending = null
            startRequested = false
            instance = null
            lastError = null
            ctx.stopService(Intent(ctx, MediaPlaybackService::class.java))
        }
    }
}
