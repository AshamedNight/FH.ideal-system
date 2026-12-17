package com.autoreply.app

import android.app.Application
import com.autoreply.app.core.AddressDiscovery
import com.autoreply.app.core.AppConfig
import com.autoreply.app.core.diag.Diag

/**
 * 进程起来后的第一件事：挂崩溃兜底、补一次安装回执、把上次没送出去的现场包补传。
 *
 * 为什么放在 Application 而不是 MainActivity：
 *  - 崩溃兜底越晚挂，越可能错过「一启动就崩」那一种（恰恰是最需要现场的一种）；
 *  - 安装回执不该等用户点开界面 —— 推送出去之后「装了没配 Key」的人在后台
 *    必须存在，否则你会把「装了没配」看成「没装」，结论完全反过来。
 *
 * 三件事都**不阻塞启动**：回执和补传都在 Diag 内部起子线程，这里只负责点名。
 */
class App : Application() {

    override fun onCreate() {
        super.onCreate()
        android.util.Log.i("AutoReply", "App.onCreate：装崩溃兜底")
        Diag.installCrashHandler(this)

        val cfg = AppConfig(this)
        // 地址发现（分发版）：进进程先拉一次引导配置（3 分钟内不重复），
        // cpolar 随机域名变了也能靠它切到新地址，心跳/更新不用等重装。
        AddressDiscovery.refreshAsync(cfg)
        // 安装回执（M3）：只报身份（版本 / 机型 / 屏 / 指纹），不带任何业务状态。
        // 这台还没配 Key、也还没开无障碍，面板上就显示「未启用」—— 那正是真话。
        Diag.beatOnce(this, cfg) {}

        // 上一轮崩掉 / 断网时留在盘里的现场包，趁现在补传。
        // 崩溃路径只落盘不上传（进程当场就死了），所以这一句是它唯一的出口。
        Diag.flushPending(this, cfg)
    }
}
