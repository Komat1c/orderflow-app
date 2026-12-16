package com.orderflow.app

import android.app.Activity
import android.app.AlertDialog
import android.content.Intent
import android.content.res.ColorStateList
import android.graphics.Color
import android.graphics.drawable.GradientDrawable
import android.os.Build
import android.os.Bundle
import android.text.InputType
import android.view.View
import android.view.ViewGroup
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
 * Keys, theme, alerts, multi-strategy selection and mode. Saving restarts the engine
 * in-process so it picks up the changes. Live trading and leaving testnet/demo for real
 * funds both require explicit typed confirmation.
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
    private lateinit var themeDark: RadioButton
    private lateinit var themeSystem: RadioButton
    private lateinit var themeLight: RadioButton
    private lateinit var scanAll: Switch
    private lateinit var fixedSize: Switch
    private lateinit var sizeMin: EditText
    private lateinit var sizeMax: EditText
    private lateinit var lotCap: EditText
    private lateinit var strategy: Spinner
    private lateinit var multiLive: Switch
    private lateinit var fastStart: Switch
    private lateinit var strategyNames: List<String>
    private val strategyBoxes = linkedMapOf<String, CheckBox>()
    private lateinit var bybitKey: EditText
    private lateinit var bybitSecret: EditText
    private lateinit var ghToken: EditText
    private lateinit var ghRepo: EditText

    private var darkMode: Boolean = true

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        darkMode = Prefs.isDarkTheme(this)

        val bg = if (darkMode) Color.parseColor("#0D1016") else Color.parseColor("#F4F6F9")
        val cardBg = if (darkMode) Color.parseColor("#161B24") else Color.WHITE
        val fg = if (darkMode) Color.parseColor("#F1F5F9") else Color.parseColor("#111827")
        val muted = if (darkMode) Color.parseColor("#94A3B8") else Color.parseColor("#64748B")
        val accent = if (darkMode) Color.parseColor("#38BDF8") else Color.parseColor("#2563EB")
        val accentFg = if (darkMode) Color.parseColor("#0B1120") else Color.WHITE
        val line = if (darkMode) Color.parseColor("#262E3D") else Color.parseColor("#CBD5E1")
        val tint = ColorStateList.valueOf(accent)

        fun roundedBg(fill: Int, stroke: Int = line): GradientDrawable = GradientDrawable().apply {
            setColor(fill)
            cornerRadius = 22f
            setStroke(2, stroke)
        }

        val col = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(40, 28, 40, 64)
        }

        fun label(text: String, small: Boolean = false) = col.addView(TextView(this).apply {
            this.text = text
            textSize = if (small) 13f else 15.5f
            setTextColor(if (small) muted else fg)
            if (!small) setTypeface(null, android.graphics.Typeface.BOLD)
            setPadding(0, if (small) 4 else 28, 0, 6)
        })

        fun field(hint: String, value: String, secretField: Boolean = false) = EditText(this).apply {
            this.hint = hint
            setText(value)
            setTextColor(fg)
            setHintTextColor(muted)
            background = roundedBg(cardBg)
            setPadding(28, 22, 28, 22)
            isSingleLine = true
            inputType = if (secretField) InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_PASSWORD
                        else InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_FLAG_NO_SUGGESTIONS
            val lp = LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT,
                LinearLayout.LayoutParams.WRAP_CONTENT,
            ).apply { bottomMargin = 14 }
            col.addView(this, lp)
        }

        fun switch(text: String, on: Boolean) = Switch(this).apply {
            this.text = text
            isChecked = on
            textSize = 15f
            setTextColor(fg)
            setPadding(0, 14, 0, 14)
            col.addView(this)
        }

        fun styledBtn(text: String, primary: Boolean = false): Button = Button(this).apply {
            this.text = text
            isAllCaps = false
            setTextColor(if (primary) accentFg else fg)
            background = roundedBg(if (primary) accent else cardBg, if (primary) accent else line)
            setPadding(32, 18, 32, 18)
        }

        fun radio(text: String): RadioButton = RadioButton(this).apply {
            this.text = text
            id = View.generateViewId()
            setTextColor(fg)
            buttonTintList = tint
            setPadding(8, 8, 24, 8)
        }

        label("Appearance")
        val themeGroup = RadioGroup(this).apply { orientation = RadioGroup.HORIZONTAL }
        themeDark = radio("Dark")
        themeSystem = radio("System")
        themeLight = radio("Light")
        themeGroup.addView(themeDark)
        themeGroup.addView(themeSystem)
        themeGroup.addView(themeLight)
        themeGroup.check(
            when (Prefs.theme(this)) {
                Prefs.THEME_LIGHT -> themeLight.id
                Prefs.THEME_SYSTEM -> themeSystem.id
                else -> themeDark.id
            }
        )
        col.addView(themeGroup)
        label("Applies to the dashboard, Settings screen, and Android system bars.", small = true)

        label("Exchange (market data and orders)")
        val group = RadioGroup(this).apply { orientation = RadioGroup.HORIZONTAL }
        binance = radio("Binance")
        bybit = radio("Bybit")
        group.addView(binance)
        group.addView(bybit)
        group.check(if (Prefs.isBybit(this)) bybit.id else binance.id)
        col.addView(group)
        scanAll = switch("Bybit: scan ALL USDT perpetuals (best 6 analysed live)", Prefs.flag(this, "scan_all", true))

        label("Order size")
        fixedSize = switch("Fixed order value per trade (instead of 0.5% risk)", Prefs.flag(this, "fixed_size", true))
        sizeMin = field("Smallest order, USD", Prefs.get(this, "size_min", Prefs.DEFAULT_SIZE_MIN)).apply {
            inputType = InputType.TYPE_CLASS_NUMBER or InputType.TYPE_NUMBER_FLAG_DECIMAL
        }
        sizeMax = field("Largest order, USD", Prefs.get(this, "size_max", Prefs.DEFAULT_SIZE_MAX)).apply {
            inputType = InputType.TYPE_CLASS_NUMBER or InputType.TYPE_NUMBER_FLAG_DECIMAL
        }
        lotCap = field("Allow one smallest order up to, USD (0 = off)", Prefs.get(this, "lot_cap", "0")).apply {
            inputType = InputType.TYPE_CLASS_NUMBER or InputType.TYPE_NUMBER_FLAG_DECIMAL
        }
        label(
            "Each order is worth between these amounts: the smallest for a setup that just " +
            "qualifies, the largest for the best setups. A stop-out loses only part of it. " +
            "Never below the exchange minimum (5 USDT on Bybit). Some coins can't be traded " +
            "that small: one lot of BTC is about \$90, ETH \$30-40, SOL \$15. Those are skipped " +
            "unless the one-order allowance covers them. Off = size each trade so a stop-out " +
            "loses 0.5% of the account.",
            small = true,
        )

        label("Lead strategy (priority tie-breaker)")
        strategyNames = Prefs.strategies(this).let { all ->
            if (Prefs.strategy(this) in all) all else all + Prefs.strategy(this)
        }
        val labels = strategyNames.map { Prefs.strategyLabel(it) }
        val spinnerAdapter = object : ArrayAdapter<String>(
            this, android.R.layout.simple_spinner_dropdown_item, labels
        ) {
            override fun getView(pos: Int, cv: View?, parent: ViewGroup): View {
                val v = super.getView(pos, cv, parent) as TextView
                v.setTextColor(fg)
                return v
            }
            override fun getDropDownView(pos: Int, cv: View?, parent: ViewGroup): View {
                val v = super.getDropDownView(pos, cv, parent) as TextView
                v.setTextColor(fg)
                v.setBackgroundColor(cardBg)
                return v
            }
        }
        strategy = Spinner(this).apply {
            adapter = spinnerAdapter
            background = roundedBg(cardBg)
            setPadding(20, 12, 20, 12)
            setSelection(strategyNames.indexOf(Prefs.strategy(this@SettingsActivity)).coerceAtLeast(0))
            col.addView(this)
        }

        label("Active strategies (run simultaneously)")
        label(
            "Check every strategy to run at the same time. Each strategy tracks its own " +
            "independent live stats so you can compare them side-by-side.",
            small = true,
        )
        val quickRow = LinearLayout(this).apply { orientation = LinearLayout.HORIZONTAL; setPadding(0, 8, 0, 8) }
        quickRow.addView(
            styledBtn("Select all").apply {
                setOnClickListener { strategyBoxes.values.forEach { it.isChecked = true } }
            },
            LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.WRAP_CONTENT,
                LinearLayout.LayoutParams.WRAP_CONTENT,
            ).apply { rightMargin = 16 },
        )
        quickRow.addView(
            styledBtn("Lead only").apply {
                setOnClickListener {
                    val lead = strategyNames[strategy.selectedItemPosition.coerceIn(0, strategyNames.lastIndex)]
                    strategyBoxes.forEach { (name, box) -> box.isChecked = (name == lead) }
                }
            },
        )
        col.addView(quickRow)

        val activeSet = Prefs.activeStrategies(this).toSet()
        strategyBoxes.clear()
        for (name in strategyNames) {
            val cb = CheckBox(this).apply {
                text = Prefs.strategyLabel(name)
                isChecked = name in activeSet
                textSize = 15f
                setTextColor(fg)
                buttonTintList = tint
                setPadding(8, 10, 8, 10)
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
        label(
            "Symbol-locked mode lets every checked strategy place live/demo orders while " +
            "preventing two strategies from colliding on the same coin. Turn off to trade " +
            "only the Lead strategy live while others shadow-trade.",
            small = true,
        )

        label("Trading mode")
        demo = switch("Demo data (offline, synthetic market)", Prefs.flag(this, "demo", false))
        live = switch("LIVE trading (real orders)", Prefs.isLive(this))
        testnet = switch("Use the exchange TESTNET for live orders", Prefs.isTestnet(this))
        bybitDemo = switch("Bybit Demo Trading (api-demo.bybit.com)", Prefs.isBybitDemo(this))
        approval = switch("Ask me before every trade", Prefs.flag(this, "approval", false))
        label(
            "Paper mode uses live prices and simulated fills. Live mode places real orders " +
            "(on Demo/Testnet unless you turn both off).",
            small = true,
        )

        label("Binance API (futures, one-way mode)")
        key = field("API key", Prefs.get(this, "binance_key"))
        secret = field("API secret", Prefs.get(this, "binance_secret"), secretField = true)
        label(
            "Only needed for live mode. Enable futures trading on the key, never withdrawals, " +
            "and restrict it to your IP if you can.",
            small = true,
        )

        label("Bybit API (USDT perpetuals, one-way mode)")
        bybitKey = field("API key", Prefs.get(this, "bybit_key"))
        bybitSecret = field("API secret", Prefs.get(this, "bybit_secret"), secretField = true)
        label("Unified trading account. Contract trading permission only, no withdrawals.", small = true)

        label("Telegram alerts")
        tgToken = field("Bot token (from @BotFather)", Prefs.get(this, "telegram_token"), secretField = true)
        tgChat = field("Chat id", Prefs.get(this, "telegram_chat"))

        label("GitHub (real-data backtests)")
        ghToken = field("Fine-grained token", Prefs.get(this, "github_token"), secretField = true)
        ghRepo = field("owner/repo", Prefs.get(this, "github_repo", "Komat1c/orderflow-app"))
        label(
            "Lets the Backtest tab run the real-trade backtest on GitHub and show its report. " +
            "Create a fine-grained token for this repository only, with Actions: read and write " +
            "and Contents: read.",
            small = true,
        )

        label("Pinned symbols (always analysed live)")
        symbols = field("BTCUSDT,ETHUSDT,SOLUSDT", Prefs.get(this, "symbols", "BTCUSDT,ETHUSDT,SOLUSDT"))

        val saveBtn = styledBtn("Save and restart bot", primary = true).apply {
            setOnClickListener { save() }
        }
        col.addView(
            saveBtn,
            LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT,
                LinearLayout.LayoutParams.WRAP_CONTENT,
            ).apply { topMargin = 20 },
        )
        col.addView(TextView(this).apply {
            text = "Version ${packageManager.getPackageInfo(packageName, 0).versionName}"
            textSize = 12f
            setTextColor(muted)
            setPadding(0, 24, 0, 0)
            visibility = View.VISIBLE
        })

        // Android 15 draws edge-to-edge: pad by system bars, cutout and IME so controls never clip.
        val scroll = ScrollView(this).apply {
            setBackgroundColor(bg)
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
        styleSystemBars(bg)
    }

    private fun styleSystemBars(bg: Int) {
        @Suppress("DEPRECATION")
        if (Build.VERSION.SDK_INT < 35) {
            window.statusBarColor = bg
            window.navigationBarColor = bg
        }
        if (Build.VERSION.SDK_INT >= 30) {
            val light = WindowInsetsController.APPEARANCE_LIGHT_STATUS_BARS or
                WindowInsetsController.APPEARANCE_LIGHT_NAVIGATION_BARS
            window.insetsController?.setSystemBarsAppearance(if (darkMode) 0 else light, light)
        }
    }

    private fun selectedTheme(): String = when {
        themeLight.isChecked -> Prefs.THEME_LIGHT
        themeSystem.isChecked -> Prefs.THEME_SYSTEM
        else -> Prefs.THEME_DARK
    }

    private fun save() {
        if (fixedSize.isChecked && Prefs.parseSizeRange(sizeMin.text.toString(), sizeMax.text.toString()) == null) {
            Toast.makeText(this, "Order size: enter two amounts, smallest first (e.g. 5 and 10)", Toast.LENGTH_LONG).show()
            return
        }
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
            val dialogTheme = if (darkMode) android.R.style.Theme_DeviceDefault_Dialog_Alert
                              else android.R.style.Theme_DeviceDefault_Light_Dialog_Alert
            AlertDialog.Builder(this, dialogTheme)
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
            "theme" to selectedTheme(),
            "mode" to if (liveMode) "live" else "paper",
            "testnet" to testnet.isChecked,
            "bybit_demo" to bybitDemo.isChecked,
            "approval" to approval.isChecked,
            "demo" to demo.isChecked,
            "venue" to if (bybit.isChecked) "bybit_linear" else "binance_usdm",
            "scan_all" to scanAll.isChecked,
            "fixed_size" to fixedSize.isChecked,
            "size_min" to sizeMin.text.toString().trim(),
            "size_max" to sizeMax.text.toString().trim(),
            "lot_cap" to lotCap.text.toString().trim(),
            "known_strategies" to Prefs.knownStrategiesValue(this),
            "bybit_key" to bybitKey.text.toString(),
            "bybit_secret" to bybitSecret.text.toString(),
            "binance_key" to key.text.toString(),
            "binance_secret" to secret.text.toString(),
            "telegram_token" to tgToken.text.toString(),
            "telegram_chat" to tgChat.text.toString(),
            "github_token" to ghToken.text.toString().trim(),
            "github_repo" to ghRepo.text.toString().trim(),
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
