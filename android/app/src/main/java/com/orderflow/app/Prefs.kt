package com.orderflow.app

import android.content.Context
import android.content.SharedPreferences
import android.content.res.Configuration
import java.io.File
import java.security.SecureRandom

/**
 * User settings, kept in app-private storage (other apps cannot read it on a
 * non-rooted phone). Secrets are handed to the Python engine as environment
 * variables, never written into the YAML files.
 */
object Prefs {
    private const val NAME = "orderflow"
    const val API_PORT = 8765
    private val SYMBOL_RE = Regex("^[A-Z0-9]{3,20}$")

    val MANAGED_ENV_KEYS = listOf(
        "ORDERFLOW_API_TOKEN",
        "BINANCE_API_KEY",
        "BINANCE_API_SECRET",
        "BYBIT_API_KEY",
        "BYBIT_API_SECRET",
        "TELEGRAM_BOT_TOKEN",
        "TELEGRAM_CHAT_ID",
        "ORDERFLOW_ALLOW_LIVE",
        "GITHUB_TOKEN",
        "GITHUB_REPO",
    )

    private fun sp(ctx: Context): SharedPreferences = ctx.getSharedPreferences(NAME, Context.MODE_PRIVATE)

    fun token(ctx: Context): String {
        val p = sp(ctx)
        p.getString("api_token", null)?.let { return it }
        val bytes = ByteArray(24).also { SecureRandom().nextBytes(it) }
        val t = bytes.joinToString("") { "%02x".format(it) }
        p.edit().putString("api_token", t).apply()
        return t
    }

    fun get(ctx: Context, key: String, default: String = ""): String = sp(ctx).getString(key, default) ?: default
    fun flag(ctx: Context, key: String, default: Boolean): Boolean = sp(ctx).getBoolean(key, default)

    const val DEFAULT_SIZE_MIN = "5"
    const val DEFAULT_SIZE_MAX = "10"
    private const val SIZE_LIMIT = 100_000.0

    /** Order-value range in USD for fixed sizing, validated; null when invalid. */
    fun parseSizeRange(min: String, max: String): Pair<Double, Double>? {
        val lo = min.trim().toDoubleOrNull() ?: return null
        val hi = max.trim().toDoubleOrNull() ?: return null
        return if (lo > 0 && hi >= lo && hi <= SIZE_LIMIT) lo to hi else null
    }

    fun sizeRange(ctx: Context): Pair<Double, Double> =
        parseSizeRange(get(ctx, "size_min", DEFAULT_SIZE_MIN), get(ctx, "size_max", DEFAULT_SIZE_MAX))
            ?: (DEFAULT_SIZE_MIN.toDouble() to DEFAULT_SIZE_MAX.toDouble())

    fun save(ctx: Context, values: Map<String, Any>) {
        val e = sp(ctx).edit()
        for ((k, v) in values) {
            when (v) {
                is Boolean -> e.putBoolean(k, v)
                else -> e.putString(k, v.toString().trim())
            }
        }
        e.apply()
    }


    const val THEME_DARK = "dark"
    const val THEME_LIGHT = "light"
    const val THEME_SYSTEM = "system"

    fun theme(ctx: Context): String {
        val t = get(ctx, "theme", THEME_DARK)
        return if (t == THEME_LIGHT || t == THEME_SYSTEM) t else THEME_DARK
    }

    fun setTheme(ctx: Context, mode: String) {
        val clean = if (mode == THEME_LIGHT || mode == THEME_SYSTEM) mode else THEME_DARK
        save(ctx, mapOf("theme" to clean))
    }

    fun isDarkTheme(ctx: Context): Boolean = when (theme(ctx)) {
        THEME_LIGHT -> false
        THEME_SYSTEM -> (ctx.resources.configuration.uiMode and Configuration.UI_MODE_NIGHT_MASK) ==
            Configuration.UI_MODE_NIGHT_YES
        else -> true
    }

    fun isLive(ctx: Context) = get(ctx, "mode", "paper") == "live"
    fun isTestnet(ctx: Context) = flag(ctx, "testnet", true)
    fun isBybitDemo(ctx: Context) = flag(ctx, "bybit_demo", false)
    fun isBybit(ctx: Context) = get(ctx, "venue", "binance_usdm") == "bybit_linear"
    /** Paper, or live mode on an exchange's demo/testnet account: never real money. */
    fun isPractice(ctx: Context) = !isLive(ctx) ||
        (if (isBybit(ctx)) isTestnet(ctx) || isBybitDemo(ctx) else isTestnet(ctx))

    /** One-time (build 34): practice accounts with the one-order allowance off get $100, so
     *  BTC, ETH and SOL (one smallest order: about $90, $35, $15) can trade with $5-10
     *  orders. Those are the coins the backtests cover. Real-money accounts are untouched. */
    fun migrateLotCap(ctx: Context) {
        if (flag(ctx, "lot_cap_practice_v1", false)) return
        val cur = get(ctx, "lot_cap", "0").trim().toDoubleOrNull() ?: 0.0
        if (isPractice(ctx) && cur == 0.0) save(ctx, mapOf("lot_cap" to "100"))
        save(ctx, mapOf("lot_cap_practice_v1" to true))
    }
    fun isMultiStrategyLive(ctx: Context) = flag(ctx, "multi_strategy_live", true)
    fun isFastStart(ctx: Context) = flag(ctx, "fast_start_from_cache", true)

    fun symbols(ctx: Context): List<String> =
        get(ctx, "symbols", "BTCUSDT,ETHUSDT,SOLUSDT").split(",")
            .map { it.trim().uppercase() }.filter { SYMBOL_RE.matches(it) }.distinct()

    /** Environment for the Python process (read before the engine imports its config). */
    fun env(ctx: Context): Map<String, String> {
        val out = mutableMapOf("ORDERFLOW_API_TOKEN" to token(ctx))
        get(ctx, "binance_key").takeIf { it.isNotEmpty() }?.let { out["BINANCE_API_KEY"] = it }
        get(ctx, "binance_secret").takeIf { it.isNotEmpty() }?.let { out["BINANCE_API_SECRET"] = it }
        get(ctx, "bybit_key").takeIf { it.isNotEmpty() }?.let { out["BYBIT_API_KEY"] = it }
        get(ctx, "bybit_secret").takeIf { it.isNotEmpty() }?.let { out["BYBIT_API_SECRET"] = it }
        get(ctx, "telegram_token").takeIf { it.isNotEmpty() }?.let { out["TELEGRAM_BOT_TOKEN"] = it }
        get(ctx, "telegram_chat").takeIf { it.isNotEmpty() }?.let { out["TELEGRAM_CHAT_ID"] = it }
        get(ctx, "github_token").takeIf { it.isNotEmpty() }?.let { out["GITHUB_TOKEN"] = it }
        get(ctx, "github_repo").takeIf { it.isNotEmpty() }?.let { out["GITHUB_REPO"] = it }
        if (isLive(ctx)) out["ORDERFLOW_ALLOW_LIVE"] = "yes"
        return out
    }

    fun configDir(ctx: Context) = File(ctx.filesDir, "config")
    fun dataDir(ctx: Context) = File(ctx.filesDir, "data")
    fun overridesFile(ctx: Context) = File(configDir(ctx), "overrides.yaml")

    /** Copy the bundled config (assets/config, with sub-folders such as profiles/) to app
     *  storage, refreshing it on every start. */
    fun installConfig(ctx: Context) {
        dataDir(ctx).mkdirs()
        copyAssets(ctx, "config", configDir(ctx))
    }

    private fun copyAssets(ctx: Context, path: String, dest: File) {
        dest.mkdirs()
        for (name in ctx.assets.list(path) ?: emptyArray()) {
            val child = "$path/$name"
            if (!ctx.assets.list(child).isNullOrEmpty()) {
                copyAssets(ctx, child, File(dest, name))
            } else {
                ctx.assets.open(child).use { input -> File(dest, name).outputStream().use { input.copyTo(it) } }
            }
        }
    }

    const val STANDARD_STRATEGY = "standard"
    private val PROFILE_RE = Regex("^[a-z0-9_]{1,40}$")

    /** Strategies: the standard one plus every profile bundled in assets/config/profiles. */
    fun strategies(ctx: Context): List<String> =
        listOf(STANDARD_STRATEGY) + (ctx.assets.list("config/profiles") ?: emptyArray())
            .filter { it.endsWith(".yaml") }.map { it.removeSuffix(".yaml") }
            .filter { PROFILE_RE.matches(it) }.sorted()

    fun strategyLabel(name: String): String = when (name) {
        STANDARD_STRATEGY -> "Standard (score-based)"
        "deep_sweep" -> "Deep sweep only"
        "mle2_maker" -> "MLE 2.0 Maker (Post-Only + Asia skip)"
        "conservative" -> "Conservative (strict R:R)"
        "active_reversal" -> "Active reversal"
        "fast_test" -> "Fast test (demo/paper)"
        "absorption" -> "Absorption at the low (no real money)"
        "exhaustion" -> "Exhaustion at the low (no real money)"
        "delta_divergence" -> "Delta divergence (no real money)"
        "value_reclaim" -> "Value reclaim (no real money)"
        "gamma_support" -> "Gamma support, BTC/ETH (no real money)"
        "seven_day_low" -> "7-day lows only (no real money)"
        "confluence" -> "Confluence (no real money)"
        "deep_sweep_absorption" -> "Deep sweep + absorption (no real money)"
        "buying_tail" -> "Buying tail (no real money)"
        "quick_exit" -> "Quick exit (no real money)"
        "confirmed_turn" -> "Wait for the turn (no real money)"
        "trend_days" -> "Trend days only (no real money)"
        "deep_sweep_limit" -> "Deep sweep, limit entry (no real money)"
        else -> name.replace('_', ' ').replaceFirstChar { it.uppercase() }
    }

    fun strategy(ctx: Context): String {
        val s = get(ctx, "strategy", STANDARD_STRATEGY)
        return if (s == STANDARD_STRATEGY || PROFILE_RE.matches(s)) s else STANDARD_STRATEGY
    }

    /** Strategies checked to run simultaneously (defaults to all bundled strategies). */
    fun activeStrategies(ctx: Context): List<String> {
        val all = strategies(ctx)
        val raw = get(ctx, "active_strategies", "")
        if (raw.isBlank()) return all
        val picked = raw.split(",")
            .map { it.trim() }
            .filter { it == STANDARD_STRATEGY || PROFILE_RE.matches(it) }
            .distinct()
        // Strategies added by an app update since the user last saved Settings start active.
        // Saves from before "known_strategies" existed knew exactly the original set.
        val known = get(ctx, "known_strategies", "").split(",").map { it.trim() }.filter { it.isNotEmpty() }
            .toSet().ifEmpty { LEGACY_KNOWN_STRATEGIES }
        val added = all.filter { it !in known && it !in picked }
        val active = picked + added
        return if (active.isEmpty()) listOf(strategy(ctx)) else active
    }

    /** The strategies that existed before the app started remembering this (build 26). */
    private val LEGACY_KNOWN_STRATEGIES = setOf(
        "standard", "active_reversal", "conservative", "deep_sweep", "fast_test", "mle2_maker",
        "absorption", "exhaustion", "delta_divergence", "value_reclaim", "gamma_support",
    )

    /** Remember which strategies existed when the user saved, so later ones auto-activate. */
    fun knownStrategiesValue(ctx: Context): String = strategies(ctx).joinToString(",")

    /** The user's choices, layered over settings.yaml by the engine. */
    fun writeOverrides(ctx: Context) {
        migrateLotCap(ctx)
        val symbols = symbols(ctx).joinToString(", ")
        val venue = if (isBybit(ctx)) "bybit_linear" else "binance_usdm"
        val other = if (isBybit(ctx)) "binance_usdm" else "bybit_linear"
        val testnet = isTestnet(ctx)
        val bybitDemo = isBybitDemo(ctx)
        val active = activeStrategies(ctx).joinToString(", ")
        val yaml = buildString {
            appendLine("# Written by the app's settings screen. Edits here are overwritten.")
            appendLine("app: {mode: ${if (isLive(ctx)) "live" else "paper"}}")
            appendLine("execution: {binance: {use_testnet: $testnet}, bybit: {use_testnet: $testnet, use_demo_trading: $bybitDemo}}")
            val (sizeMin, sizeMax) = sizeRange(ctx)
            val lotCap = get(ctx, "lot_cap", "0").trim().toDoubleOrNull()?.takeIf { it >= 0 && it <= 100_000 } ?: 0.0
            if (flag(ctx, "fixed_size", true)) {
                appendLine("risk: {sizing: fixed_notional, fixed_notional_min_usd: $sizeMin, fixed_notional_max_usd: $sizeMax, fixed_notional_lot_cap_usd: $lotCap}")
            } else {
                appendLine("risk: {sizing: risk_pct}")
            }
            appendLine("runtime:")
            appendLine("  venue: $venue")
            appendLine("  require_approval: ${flag(ctx, "approval", false)}")
            appendLine("  feed: ${if (flag(ctx, "demo", false)) "synthetic" else "binance"}")
            appendLine("  api_port: $API_PORT")
            appendLine("  strategy: ${strategy(ctx)}")
            appendLine("  arena_enabled: true")
            appendLine("  multi_strategy_live: ${isMultiStrategyLive(ctx)}")
            appendLine("  fast_start_from_cache: ${isFastStart(ctx)}")
            appendLine("  arena_strategies: [$active]")
            appendLine("screener: {enabled: ${flag(ctx, "scan_all", true)}}")
            appendLine("universe:")
            appendLine("  - {venue: $venue, symbols: [$symbols]}")
            appendLine("  - {venue: $other, symbols: []}")
        }
        configDir(ctx).mkdirs()
        overridesFile(ctx).writeText(yaml)
    }
}
