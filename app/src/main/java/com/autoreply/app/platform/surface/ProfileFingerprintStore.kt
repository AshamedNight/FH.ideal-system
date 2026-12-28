package com.autoreply.app.platform.surface

import android.content.Context
import android.content.pm.PackageManager
import android.os.Build
import com.autoreply.app.platform.PlatformCatalog
import com.autoreply.app.platform.PlatformProfile
import com.autoreply.app.platform.Profiles

/**
 * 版本指纹的 Android 侧入口（方案稿 4.3，审稿 P1 #3）。
 *
 * [ProfileFingerprint] 是纯逻辑（JVM 单测可跑）；这里负责三件必须碰 Android 的事：
 *  1. 读平台 App 的 `versionName + versionCode`（PackageManager）；
 *  2. 基线落盘（SharedPreferences `profile_fp`，每平台一条 `pkg → versionName|versionCode`）；
 *  3. 给上层一个 `verdictFor(context, profile)`，并决定**是否把本次判成只读**。
 *
 * ## 基线什么时候写
 *
 * - 首次见到（`UNKNOWN`）不写基线，保持只读，
 *   等用户点「确认这个版本没问题」后才放开写（见 [confirmBaseline]）。
 * - 用户点了确认 → 把当前运行时指纹写成基线 → 此后 [ProfileFingerprint.Mode.WRITE]。
 * - 平台版本变了 → `READ_ONLY`，同时把提示留给上层；**不自动覆盖基线** ——
 *   不然「升级后一次就悄悄又开了写」，安全模式就形同虚设。
 *
 * ## 为什么安全模式只拦「写」不拦「读」
 *
 * 读错了最多是「回复内容跑偏」，还能看；写错了是往界面上点/填，可能填到
 * 别的输入框、点到别的按钮 —— 对外有后果。所以只读模式下照样读消息、
 * 生成草稿并显示给用户看，只是不自动填框、不点发送/边缘兜底、不走剪贴板写入。
 */
object ProfileFingerprintStore {

    private const val SP = "profile_fp"
    private const val KEY_PREFIX = "base_"

    private const val DISMISSED = "dismissed_"
    private const val LEGACY_DONE = "initial_prompt_done"

    fun migrating(context: Context): Boolean =
        context.getSharedPreferences(SP, Context.MODE_PRIVATE).getBoolean(LEGACY_DONE, false)

    fun pendingVersions(context: Context): Map<String, String> {
        val prefs = context.getSharedPreferences(SP, Context.MODE_PRIVATE)
        return PlatformCatalog.installed(context).mapNotNull { entry ->
            val pkg = entry.pkg
            val version = runtimeFingerprint(context, pkg)
            if (ProfileFingerprint.needsPrompt(version, baseline(context, pkg),
                    prefs.getString(DISMISSED + pkg, null))) pkg to version else null
        }.toMap()
    }

    /** 仅处理窗口实际展示的条目，期间新装的应用留给下次。空选择等同跳过。 */
    fun finishPrompt(context: Context, shown: Map<String, String>, checked: Set<String>): Boolean {
        val current = pendingVersions(context)
        val selected = shown.filterKeys { it in checked }
        if (selected.size != checked.size || (checked.isNotEmpty() &&
                !ProfileFingerprint.matchesSelection(selected, current))) return false
        val edit = context.getSharedPreferences(SP, Context.MODE_PRIVATE).edit()
        for ((pkg, version) in shown) {
            if (pkg in checked) {
                if (!ProfileFingerprint.canConfirm(pkg, version, Profiles.forPackage(pkg), current[pkg].orEmpty())) return false
                edit.putString(KEY_PREFIX + pkg, version).remove(DISMISSED + pkg)
            } else if (current[pkg] == version) {
                edit.putString(DISMISSED + pkg, version)
            }
        }
        edit.remove(LEGACY_DONE).apply()
        return true
    }

    /** 读平台 App 的版本指纹；没装/读不到 → 空串。 */
    fun runtimeFingerprint(context: Context, pkg: String): String {
        if (pkg.isBlank()) return ""
        val pi = try {
            context.packageManager.getPackageInfo(pkg, 0)
        } catch (_: PackageManager.NameNotFoundException) {
            return ""
        } catch (_: Exception) {
            return ""
        }
        val name = pi.versionName
        val code = @Suppress("DEPRECATION")
        if (Build.VERSION.SDK_INT >= 28) pi.longVersionCode else pi.versionCode.toLong()
        return ProfileFingerprint.runtimeFingerprint(name, code)
    }

    /** 取之前记的基线；没有 → 空串。 */
    fun baseline(context: Context, pkg: String): String =
        context.getSharedPreferences(SP, Context.MODE_PRIVATE)
            .getString(KEY_PREFIX + pkg, "").orEmpty()

    /** 用户确认「这个版本没问题」：把当前运行时指纹写成基线。 */
    fun confirmBaseline(context: Context, pkg: String, shown: String): Boolean {
        val rt = runtimeFingerprint(context, pkg)
        if (!ProfileFingerprint.canConfirm(pkg, shown, Profiles.forPackage(pkg), rt)) return false
        context.getSharedPreferences(SP, Context.MODE_PRIVATE)
            .edit().putString(KEY_PREFIX + pkg, rt).remove(DISMISSED + pkg).apply()
        return true
    }

    /**
     * 算当前平台的安全模式判定。
     *
     * 副作用：`UNKNOWN`（首次）且运行时非空时**不写基线**——基线由
     * [confirmBaseline] 在用户确认后写；但为了让上层知道「这是第一次见到」，
     * 这里只读回报，不落盘（写盘只在用户动作后发生，避免「悄悄就记住了」）。
     */
    fun verdictFor(context: Context, profile: PlatformProfile): ProfileFingerprint.Verdict {
        val rt = runtimeFingerprint(context, profile.pkg)
        val base = baseline(context, profile.pkg)
        return ProfileFingerprint.verdict(profile, rt, base)
    }

    /**
     * 清基线（平台卸载重装 / 换机 / 用户手动重置）。
     * 下一轮会回到 `UNKNOWN`（先只读），等确认。
     */
    fun clearBaseline(context: Context, pkg: String) {
        context.getSharedPreferences(SP, Context.MODE_PRIVATE)
            .edit().remove(KEY_PREFIX + pkg).putString(DISMISSED + pkg, "").apply()
    }
}
