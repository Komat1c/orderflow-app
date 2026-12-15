plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
    id("com.chaquo.python")
}

val buildNumber = (System.getenv("GITHUB_RUN_NUMBER") ?: "1").toInt()

android {
    namespace = "com.orderflow.app"
    compileSdk = 35

    defaultConfig {
        applicationId = "com.orderflow.app"
        minSdk = 26
        targetSdk = 35
        versionCode = buildNumber
        versionName = "0.1.$buildNumber"
        ndk {
            // Phones are arm64; x86_64 lets it run in the Android emulator too.
            abiFilters += listOf("arm64-v8a", "x86_64")
        }
    }

    // One fixed debug key (android/debug.keystore) so every CI build installs as an
    // update over the previous one instead of requiring an uninstall (which would wipe
    // the bot's trade history). Keep the repository private.
    signingConfigs {
        getByName("debug") {
            storeFile = file("../debug.keystore")
            storePassword = "android"
            keyAlias = "androiddebugkey"
            keyPassword = "android"
        }
    }
    buildTypes {
        getByName("debug") {
            signingConfig = signingConfigs.getByName("debug")
        }
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
    kotlinOptions {
        jvmTarget = "17"
    }

    sourceSets {
        getByName("main") {
            assets.srcDir("build/generated/configAssets")
        }
    }
}

// The repo's config/ folder (settings.yaml, instruments.yaml, news_calendar.yaml) ships
// inside the APK as assets/config and is copied to app storage at start-up.
val copyConfig by tasks.registering(Copy::class) {
    from(rootDir.resolve("../config"))
    into(layout.buildDirectory.dir("generated/configAssets/config"))
}
tasks.named("preBuild") { dependsOn(copyConfig) }

chaquopy {
    defaultConfig {
        version = "3.13"
        System.getenv("CHAQUOPY_BUILD_PYTHON")?.let { buildPython(it) }
        pip {
            // Pure-Python dependencies only (see src/orderflow/core/schema.py for why).
            install("pyyaml")
            install("sortedcontainers")
            install("websockets")
            install("httpx")
            install("tzdata")
        }
        // The dashboard's static files are read from disk via __file__.
        extractPackages("orderflow")
    }
    sourceSets {
        getByName("main") {
            srcDir("../../src")
        }
    }
}
