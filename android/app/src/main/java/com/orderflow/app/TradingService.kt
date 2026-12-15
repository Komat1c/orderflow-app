package com.orderflow.app

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.os.Build
import android.os.IBinder
import android.os.PowerManager
import android.util.Log
import com.chaquo.python.Python
import com.chaquo.python.android.AndroidPlatform
import java.util.concurrent.Executors
import kotlin.math.min

/**
 * Keeps the Python engine alive: a foreground service (permanent notification, so
 * Android does not kill it like a background app) plus a partial wake lock, so the
 * CPU keeps running with the screen off.
 *
 * Stop and Restart signal the Python asyncio runtime to shut down cleanly via
 * [orderflow.runtime.__main__.android_stop], releasing port 8765 and SQLite before
 * either calling [stopSelf] or launching a fresh engine thread with updated settings.
 */
class TradingService : Service() {
    private val control = Executors.newSingleThreadExecutor { r ->
        Thread(r, "orderflow-control").apply { isDaemon = true }
    }
    @Volatile private var engine: Thread? = null
    @Volatile private var stopping = false
    @Volatile private var generation = 0
    private var wakeLock: PowerManager.WakeLock? = null

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onCreate() {
        super.onCreate()
        val nm = getSystemService(NotificationManager::class.java)
        nm.createNotificationChannel(
            NotificationChannel(CHANNEL, "Trading bot", NotificationManager.IMPORTANCE_LOW)
        )
        val notification = buildNotification("Starting…")
        if (Build.VERSION.SDK_INT >= 34) {
            startForeground(NOTIFICATION_ID, notification, ServiceInfo.FOREGROUND_SERVICE_TYPE_SPECIAL_USE)
        } else {
            startForeground(NOTIFICATION_ID, notification)
        }
        wakeLock = getSystemService(PowerManager::class.java)
            .newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "orderflow:engine")
            .apply { setReferenceCounted(false); acquire() }
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        when (intent?.action) {
            ACTION_STOP -> {
                stopping = true
                generation++
                update("Stopping…")
                control.execute {
                    stopEngineLocked()
                    releaseWakeLock()
                    stopForeground(STOP_FOREGROUND_REMOVE)
                    stopSelf()
                }
                return START_NOT_STICKY
            }
            ACTION_RESTART -> {
                stopping = false
                val targetGen = ++generation
                update("Restarting…")
                control.execute {
                    stopEngineLocked()
                    if (!stopping && generation == targetGen) {
                        startEngineLocked(targetGen)
                    }
                }
                return START_STICKY
            }
            else -> {
                stopping = false
                val targetGen = generation
                control.execute {
                    if (!stopping && generation == targetGen && engine?.isAlive != true) {
                        startEngineLocked(targetGen)
                    }
                }
                return START_STICKY
            }
        }
    }

    private fun stopEngineLocked() {
        val current = engine
        if (Python.isStarted()) {
            try {
                Python.getInstance()
                    .getModule("orderflow.runtime.__main__")
                    .callAttr("android_stop")
            } catch (t: Throwable) {
                Log.w(TAG, "android_stop failed", t)
            }
        }
        if (current != null && current.isAlive) {
            current.interrupt()
            try {
                current.join(5_000L)
            } catch (_: InterruptedException) {
            }
        }
        engine = null
    }

    private fun syncEnvironment(py: Python) {
        val environ = py.getModule("os")["environ"]!!
        val desired = Prefs.env(this)
        for (key in Prefs.MANAGED_ENV_KEYS) {
            val value = desired[key]
            if (value != null) {
                environ.callAttr("__setitem__", key, value)
            } else if (environ.callAttr("__contains__", key).toBoolean()) {
                environ.callAttr("__delitem__", key)
            }
        }
    }

    private fun startEngineLocked(myGen: Int) {
        Prefs.installConfig(this)
        Prefs.writeOverrides(this)
        if (!Python.isStarted()) Python.start(AndroidPlatform(this))
        val py = Python.getInstance()
        syncEnvironment(py)
        val config = Prefs.configDir(this).resolve("settings.yaml").absolutePath
        val overrides = Prefs.overridesFile(this).absolutePath
        val data = Prefs.dataDir(this).absolutePath
        val mode = if (Prefs.isLive(this)) "LIVE" else "paper"

        engine = Thread({
            var delay = 10_000L
            while (!stopping && generation == myGen) {
                try {
                    update("Running ($mode)")
                    py.getModule("orderflow.runtime.__main__")
                        .callAttr("android_main", config, overrides, data)
                    if (!stopping && generation == myGen) update("Engine stopped")
                    break
                } catch (t: Throwable) {
                    if (stopping || generation != myGen) break
                    Log.e(TAG, "engine crashed", t)
                    update("Error, restarting in ${delay / 1000}s: ${t.message?.take(90)}")
                    try {
                        Thread.sleep(delay)
                    } catch (_: InterruptedException) {
                        break
                    }
                    delay = min(delay * 2, 300_000L)
                }
            }
        }, "orderflow-engine-$myGen").apply { isDaemon = true; start() }
    }

    private fun buildNotification(text: String): Notification {
        val open = PendingIntent.getActivity(
            this, 0, Intent(this, MainActivity::class.java), PendingIntent.FLAG_IMMUTABLE
        )
        return Notification.Builder(this, CHANNEL)
            .setSmallIcon(android.R.drawable.stat_notify_sync)
            .setContentTitle("Orderflow bot")
            .setContentText(text)
            .setContentIntent(open)
            .setOngoing(true)
            .build()
    }

    private fun update(text: String) {
        getSystemService(NotificationManager::class.java).notify(NOTIFICATION_ID, buildNotification(text))
    }

    private fun releaseWakeLock() {
        val wl = wakeLock
        if (wl != null && wl.isHeld) wl.release()
    }

    override fun onDestroy() {
        stopping = true
        generation++
        if (Python.isStarted()) {
            try {
                Python.getInstance()
                    .getModule("orderflow.runtime.__main__")
                    .callAttr("android_stop")
            } catch (_: Throwable) {
            }
        }
        engine?.interrupt()
        releaseWakeLock()
        control.shutdownNow()
        super.onDestroy()
    }

    companion object {
        private const val TAG = "Orderflow"
        private const val CHANNEL = "engine"
        private const val NOTIFICATION_ID = 1
        private const val ACTION_START = "com.orderflow.app.START"
        private const val ACTION_RESTART = "com.orderflow.app.RESTART"
        private const val ACTION_STOP = "com.orderflow.app.STOP"

        fun start(ctx: Context) {
            ctx.startForegroundService(Intent(ctx, TradingService::class.java).setAction(ACTION_START))
        }

        fun restart(ctx: Context) {
            ctx.startForegroundService(Intent(ctx, TradingService::class.java).setAction(ACTION_RESTART))
        }

        fun stopBot(ctx: Context) {
            ctx.startService(Intent(ctx, TradingService::class.java).setAction(ACTION_STOP))
        }
    }
}
