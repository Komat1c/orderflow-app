package com.orderflow.app

import android.app.AlarmManager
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
import kotlin.math.min

/**
 * Keeps the Python engine alive: a foreground service (permanent notification, so
 * Android does not kill it like a background app) plus a partial wake lock, so the
 * CPU keeps running with the screen off.
 *
 * The engine runs on its own thread. Python cannot be stopped cleanly from outside,
 * so "Stop" and "Restart" end the whole app process; the exchange-side stops keep any
 * open position protected in the meantime, and the engine reconciles on the next start.
 */
class TradingService : Service() {
    private var engine: Thread? = null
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
        if (engine?.isAlive != true) startEngine()
        return START_STICKY
    }

    private fun startEngine() {
        Prefs.installConfig(this)
        Prefs.writeOverrides(this)
        if (!Python.isStarted()) Python.start(AndroidPlatform(this))
        val py = Python.getInstance()
        val environ = py.getModule("os")["environ"]!!
        for ((k, v) in Prefs.env(this)) environ.callAttr("__setitem__", k, v)
        val config = Prefs.configDir(this).resolve("settings.yaml").absolutePath
        val overrides = Prefs.overridesFile(this).absolutePath
        val data = Prefs.dataDir(this).absolutePath
        val mode = if (Prefs.isLive(this)) "LIVE" else "paper"

        engine = Thread({
            var delay = 10_000L
            while (true) {
                try {
                    update("Running ($mode)")
                    py.getModule("orderflow.runtime.__main__").callAttr("android_main", config, overrides, data)
                    update("Engine stopped")
                    break
                } catch (t: Throwable) {
                    Log.e(TAG, "engine crashed", t)
                    update("Error, restarting in ${delay / 1000}s: ${t.message?.take(90)}")
                    try { Thread.sleep(delay) } catch (_: InterruptedException) { break }
                    delay = min(delay * 2, 300_000L)
                }
            }
        }, "orderflow-engine").apply { isDaemon = true; start() }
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

    override fun onDestroy() {
        wakeLock?.release()
        super.onDestroy()
    }

    companion object {
        private const val TAG = "Orderflow"
        private const val CHANNEL = "engine"
        private const val NOTIFICATION_ID = 1

        fun start(ctx: Context) {
            ctx.startForegroundService(Intent(ctx, TradingService::class.java))
        }

        /** End the process; with [relaunch] the app reopens a moment later (new settings). */
        fun stopProcess(ctx: Context, relaunch: Boolean) {
            if (relaunch) {
                val intent = PendingIntent.getActivity(
                    ctx, 1, Intent(ctx, MainActivity::class.java),
                    PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_CANCEL_CURRENT
                )
                ctx.getSystemService(AlarmManager::class.java)
                    .set(AlarmManager.RTC, System.currentTimeMillis() + 800, intent)
            }
            ctx.stopService(Intent(ctx, TradingService::class.java))
            android.os.Process.killProcess(android.os.Process.myPid())
        }
    }
}
