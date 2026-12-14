import java.util.Properties

plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
    id("com.chaquo.python")
}

// 统一解析签名密钥(优先级: 环境变量/CI Secret -> android/keystore.properties -> 本机 ~/.android/debug.keystore),
// 确保本地构建与 GitHub Actions 构建产物使用完全一致的签名证书, 避免覆盖安装更新时提示"签名不一致".
val ksPropsFile = rootProject.file("keystore.properties")
val ksProps = Properties().apply {
    if (ksPropsFile.isFile) {
        ksPropsFile.inputStream().use { load(it) }
    }
}
val envStorePath = System.getenv("ANDROID_KEYSTORE_PATH")?.trim().orEmpty()
val propStorePath = ksProps.getProperty("storeFile")?.trim().orEmpty()
val defaultDebugKs = file("${System.getProperty("user.home")}/.android/debug.keystore")
val resolvedStoreFile: File? = when {
    envStorePath.isNotEmpty() -> file(envStorePath)
    propStorePath.isNotEmpty() -> rootProject.file(propStorePath)
    defaultDebugKs.isFile -> defaultDebugKs
    else -> null
}
val resolvedStorePassword = System.getenv("ANDROID_KEYSTORE_PASSWORD")?.takeIf { it.isNotEmpty() }
    ?: ksProps.getProperty("storePassword")?.takeIf { it.isNotEmpty() }
    ?: "android"
val resolvedKeyAlias = System.getenv("ANDROID_KEY_ALIAS")?.takeIf { it.isNotEmpty() }
    ?: ksProps.getProperty("keyAlias")?.takeIf { it.isNotEmpty() }
    ?: "androiddebugkey"
val resolvedKeyPassword = System.getenv("ANDROID_KEY_PASSWORD")?.takeIf { it.isNotEmpty() }
    ?: ksProps.getProperty("keyPassword")?.takeIf { it.isNotEmpty() }
    ?: "android"

android {
    namespace = "com.musichub.app"
    compileSdk = 34

    defaultConfig {
        applicationId = "com.musichub.app"
        minSdk = 24
        targetSdk = 34
        // versionCode 保持单调递增以便覆盖安装(与展示用的 versionName 分开)
        versionCode = 125
        versionName = "1.0.2.44"
        // Chaquopy 需要为每个 ABI 打包 libpython; 只保留常见架构以减小体积
        ndk {
            abiFilters += listOf("arm64-v8a", "armeabi-v7a", "x86_64")
        }
    }

    signingConfigs {
        if (resolvedStoreFile != null && resolvedStoreFile.isFile) {
            create("galaxveil") {
                storeFile = resolvedStoreFile
                storePassword = resolvedStorePassword
                keyAlias = resolvedKeyAlias
                keyPassword = resolvedKeyPassword
                enableV1Signing = true
                enableV2Signing = true
            }
        }
    }

    buildTypes {
        val unifiedSigning = signingConfigs.findByName("galaxveil")
        debug {
            if (unifiedSigning != null) {
                signingConfig = unifiedSigning
            }
        }
        release {
            isMinifyEnabled = false
            proguardFiles(
                getDefaultProguardFile("proguard-android-optimize.txt"),
                "proguard-rules.pro"
            )
            if (unifiedSigning != null) {
                signingConfig = unifiedSigning
            }
        }
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }

    kotlinOptions {
        jvmTarget = "17"
    }

    // 产物命名带版本号: Galaxveil-<版本>-<variant>.apk, 便于区分每次更新
    applicationVariants.all {
        val variantName = name
        val version = defaultConfig.versionName ?: "dev"
        outputs.all {
            (this as com.android.build.gradle.internal.api.BaseVariantOutputImpl)
                .outputFileName = "Galaxveil-$version-$variantName.apk"
        }
    }
}

// 构建期把仓库根目录唯一的 sources/ 与 web/ 暂存到 build 目录再交给 Chaquopy,
// android 工程内不再保存副本(改共享代码只需改根目录那一份)。
val stagedPython = layout.buildDirectory.dir("generated/python-shared")

val stageSharedPython = tasks.register<Sync>("stageSharedPython") {
    from(rootProject.file("../sources")) { into("sources") }
    from(rootProject.file("../web")) { into("web") }
    from(rootProject.file("../web-android")) { into("web-android") }
    into(stagedPython)
}

tasks.named("preBuild") { dependsOn(stageSharedPython) }
tasks.matching { it.name.contains("Python") && !it.name.startsWith("stage") }
    .configureEach { dependsOn(stageSharedPython) }

chaquopy {
    defaultConfig {
        // 与 sources/ 代码兼容的 CPython 版本(audioop 等在 3.11 可用)
        version = "3.11"
    }
    sourceSets {
        getByName("main") {
            srcDir(stagedPython.get().asFile)
        }
    }
}
