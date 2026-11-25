package com.musichub.app

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.graphics.Bitmap
import android.media.session.MediaSession
import android.os.Build
import android.os.IBinder
import android.util.Log

class MediaPlaybackService : Service() {

    data class Payload(
        val title: String,
        val artist: String,
        val playing: Boolean,
        val token: MediaSession.Token,
        val artwork: Bitmap?,
    )

    private val notifications by lazy { getSystemService(NotificationManager::class.java) }
    private var published: Payload? = null

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        startRequested = false
        instance = this
        val p = pending
        if (p == null) stopSelf(startId) else publish(p)
        return START_NOT_STICKY
    }

    override fun onDestroy() {
        notifications.cancel(LIST_ID)
        stopForeground(STOP_FOREGROUND_REMOVE)
        if (instance === this) instance = null
        super.onDestroy()
    }

    private fun publish(p: Payload) {
        if (published == p) return
        try {
            ensureChannels()
            val media = builder(p, CHANNEL_ID)
                .setCategory(Notification.CATEGORY_TRANSPORT)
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
                if (p.playing && notifications.areNotificationsEnabled() &&
                    channelEnabled(CHANNEL_ID) && channelEnabled(LIST_CHANNEL_ID)) {
                    notifications.notify(LIST_ID, builder(p, LIST_CHANNEL_ID).build())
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
        return b.setSmallIcon(android.R.drawable.ic_media_play)
            .setLargeIcon(p.artwork)
            .setContentTitle(p.title)
            .setContentText(p.artist)
            .setContentIntent(actionIntent(ACT_OPEN, 1))
            .setOngoing(p.playing)
            .setOnlyAlertOnce(true)
            .setShowWhen(false)
            .setVisibility(Notification.VISIBILITY_PUBLIC)
            .addAction(Notification.Action.Builder(
                android.R.drawable.ic_media_previous, "上一首",
                actionIntent(ACT_PREV, 2)).build())
            .addAction(Notification.Action.Builder(
                if (p.playing) android.R.drawable.ic_media_pause
                else android.R.drawable.ic_media_play,
                if (p.playing) "暂停" else "播放", actionIntent(ACT_TOGGLE, 3)).build())
            .addAction(Notification.Action.Builder(
                android.R.drawable.ic_media_next, "下一首",
                actionIntent(ACT_NEXT, 4)).build())
    }

    private fun actionIntent(action: String, code: Int): PendingIntent {
        val i = Intent(this, MainActivity::class.java).setAction(action)
        return PendingIntent.getActivity(this, code, i,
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
        private const val ACT_OPEN = "com.musichub.app.OPEN"
        private const val ACT_PREV = "com.musichub.app.PREV"
        private const val ACT_NEXT = "com.musichub.app.NEXT"
        private const val ACT_TOGGLE = "com.musichub.app.TOGGLE"

        @Volatile var lastError: String? = null
            private set
        private var instance: MediaPlaybackService? = null
        private var pending: Payload? = null
        private var startRequested = false

        // Activity 和 Service 生命周期回调以及 push 都在主线程上。
        fun push(ctx: Context, p: Payload) {
            val previous = pending
            if (previous == null && !p.playing) return
            pending = p
            val service = instance
            if (service != null) {
                service.publish(p)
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

        fun refresh(ctx: Context) {
            instance?.published = null
            pending?.let { push(ctx, it) }
        }

        fun stop(ctx: Context) {
            pending = null
            startRequested = false
            instance = null
            lastError = null
            ctx.stopService(Intent(ctx, MediaPlaybackService::class.java))
        }
    }
}
