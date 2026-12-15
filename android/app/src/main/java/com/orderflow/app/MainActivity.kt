package com.orderflow.app

import android.Manifest
import android.annotation.SuppressLint
import android.app.Activity
import android.app.AlertDialog
import android.content.Intent
import android.content.pm.PackageManager
import android.content.res.Configuration
import android.graphics.Color
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.os.PowerManager
import android.provider.Settings
import android.view.Gravity
import android.view.View
import android.view.WindowInsets
import android.view.WindowInsetsController
import android.webkit.JavascriptInterface
import android.webkit.WebChromeClient
import android.webkit.WebResourceRequest
import android.webkit.WebView
import android.webkit.WebViewClient
import android.widget.FrameLayout
import android.widget.TextView
import org.json.JSONObject
import java.net.HttpURLConnection
import java.net.URL

/**
 * Shows the bot's dashboard (served by the engine on 127.0.0.1) full-screen.
 *
 * Android 15 draws apps edge-to-edge, so the root view is padded by the system-bar
 * insets, otherwise the dashboard's header and tabs slide under the status bar and the
 * gesture bar. There is no action bar: Settings / Restart / Stop live in the dashboard's
 * Control tab and call [Bridge].
 */
class MainActivity : Activity() {
    private lateinit var web: WebView
    private lateinit var status: TextView
    private val main = Handler(Looper.getMainLooper())
    @Volatile private var pollSeq = 0
    @Volatile private var loadedInstance: String? = null

    private val dark: Boolean
        get() = (resources.configuration.uiMode and Configuration.UI_MODE_NIGHT_MASK) ==
            Configuration.UI_MODE_NIGHT_YES

    @SuppressLint("SetJavaScriptEnabled")
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        web = WebView(this).apply {
            settings.javaScriptEnabled = true
            settings.domStorageEnabled = false
            settings.textZoom = 100 // layout is designed for 100%; the system font scale broke it
            settings.setSupportZoom(false)
            setBackgroundColor(background())
            webChromeClient = WebChromeClient() // enables confirm() dialogs
            webViewClient = object : WebViewClient() {
                // Only the local dashboard may load inside the app.
                override fun shouldOverrideUrlLoading(view: WebView, request: WebResourceRequest): Boolean =
                    request.url.host != "127.0.0.1"
            }
            addJavascriptInterface(Bridge(), "OrderflowApp")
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
        val root = FrameLayout(this).apply {
            setBackgroundColor(background())
            addView(web)
            addView(status)
            setOnApplyWindowInsetsListener { v, insets ->
                if (Build.VERSION.SDK_INT >= 30) {
                    val bars = insets.getInsets(WindowInsets.Type.systemBars() or WindowInsets.Type.displayCutout())
                    v.setPadding(bars.left, bars.top, bars.right, bars.bottom)
                } else {
                    @Suppress("DEPRECATION")
                    v.setPadding(insets.systemWindowInsetLeft, insets.systemWindowInsetTop,
                        insets.systemWindowInsetRight, insets.systemWindowInsetBottom)
                }
                insets
            }
        }
        setContentView(root)
        styleSystemBars()
        if (Build.VERSION.SDK_INT >= 33 &&
            checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED
        ) {
            requestPermissions(arrayOf(Manifest.permission.POST_NOTIFICATIONS), 1)
        }
        TradingService.start(this)
        askBatteryExemption()
        waitForEngine(requireNewInstance = false)
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        if (intent.getBooleanExtra(EXTRA_RESTARTING, false)) {
            showRestarting()
            waitForEngine(requireNewInstance = true)
        }
    }

    private fun background(): Int = if (dark) Color.parseColor("#181B21") else Color.WHITE

    private fun styleSystemBars() {
        @Suppress("DEPRECATION")
        if (Build.VERSION.SDK_INT < 35) {
            window.statusBarColor = background()
            window.navigationBarColor = background()
        }
        if (Build.VERSION.SDK_INT >= 30) {
            val light = WindowInsetsController.APPEARANCE_LIGHT_STATUS_BARS or
                WindowInsetsController.APPEARANCE_LIGHT_NAVIGATION_BARS
            window.insetsController?.setSystemBarsAppearance(if (dark) 0 else light, light)
        }
    }

    private fun showRestarting() {
        status.text = "Restarting the engine…\n\nApplying settings and reconnecting."
        status.visibility = View.VISIBLE
        web.visibility = View.GONE
    }

    /** Called from the dashboard's Control tab. */
    inner class Bridge {
        @JavascriptInterface
        fun openSettings() = main.post {
            startActivity(Intent(this@MainActivity, SettingsActivity::class.java))
        }.let { }

        @JavascriptInterface
        fun restartBot() = main.post {
            showRestarting()
            TradingService.restart(this@MainActivity)
            waitForEngine(requireNewInstance = true)
        }.let { }

        @JavascriptInterface
        fun stopBot() = main.post {
            pollSeq++
            TradingService.stopBot(this@MainActivity)
            finishAndRemoveTask()
        }.let { }

        @JavascriptInterface
        fun version(): String = packageManager.getPackageInfo(packageName, 0).versionName ?: ""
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

    private fun waitForEngine(requireNewInstance: Boolean) {
        val mySeq = ++pollSeq
        val previous = if (requireNewInstance) loadedInstance else null
        Thread {
            while (pollSeq == mySeq) {
                val instance = healthInstance()
                if (instance != null && (previous == null || instance != previous)) {
                    loadedInstance = instance
                    main.post {
                        if (pollSeq != mySeq) return@post
                        status.visibility = View.GONE
                        web.visibility = View.VISIBLE
                        web.loadUrl("http://127.0.0.1:${Prefs.API_PORT}/?v=$instance#token=${Prefs.token(this)}")
                    }
                    break
                }
                try {
                    Thread.sleep(600)
                } catch (_: InterruptedException) {
                    break
                }
            }
        }.start()
    }

    private fun healthInstance(): String? = try {
        val c = URL("http://127.0.0.1:${Prefs.API_PORT}/api/health").openConnection() as HttpURLConnection
        c.connectTimeout = 800
        c.readTimeout = 800
        try {
            if (c.responseCode != 200) null
            else {
                val body = c.inputStream.bufferedReader().use { it.readText() }
                JSONObject(body).optString("instance", "ok").ifEmpty { "ok" }
            }
        } finally {
            c.disconnect()
        }
    } catch (_: Exception) {
        null
    }

    @Deprecated("Deprecated in Java")
    override fun onBackPressed() {
        if (web.canGoBack()) web.goBack() else moveTaskToBack(true) // keep running
    }

    override fun onDestroy() {
        pollSeq++
        super.onDestroy()
    }

    companion object {
        const val EXTRA_RESTARTING = "restarting"
    }
}
