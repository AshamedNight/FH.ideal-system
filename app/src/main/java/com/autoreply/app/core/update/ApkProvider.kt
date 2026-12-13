package com.autoreply.app.core.update

import android.content.ContentProvider
import android.content.ContentValues
import android.content.Context
import android.database.Cursor
import android.net.Uri
import android.os.ParcelFileDescriptor
import java.io.File

/**
 * 把下载好的 APK 交给系统安装器。
 *
 * 为什么要自己写一个而不是用 `androidx.core.content.FileProvider`：
 * 这个项目**零第三方依赖**（连 androidx 都没有），引一个 FileProvider 等于
 * 为 90 行代码给整个包加一条依赖链，CI 首次构建多一处会坏的地方。
 *
 * 它只做一件事：把 `content://<包名>.apk/update/<文件名>` 映射成
 * `filesDir/update/<文件名>` 的只读句柄。**别的一概不认**：
 *   · 只认 `update/` 这一段路径（别的目录不递）
 *   · 只认 `.apk`（不许拿它当通用文件外泄通道）
 *   · 路径穿越（`..`）一律拒绝 —— 这个 provider 是 exported=false 但
 *     仍可能被同签名的调试工具碰到，多一道判断不花钱
 *
 * 真正给权限的是安装器那次 `FLAG_GRANT_READ_URI_PERMISSION`：授权只活在那一次
 * Intent 上，装完就没了。不 grant 的话，安装器打开时会报
 * 「无法读取安装包」——而那个报错误导性极强，看起来像包坏了。
 */
class ApkProvider : ContentProvider() {

    override fun onCreate(): Boolean = true

    private fun targetDir(ctx: Context): File = File(ctx.filesDir, "update")

    /**
     * 从 uri 解出文件，不合法就 null。
     *
     * 用 `lastPathSegment` 取文件名：它天然不带 `/`，但**带 `..` 是可能的**，
     * 所以还要比一次 canonicalPath。
     */
    private fun resolve(uri: Uri): File? {
        val ctx = context ?: return null
        val name = uri.lastPathSegment?.trim().orEmpty()
        if (name.isEmpty() || !name.endsWith(".apk", ignoreCase = true)) return null
        val dir = targetDir(ctx)
        val f = File(dir, name)
        // canonicalPath 比较：`update/../../databases/x` 这种能穿过 name 的检查
        val dirPath = runCatching { dir.canonicalPath }.getOrNull() ?: return null
        val filePath = runCatching { f.canonicalPath }.getOrNull() ?: return null
        if (!filePath.startsWith(dirPath + File.separator)) return null
        if (!f.isFile) return null
        return f
    }

    override fun openFile(uri: Uri, mode: String): ParcelFileDescriptor? {
        // 只读：写模式一律拒绝（安装器只需要读）
        if (mode != "r") return null
        val f = resolve(uri) ?: return null
        return runCatching {
            ParcelFileDescriptor.open(f, ParcelFileDescriptor.MODE_READ_ONLY)
        }.getOrNull()
    }

    override fun getType(uri: Uri): String = "application/vnd.android.package-archive"

    // 下面四个不实现（但必须 override）：这个 provider 不存表格数据
    override fun query(
        uri: Uri,
        projection: Array<out String>?,
        selection: String?,
        selectionArgs: Array<out String>?,
        sortOrder: String?,
    ): Cursor? = null

    override fun insert(uri: Uri, values: ContentValues?): Uri? = null

    override fun delete(uri: Uri, selection: String?, selectionArgs: Array<out String>?): Int = 0

    override fun update(
        uri: Uri,
        values: ContentValues?,
        selection: String?,
        selectionArgs: Array<out String>?,
    ): Int = 0
}
