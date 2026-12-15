package com.orderflow.app

import android.Manifest
import android.app.Activity
import android.app.AlertDialog
import android.content.Intent
import android.content.pm.PackageManager
import android.graphics.Color
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.os.PowerManager
import android.provider.Settings
import android.view.Gravity
import android.view.Menu
import android.view.MenuItem
import android.view.View
import android.webkit.WebChromeClient
import android.webkit.WebView
import android.webkit.WebViewClient
import android.widget.FrameLayout
import android.widget.TextView
import java.net.HttpURLConnection
import java.net.URL

/** Shows the bot's dashboard (served by the engine on 127.0.0.1) in a WebView. */
class MainActivity : Activity() {
    private lateinit var web: WebView
    private lateinit var status: TextView
    private val main = Handler(Looper.getMainLooper())
    @Volatile private var polling = false

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        web = WebView(this).apply {
            settings.javaScriptEnabled = true
            settings.domStorageEnabled = false
            webChromeClient = WebChromeClient() // enables confirm() dialogs
            webViewClient = WebViewClient()
            visibility = View.GONE
        }
        status = TextView(this).apply {
            text = "Starting the engine…\n\nThe first start downloads about 3 weeks of price history. " +
                "This can take a minute or two."
            gravity = Gravity.CENTER
            setPadding(48, 48, 48, 48)
            textSize = 16f
            setTextColor(Color.GRAY)
        }
        setContentView(FrameLayout(this).apply { addView(web); addView(status) })
        if (Build.VERSION.SDK_INT >= 33 &&
            checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED
        ) {
            requestPermissions(arrayOf(Manifest.permission.POST_NOTIFICATIONS), 1)
        }
        TradingService.start(this)
        askBatteryExemption()
        waitForEngine()
    }

    private fun askBatteryExemption() {
        val pm = getSystemService(PowerManager::class.java)
        if (pm.isIgnoringBatteryOptimizations(packageName) || Prefs.flag(this, "asked_battery", false)) return
        Prefs.save(this, mapOf("asked_battery" to true))
        AlertDialog.Builder(this)
            .setTitle("Keep the bot running")
            .setMessage("Allow Orderflow to ignore battery optimisation, otherwise Android may pause " +
                "it when the screen is off and it will miss market data.")
            .setPositiveButton("Allow") { _, _ ->
                startActivity(Intent(Settings.ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS,
                    Uri.parse("package:$packageName")))
            }
            .setNegativeButton("Not now", null)
            .show()
    }

    private fun waitForEngine() {
        if (polling) return
        polling = true
        Thread {
            while (polling) {
                if (healthy()) {
                    main.post {
                        status.visibility = View.GONE
                        web.visibility = View.VISIBLE
                        web.loadUrl("http://127.0.0.1:${Prefs.API_PORT}/#token=${Prefs.token(this)}")
                    }
                    polling = false
                    break
                }
                Thread.sleep(1000)
            }
        }.start()
    }

    private fun healthy(): Boolean = try {
        val c = URL("http://127.0.0.1:${Prefs.API_PORT}/api/health").openConnection() as HttpURLConnection
        c.connectTimeout = 800
        c.readTimeout = 800
        val ok = c.responseCode == 200
        c.disconnect()
        ok
    } catch (_: Exception) {
        false
    }

    override fun onCreateOptionsMenu(menu: Menu): Boolean {
        menu.add(0, 1, 0, "Settings")
        menu.add(0, 2, 1, "Reload dashboard")
        menu.add(0, 3, 2, "Restart bot")
        menu.add(0, 4, 3, "Stop bot")
        return true
    }

    override fun onOptionsItemSelected(item: MenuItem): Boolean {
        when (item.itemId) {
            1 -> startActivity(Intent(this, SettingsActivity::class.java))
            2 -> web.reload()
            3 -> confirm("Restart the bot?") { TradingService.stopProcess(this, relaunch = true) }
            4 -> confirm("Stop the bot? Open positions keep their stop and targets on the exchange, " +
                "but nothing manages them until you start it again.") {
                TradingService.stopProcess(this, relaunch = false)
            }
        }
        return true
    }

    private fun confirm(message: String, action: () -> Unit) {
        AlertDialog.Builder(this).setMessage(message)
            .setPositiveButton("Yes") { _, _ -> action() }
            .setNegativeButton("Cancel", null).show()
    }

    @Deprecated("Deprecated in Java")
    override fun onBackPressed() {
        if (web.canGoBack()) web.goBack() else moveTaskToBack(true) // keep running
    }

    override fun onDestroy() {
        polling = false
        super.onDestroy()
    }
}
