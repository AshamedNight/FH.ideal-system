import java.util.Properties

plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
}

// 版本号由 CI 的 tag 注入（v0.1.0 → 0.1.0）；本地出包用默认值。
// versionCode = major*10000 + minor*100 + patch，保证单调递增 ——
// 否则手机把新包当旧包，覆盖安装直接失败。
val versionFromCi = (System.getenv("APP_VERSION") ?: "").trim().removePrefix("v")
val appVersionName = if (versionFromCi.isEmpty()) "0.1.0" else versionFromCi
val versionParts = appVersionName.split(".").map { part ->
    part.filter { ch -> ch in '0'..'9' }.toIntOrNull()
}
// CI 直接给递增的 versionCode（github.run_number）。
// 只靠 versionName 推导是不够的：dev 包的 versionName 里 patch 段是文字，
// 推出来恒为 1 —— 每次构建 versionCode 都一样，系统就当同一个版本，
// 弹「已安装相同版本」而不是升级。这条路必须优先。
val versionCodeFromCi = (System.getenv("APP_VERSION_CODE") ?: "").trim().toIntOrNull()
val appVersionCode: Int = run {
    val fromCi = versionCodeFromCi
    if (fromCi != null && fromCi > 0) {
        fromCi
    } else {
        val major = versionParts.getOrNull(0)
        val minor = versionParts.getOrNull(1)
        val patch = versionParts.getOrNull(2)
        if (major != null && minor != null && patch != null) {
            (major * 10000 + minor * 100 + patch).coerceAtLeast(1)
        } else {
            1
        }
    }
}

// ---------------------------------------------------------------------------
// 不进仓库的本地值（问答助手的默认接口 / Key / 模型名）
//
// local.properties 已经在 .gitignore 里，是 Gradle 生态里放"只属于这台机器"的
// 东西的地方（sdk.dir 也在这儿）。CI 上没有这个文件，所以给环境变量留了后门。
//
// **为什么必须写成 `Properties()` 而不是 `java.util.Properties()`**：
// 在 Gradle Kotlin DSL 里，`java` 是 java/java-library 插件注册的**扩展访问器**，
// 不是包名 —— 写成 `java.util.Properties()` 编译器会把它读成"扩展上的 util 属性"，
// 报 `Unresolved reference: util`，然后连带 `load` 也解析不了。CI #151 就这么红的，
// 本地没 JDK 根本看不见。所以 import 一行，别在脚本里用 java.xxx 前缀。
// ---------------------------------------------------------------------------
val localProps = Properties().apply {
    val f = rootProject.file("local.properties")
    if (f.exists()) f.inputStream().use { load(it) }
}

/**
 * 取一个不该进仓库的值：local.properties 优先，环境变量兜底，都没有就是空串。
 *
 * 必须转义 `\` 和 `"` —— [com.android.build.api.dsl.DefaultConfig.buildConfigField]
 * 收的是**一段 Java 字面量的源码**，不是字符串本身。不转义时，地址里带个反斜杠
 * 就会把 build.gradle.kts 拼成非法代码，报错位置还在生成出来的 BuildConfig.java 里。
 */
fun localSecret(name: String): String {
    val raw = localProps.getProperty(name) ?: System.getenv(name) ?: ""
    return raw.trim().replace("\\", "\\\\").replace("\"", "\\\"")
}

android {
    namespace = "com.autoreply.app"
    compileSdk = 34

    // 签名密钥只在 CI 里经环境变量注入，仓库不放私钥。
    // 签名必须前后一致，否则每次升级都要先卸载 —— 卸载会清掉 SharedPreferences，
    // 用户的人设、词表、已回复记录一起没。
    signingConfigs {
        create("stable") {
            val ksFile = System.getenv("KEYSTORE_FILE").orEmpty().ifBlank { "testkey.p12" }
            val ksPass = System.getenv("KEYSTORE_PASS").orEmpty().ifBlank { "autoreply-test-2026" }
            val ksAlias = System.getenv("KEYSTORE_ALIAS").orEmpty().ifBlank { "autoreply" }
            storeFile = file(ksFile)
            storeType = "PKCS12"
            storePassword = ksPass
            keyAlias = ksAlias
            keyPassword = ksPass
        }
    }

    defaultConfig {
        applicationId = "com.autoreply.app"
        testInstrumentationRunner = "com.autoreply.app.P0DeviceChecks"
        minSdk = 26
        targetSdk = 34
        versionCode = appVersionCode
        versionName = appVersionName

        // ---- 问答助手的内置默认值 ----
        //
        // 从 local.properties（已被 .gitignore 忽略）或环境变量读，编译进 APK。
        // **不要把真 Key 写在这个文件里**：这个仓库是公开的，key 一提交就等于公开，
        // 而且 APK 里的字符串是明文，`unzip -p app.apk classes*.dex | strings` 十秒能捞出来。
        //
        // 所以只有两条路是安全的：
        //   1. 只在自己机器上出包 —— local.properties 里写三行，CI 出包时这里是空串，
        //      App 会回退到用户在设置页填的那套配置；
        //   2. 要"任何人装上都能用" —— key 放在你自己的中转服务端，App 里只放地址
        //      和一个能随时吊销的 token。
        //
        // 空串是**正常状态**，不是错误：App 的回退链是 设置页 → 这里 → 主模型配置。
        buildConfigField("String", "HELP_BASE_URL", "\"${localSecret("HELP_BASE_URL")}\"")
        buildConfigField("String", "HELP_API_KEY", "\"${localSecret("HELP_API_KEY")}\"")
        buildConfigField("String", "HELP_MODEL", "\"${localSecret("HELP_MODEL")}\"")
    }

    buildFeatures {
        // AGP 8 起 buildConfig 默认关。不开这个，上面三个 buildConfigField 会被
        // 静默忽略，编译到 AppConfig 引用 BuildConfig 时才报 Unresolved reference
        // —— 报错位置离真正的原因（少一行开关）很远。
        buildConfig = true
    }

    buildTypes {
        getByName("debug") {
            // Opt-in debug-only signing and package isolation for emulator checks.
            if (project.hasProperty("p0DeviceTest")) applicationIdSuffix = ".p0test"
            signingConfig = signingConfigs.getByName(if (project.hasProperty("p0DeviceTest")) "debug" else "stable")
        }
        getByName("release") {
            isMinifyEnabled = false
            signingConfig = signingConfigs.getByName("stable")
        }
    }

    // 离线评测专用覆盖：只有显式 EVAL_BUILD=1（或 -PevalBuild）才把
    // src/eval/assets 并进 debug assets —— 里面是一份 distribution.json enabled=false，
    // 让评测能填本地网关地址/Key。**默认 debug 包绝不能带它**：本地 build 出来的
    // debug 包会直接 publish 成分发包装到手机，带了它设置页就会退回「模型接口地址 /
    // 上报地址留空手填」（2026-12-22 #232/#233 线上回归）。
    val evalBuild = (System.getenv("EVAL_BUILD") ?: "").trim() == "1" || project.hasProperty("evalBuild")
    // Keep the side-by-side test app, keyboard and accessibility services distinguishable.
    if (project.hasProperty("p0DeviceTest")) {
        sourceSets.getByName("debug").res.srcDir(layout.projectDirectory.dir("src/p0DeviceTest/res"))
    }
    if (evalBuild) {
        sourceSets.getByName("debug").assets.srcDir(layout.projectDirectory.dir("src/eval/assets"))
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }

    kotlinOptions {
        jvmTarget = "17"
    }
}

dependencies { testImplementation("junit:junit:4.13.2") }

// 刻意零第三方依赖（不引 androidx / Compose / OkHttp / Gson）。
// 理由：每多一个依赖，CI 首次构建就多一处会坏的地方；而本项目需要的
// HTTP、JSON、Trie、通知，用系统 API + 手写几百行就能覆盖。
// 等骨架在 CI 上稳定出包之后，再按需引入。

// ---------------------------------------------------------------------------
// 人设工坊网页：构建时从 tools/ 复制进 assets
//
// 为什么不是复制一份提交进仓库：
// 这份 html 里的判据（表情带宽、情绪阈值、破功词表）和 Kotlin 侧是同一套，
// 已经在 tools/verify_studio_sync.py 里做三方对账了。如果仓库里再躺一份副本，
// 改了 tools 里那份、忘了改 assets 里那份，App 里打开的就是旧判据 —— 这类
// 漂移在语音指纹上已经踩过一次，代价是查了半天"为什么网页和 App 数字不一样"。
//
// 所以只留一个真源：tools/persona_studio.html。每次构建复制，硬盘上那份
// assets 副本是产物，进 .gitignore。
// ---------------------------------------------------------------------------
val studioHtml = rootProject.file("tools/persona_studio.html")
tasks.register<Copy>("syncStudioHtml") {
    from(studioHtml)
    into(layout.projectDirectory.dir("src/main/assets"))
    // 源文件不在就直接失败，而不是安静地出一个没有网页的包 ——
    // 那种包在手机上表现为"打开工坊一片空白"，而构建日志是绿的。
    if (!studioHtml.exists()) {
        error("找不到 ${studioHtml.absolutePath}，人设工坊会缺页面")
    }
}
tasks.matching { it.name == "preBuild" }.configureEach {
    dependsOn("syncStudioHtml")
}
