package com.orderflow.app

import android.Manifest
import android.annotation.SuppressLint
import android.app.Activity
import android.app.AlertDialog
import android.content.ClipData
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
 * gesture bar. Theme (dark / light / system) is persisted in [Prefs] and synced with
 * both the native shell and the WebView dashboard via [Bridge].
 */
class MainActivity : Activity() {
    private lateinit var root: FrameLayout
    private lateinit var web: WebView
    private lateinit var status: TextView
    private val main = Handler(Looper.getMainLooper())
    @Volatile private var pollSeq = 0
    @Volatile private var loadedInstance: String? = null

    private val dark: Boolean
        get() = Prefs.isDarkTheme(this)

    @SuppressLint("SetJavaScriptEnabled")
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        web = WebView(this).apply {
            settings.javaScriptEnabled = true
            settings.domStorageEnabled = false
            settings.textZoom = 100
            settings.setSupportZoom(false)
            setBackgroundColor(background())
            webChromeClient = WebChromeClient()
            webViewClient = object : WebViewClient() {
                override fun shouldOverrideUrlLoading(view: WebView, request: WebResourceRequest): Boolean =
                    request.url.host != "127.0.0.1"
            }
            addJavascriptInterface(Bridge(), "OrderflowApp")
            visibility = View.GONE
        }
        status = TextView(this).apply {
            text = "Starting the engine…\n\nCached candles load in seconds; first start downloads history."
            gravity = Gravity.CENTER
            setPadding(48, 48, 48, 48)
            textSize = 16f
            setTextColor(statusTextColor())
        }
        root = FrameLayout(this).apply {
            setBackgroundColor(background())
            addView(web)
            addView(status)
            setOnApplyWindowInsetsListener { v, insets ->
                if (Build.VERSION.SDK_INT >= 30) {
                    val bars = insets.getInsets(WindowInsets.Type.systemBars() or WindowInsets.Type.displayCutout())
                    v.setPadding(bars.left, bars.top, bars.right, bars.bottom)
                } else {
                    @Suppress("DEPRECATION")
                    v.setPadding(
                        insets.systemWindowInsetLeft, insets.systemWindowInsetTop,
                        insets.systemWindowInsetRight, insets.systemWindowInsetBottom,
                    )
                }
                insets
            }
        }
        setContentView(root)
        applyNativeTheme()
        if (Build.VERSION.SDK_INT >= 33 &&
            checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED
        ) {
            requestPermissions(arrayOf(Manifest.permission.POST_NOTIFICATIONS), 1)
        }
        TradingService.start(this)
        askBatteryExemption()
        waitForEngine(requireNewInstance = false)
    }

    override fun onResume() {
        super.onResume()
        applyNativeTheme()
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        applyNativeTheme()
        if (intent.getBooleanExtra(EXTRA_RESTARTING, false)) {
            showRestarting()
            waitForEngine(requireNewInstance = true)
        }
    }

    private fun background(): Int = if (dark) Color.parseColor("#0D1016") else Color.parseColor("#F4F6F9")
    private fun statusTextColor(): Int = if (dark) Color.parseColor("#94A3B8") else Color.parseColor("#475569")

    private fun applyNativeTheme() {
        val bg = background()
        if (::root.isInitialized) root.setBackgroundColor(bg)
        if (::web.isInitialized) web.setBackgroundColor(bg)
        if (::status.isInitialized) status.setTextColor(statusTextColor())
        styleSystemBars()
    }

    private fun styleSystemBars() {
        val barColor = if (dark) Color.parseColor("#161B24") else Color.WHITE
        @Suppress("DEPRECATION")
        if (Build.VERSION.SDK_INT < 35) {
            window.statusBarColor = barColor
            window.navigationBarColor = barColor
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
        fun getTheme(): String = Prefs.theme(this@MainActivity)

        @JavascriptInterface
        fun setTheme(mode: String) = main.post {
            Prefs.setTheme(this@MainActivity, mode)
            applyNativeTheme()
        }.let { }

        @JavascriptInterface
        fun version(): String = packageManager.getPackageInfo(packageName, 0).versionName ?: ""

        /** Share a diagnostics export through Android's share sheet (e.g. to the Claude app). */
        @JavascriptInterface
        fun shareExport(name: String) = main.post {
            if (!Regex("^diagnostics-\\d{8}-\\d{6}\\.zip$").matches(name)) return@post
            val uri = Uri.parse("content://${ExportProvider.authority(packageName)}/$name")
            val send = Intent(Intent.ACTION_SEND).apply {
                type = "application/zip"
                putExtra(Intent.EXTRA_STREAM, uri)
                putExtra(Intent.EXTRA_SUBJECT, "Orderflow diagnostics $name")
                clipData = ClipData.newRawUri(name, uri)
                addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
            }
            startActivity(Intent.createChooser(send, "Share diagnostics"))
        }.let { }

        /** Keep Settings' active-strategy list in step with the Strategies tab's switches, so a
         *  restart doesn't undo them. Only names of bundled strategies are accepted. */
        @JavascriptInterface
        fun setActiveStrategies(csv: String) = main.post {
            val all = Prefs.strategies(this@MainActivity).toSet()
            val picked = csv.split(",").map { it.trim() }.filter { it in all }.distinct()
            if (picked.isNotEmpty()) {
                Prefs.save(this@MainActivity, mapOf(
                    "active_strategies" to picked.joinToString(","),
                    "known_strategies" to Prefs.knownStrategiesValue(this@MainActivity),
                ))
                Prefs.writeOverrides(this@MainActivity)
            }
        }.let { }
    }

    private fun askBatteryExemption() {
        val pm = getSystemService(PowerManager::class.java)
        if (pm.isIgnoringBatteryOptimizations(packageName) || Prefs.flag(this, "asked_battery", false)) return
        Prefs.save(this, mapOf("asked_battery" to true))
        val dialogTheme = if (dark) android.R.style.Theme_DeviceDefault_Dialog_Alert
                          else android.R.style.Theme_DeviceDefault_Light_Dialog_Alert
        AlertDialog.Builder(this, dialogTheme)
            .setTitle("Keep the bot running")
            .setMessage(
                "Allow Orderflow to ignore battery optimisation, otherwise Android may pause " +
                "it when the screen is off and it will miss market data."
            )
            .setPositiveButton("Allow") { _, _ ->
                startActivity(
                    Intent(
                        Settings.ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS,
                        Uri.parse("package:$packageName"),
                    )
                )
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
                        applyNativeTheme()
                        status.visibility = View.GONE
                        web.visibility = View.VISIBLE
                        val themeMode = Prefs.theme(this)
                        web.loadUrl(
                            "http://127.0.0.1:${Prefs.API_PORT}/?v=$instance&theme=$themeMode#token=${Prefs.token(this)}"
                        )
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
        if (web.canGoBack()) web.goBack() else moveTaskToBack(true)
    }

    override fun onDestroy() {
        pollSeq++
        super.onDestroy()
    }

    companion object {
        const val EXTRA_RESTARTING = "restarting"
    }
}
