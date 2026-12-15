package com.orderflow.app

import android.app.Activity
import android.app.AlertDialog
import android.content.Intent
import android.graphics.Color
import android.os.Build
import android.os.Bundle
import android.text.InputType
import android.view.View
import android.view.WindowInsets
import android.view.WindowInsetsController
import android.widget.ArrayAdapter
import android.widget.Button
import android.widget.CheckBox
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.RadioButton
import android.widget.RadioGroup
import android.widget.ScrollView
import android.widget.Spinner
import android.widget.Switch
import android.widget.TextView
import android.widget.Toast

/**
 * Keys, alerts, multi-strategy selection and mode. Saving restarts the engine in-process
 * so it picks up the changes. Live trading and leaving testnet/demo for real funds both
 * require explicit typed confirmation.
 */
class SettingsActivity : Activity() {
    private lateinit var key: EditText
    private lateinit var secret: EditText
    private lateinit var tgToken: EditText
    private lateinit var tgChat: EditText
    private lateinit var symbols: EditText
    private lateinit var live: Switch
    private lateinit var testnet: Switch
    private lateinit var bybitDemo: Switch
    private lateinit var approval: Switch
    private lateinit var demo: Switch
    private lateinit var bybit: RadioButton
    private lateinit var binance: RadioButton
    private lateinit var scanAll: Switch
    private lateinit var strategy: Spinner
    private lateinit var multiLive: Switch
    private lateinit var fastStart: Switch
    private lateinit var strategyNames: List<String>
    private val strategyBoxes = linkedMapOf<String, CheckBox>()
    private lateinit var bybitKey: EditText
    private lateinit var bybitSecret: EditText

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        val col = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL; setPadding(40, 32, 40, 64) }

        fun label(text: String, small: Boolean = false) = col.addView(TextView(this).apply {
            this.text = text
            textSize = if (small) 13f else 16f
            setPadding(0, if (small) 4 else 28, 0, 4)
        })
        fun field(hint: String, value: String, secretField: Boolean = false) = EditText(this).apply {
            this.hint = hint
            setText(value)
            isSingleLine = true
            inputType = if (secretField) InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_PASSWORD
                        else InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_FLAG_NO_SUGGESTIONS
            col.addView(this)
        }
        fun switch(text: String, on: Boolean) = Switch(this).apply {
            this.text = text; isChecked = on; textSize = 15f; setPadding(0, 16, 0, 16); col.addView(this)
        }

        label("Exchange (market data and orders)")
        val group = RadioGroup(this).apply { orientation = RadioGroup.HORIZONTAL }
        binance = RadioButton(this).apply { text = "Binance"; id = View.generateViewId() }
        bybit = RadioButton(this).apply { text = "Bybit"; id = View.generateViewId() }
        group.addView(binance)
        group.addView(bybit)
        group.check(if (Prefs.isBybit(this)) bybit.id else binance.id)
        col.addView(group)
        scanAll = switch("Bybit: scan ALL USDT perpetuals (best 6 analysed live)", Prefs.flag(this, "scan_all", true))

        label("Lead strategy (priority tie-breaker)")
        strategyNames = Prefs.strategies(this).let { all ->
            if (Prefs.strategy(this) in all) all else all + Prefs.strategy(this)
        }
        strategy = Spinner(this).apply {
            adapter = ArrayAdapter(
                this@SettingsActivity, android.R.layout.simple_spinner_dropdown_item,
                strategyNames.map { Prefs.strategyLabel(it) },
            )
            setSelection(strategyNames.indexOf(Prefs.strategy(this@SettingsActivity)).coerceAtLeast(0))
            col.addView(this)
        }

        label("Active strategies (run simultaneously)")
        label("Check every strategy to run at the same time. Each strategy tracks its own " +
              "independent live stats so you can compare them side-by-side.", small = true)
        val quickRow = LinearLayout(this).apply { orientation = LinearLayout.HORIZONTAL; setPadding(0, 8, 0, 8) }
        quickRow.addView(Button(this).apply {
            text = "Select all"
            setOnClickListener { strategyBoxes.values.forEach { it.isChecked = true } }
        })
        quickRow.addView(Button(this).apply {
            text = "Lead only"
            setOnClickListener {
                val lead = strategyNames[strategy.selectedItemPosition.coerceIn(0, strategyNames.lastIndex)]
                strategyBoxes.forEach { (name, box) -> box.isChecked = (name == lead) }
            }
        })
        col.addView(quickRow)

        val activeSet = Prefs.activeStrategies(this).toSet()
        strategyBoxes.clear()
        for (name in strategyNames) {
            val cb = CheckBox(this).apply {
                text = Prefs.strategyLabel(name)
                isChecked = name in activeSet
                textSize = 15f
                setPadding(0, 10, 0, 10)
            }
            strategyBoxes[name] = cb
            col.addView(cb)
        }

        multiLive = switch(
            "Trade ALL checked strategies live (symbol-locked)",
            Prefs.isMultiStrategyLive(this),
        )
        fastStart = switch(
            "Fast start from cached candles (skip 60m live wait)",
            Prefs.isFastStart(this),
        )
        label("Symbol-locked mode lets every checked strategy place live/demo orders while " +
              "preventing two strategies from colliding on the same coin. Turn off to trade " +
              "only the Lead strategy live while others shadow-trade.", small = true)

        label("Trading mode")
        demo = switch("Demo data (offline, synthetic market)", Prefs.flag(this, "demo", false))
        live = switch("LIVE trading (real orders)", Prefs.isLive(this))
        testnet = switch("Use the exchange TESTNET for live orders", Prefs.isTestnet(this))
        bybitDemo = switch("Bybit Demo Trading (api-demo.bybit.com)", Prefs.isBybitDemo(this))
        approval = switch("Ask me before every trade", Prefs.flag(this, "approval", false))
        label("Paper mode uses live prices and simulated fills. Live mode places real orders " +
              "(on Demo/Testnet unless you turn both off).", small = true)

        label("Binance API (futures, one-way mode)")
        key = field("API key", Prefs.get(this, "binance_key"))
        secret = field("API secret", Prefs.get(this, "binance_secret"), secretField = true)
        label("Only needed for live mode. Enable futures trading on the key, never withdrawals, " +
              "and restrict it to your IP if you can.", small = true)

        label("Bybit API (USDT perpetuals, one-way mode)")
        bybitKey = field("API key", Prefs.get(this, "bybit_key"))
        bybitSecret = field("API secret", Prefs.get(this, "bybit_secret"), secretField = true)
        label("Unified trading account. Contract trading permission only, no withdrawals.", small = true)

        label("Telegram alerts")
        tgToken = field("Bot token (from @BotFather)", Prefs.get(this, "telegram_token"), secretField = true)
        tgChat = field("Chat id", Prefs.get(this, "telegram_chat"))

        label("Pinned symbols (always analysed live)")
        symbols = field("BTCUSDT,ETHUSDT,SOLUSDT", Prefs.get(this, "symbols", "BTCUSDT,ETHUSDT,SOLUSDT"))

        col.addView(Button(this).apply {
            text = "Save and restart bot"
            setOnClickListener { save() }
        })
        col.addView(TextView(this).apply {
            text = "Version ${packageManager.getPackageInfo(packageName, 0).versionName}"
            textSize = 12f
            setPadding(0, 24, 0, 0)
            visibility = View.VISIBLE
        })

        // Android 15 draws edge-to-edge: pad by system bars, cutout and IME so controls never clip.
        val scroll = ScrollView(this).apply {
            setBackgroundColor(Color.WHITE)
            clipToPadding = false
            addView(col)
            setOnApplyWindowInsetsListener { v, insets ->
                if (Build.VERSION.SDK_INT >= 30) {
                    val bars = insets.getInsets(
                        WindowInsets.Type.systemBars()
                            or WindowInsets.Type.displayCutout()
                            or WindowInsets.Type.ime()
                    )
                    v.setPadding(bars.left, bars.top, bars.right, bars.bottom)
                } else {
                    @Suppress("DEPRECATION")
                    v.setPadding(
                        insets.systemWindowInsetLeft,
                        insets.systemWindowInsetTop,
                        insets.systemWindowInsetRight,
                        insets.systemWindowInsetBottom,
                    )
                }
                insets
            }
        }
        setContentView(scroll)
        styleSystemBars()
    }

    private fun styleSystemBars() {
        @Suppress("DEPRECATION")
        if (Build.VERSION.SDK_INT < 35) {
            window.statusBarColor = Color.WHITE
            window.navigationBarColor = Color.WHITE
        }
        if (Build.VERSION.SDK_INT >= 30) {
            val light = WindowInsetsController.APPEARANCE_LIGHT_STATUS_BARS or
                WindowInsetsController.APPEARANCE_LIGHT_NAVIGATION_BARS
            window.insetsController?.setSystemBarsAppearance(light, light)
        }
    }

    private fun save() {
        val wantsLive = live.isChecked && !demo.isChecked
        val onBybit = bybit.isChecked
        val missingKeys = if (onBybit) bybitKey.text.isBlank() || bybitSecret.text.isBlank()
                          else key.text.isBlank() || secret.text.isBlank()
        if (wantsLive && missingKeys) {
            val name = if (onBybit) "Bybit" else "Binance"
            Toast.makeText(this, "Live mode needs a $name API key and secret", Toast.LENGTH_LONG).show()
            return
        }
        val enteringLive = wantsLive && !Prefs.isLive(this)
        val isSimulated = testnet.isChecked || (onBybit && bybitDemo.isChecked)
        val leavingTestnetForReal = wantsLive && !isSimulated && (Prefs.isTestnet(this) || (onBybit && Prefs.isBybitDemo(this)))
        if (enteringLive || leavingTestnetForReal) {
            val confirm = EditText(this).apply { hint = "Type LIVE" }
            val name = if (onBybit) "Bybit" else "Binance"
            val where = when {
                onBybit && bybitDemo.isChecked -> "Bybit DEMO TRADING (api-demo.bybit.com)"
                testnet.isChecked -> "the $name TESTNET"
                else -> "your REAL $name account"
            }
            val title = if (!isSimulated) "Enable REAL-MONEY live trading?" else "Enable live trading?"
            AlertDialog.Builder(this)
                .setTitle(title)
                .setMessage("The bot will place orders on $where by itself. Type LIVE to confirm.")
                .setView(confirm)
                .setPositiveButton("Enable") { _, _ ->
                    if (confirm.text.toString().trim() == "LIVE") persist(true)
                    else Toast.makeText(this, "Not confirmed: settings not saved", Toast.LENGTH_LONG).show()
                }
                .setNegativeButton("Cancel", null)
                .show()
            return
        }
        persist(wantsLive)
    }

    private fun persist(liveMode: Boolean) {
        val lead = strategyNames[strategy.selectedItemPosition.coerceIn(0, strategyNames.lastIndex)]
        val checked = strategyBoxes.filterValues { it.isChecked }.keys.toList()
        val active = if (checked.isEmpty()) listOf(lead) else checked
        Prefs.save(this, mapOf(
            "mode" to if (liveMode) "live" else "paper",
            "testnet" to testnet.isChecked,
            "bybit_demo" to bybitDemo.isChecked,
            "approval" to approval.isChecked,
            "demo" to demo.isChecked,
            "venue" to if (bybit.isChecked) "bybit_linear" else "binance_usdm",
            "scan_all" to scanAll.isChecked,
            "bybit_key" to bybitKey.text.toString(),
            "bybit_secret" to bybitSecret.text.toString(),
            "binance_key" to key.text.toString(),
            "binance_secret" to secret.text.toString(),
            "telegram_token" to tgToken.text.toString(),
            "telegram_chat" to tgChat.text.toString(),
            "symbols" to symbols.text.toString(),
            "strategy" to lead,
            "active_strategies" to active.joinToString(","),
            "multi_strategy_live" to multiLive.isChecked,
            "fast_start_from_cache" to fastStart.isChecked,
        ))
        Prefs.writeOverrides(this)
        Toast.makeText(this, "Saved (${active.size} active). Restarting…", Toast.LENGTH_SHORT).show()
        TradingService.restart(this)
        val back = Intent(this, MainActivity::class.java)
            .addFlags(Intent.FLAG_ACTIVITY_CLEAR_TOP or Intent.FLAG_ACTIVITY_SINGLE_TOP)
            .putExtra(MainActivity.EXTRA_RESTARTING, true)
        startActivity(back)
        finish()
    }
}
