plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
}

// 假平台（沙盒）。**不进分发**，只为在真机上把主 App 的链路跑通，
// 不用拿真号去试「代发」这种会被风控的动作。
//
// 为什么用两个 flavor 而不是两个模块：
//   跨平台切换的判据是「包名不同」，所以必须是两个**能同时装**的 APK。
//   flavor 给两个 applicationId 就够，代码一份 —— 两份代码会漂。
//
// 为什么只出 debug：它是个测试工具，debug 签名（自动生成的那把）就能装，
// 不用碰主 App 的固定签名。分发的是主 App，这个永远不进 Release。
android {
    namespace = "com.mock.chat"
    compileSdk = 34

    defaultConfig {
        minSdk = 26
        targetSdk = 34
        versionCode = 1
        versionName = "1.0"
    }

    flavorDimensions += "plat"
    productFlavors {
        // A：仿爱聊形状 —— 左右气泡 id 直接以 left_/right_ 开头，
        //    发送按钮有明确 id，走 profiles.json 里的 send 选择器。
        create("chatA") {
            dimension = "plat"
            applicationId = "com.mock.chat.a"
            resValue("string", "app_name", "假平台A")
        }
        // B：仿他趣形状 —— 所有 id 换了名字，发送按钮**不给 id**，
        //    文案是「发送(1)」，专门压 findSendButton 的语义兜底与排除词；
        //    「下一个未读」只给 contentDescription，压 contentDescContains 那条路。
        create("chatB") {
            dimension = "plat"
            applicationId = "com.mock.chat.b"
            resValue("string", "app_name", "假平台B")
        }
        // C：Soul（真实 dump 重建场景）—— 用真平台的包名，这样主 App 的
        //    cn.soulapp.android profile 能直接在这台假 Soul 上跑通读消息/填草稿。
        //    只用于本机验证（不登记进 local-dev 的默认安装列表）。
        create("chatSoul") {
            dimension = "plat"
            applicationId = "cn.soulapp.android"
            resValue("string", "app_name", "假Soul")
        }
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }

    kotlinOptions {
        jvmTarget = "17"
    }
}

// 零第三方依赖，和主 App 同一条约束：这个模块只该用到 android.* + org.json。
