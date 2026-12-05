pluginManagement {
    repositories {
        google()
        mavenCentral()
        gradlePluginPortal()
    }
}

dependencyResolutionManagement {
    repositoriesMode.set(RepositoriesMode.FAIL_ON_PROJECT_REPOS)
    repositories {
        google()
        mavenCentral()
    }
}

rootProject.name = "AutoReply"
include(":app")

// 沙盒假平台。只出 debug、不进分发 —— 它存在的唯一目的是在真机上把主 App 的
// 链路跑通，不用拿真号去试「代发」这种会被风控的动作。
include(":mockplatform")
