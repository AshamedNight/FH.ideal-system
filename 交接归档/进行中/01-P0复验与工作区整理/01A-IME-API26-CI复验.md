# 01A · IME 场景、API 26 与 CI 首验

- 状态：进行中（2026-12-23）。基线 `51c9e2c` + 未提交的 P0 工作区；不升版、不发布。
- 范围：用假聊天平台验证真实 Android 输入法与无障碍窗口；在最低支持版本 API 26 补跑设备测试；区分本地 CI 检查与远程结果。
- 改动：`ImeScenario.kt` 通过 `P0DeviceChecks -e ime true` 启动；只允许独立 `.p0test` 模拟器和本地 `mock`，临时启用读屏/IME 并在结束时恢复。`mockplatform` 的 `p0Ime` 场景按需生成三段临时会话，不写回原有会话数据。API 26 的 `SQLiteOpenHelper` 不是 `AutoCloseable`，测试改用 `try/finally` 显式关闭，不改数据库生产代码。
- 复跑：`gradle :app:assembleDebug :app:assembleDebugAndroidTest :mockplatform:assembleChatADebug -Pp0DeviceTest -PevalBuild`。安装 3 个 APK 到干净模拟器（不用正式包）。`adb -s <serial> shell am instrument -w [-e ime true] com.autoreply.app.p0test.test/com.autoreply.app.P0DeviceChecks`，前者跑常规五项，带 `-e ime true` 另跑 IME 四场景。以 `failures=0` 为准，不能只看 adb 退出码。必须使用 `-PevalBuild` 禁用分发配置；测试不接真实模型，不发送消息。

## 验证

| 项目 | 结果 |
|---|---|
| API 34 基础回归 | 5/5：调度、SQLite、新装设置滚动、插件卡片、假模型请求 |
| API 34 IME | 4/4：单条上下文触发折叠并恢复、切换会话取消旧读取、停止后立即重开、沿真实窗口上滑 1 页回读对方消息 |
| API 26 | 基础 5/5（含 SQLite 新装及 v4/v7/v8 升 v9、索引和写入）；IME 4/4（上滑回读 1 页）。旧系统在输入法显示时短暂拿不到聊天根，测试等待输入法和聊天页同时就绪后通过。 |
| 本地复跑 CI 核心检查 | Relay 163/163；凭据与路径检查 116 文件 0 命中；`gradle :app:testDebugUnitTest` 3/3，由 Gradle 正式执行 |
| GitHub Actions | 最近绿灯是旧提交 `51c9e2c`，run `51105272489`；01A 验证时未推送；首次 P0 远程结果另见 [01B](01B-首次远程CI.md) |

下一步：按主交接逐项处理完整预检的失败；独立分支推送及首次 CI 另见 [01B](01B-首次远程CI.md)。当前工作流推 `main` 会更新公开 Release。真实聊天平台、实体设备及真实模型质量/费用不在本轮结论内。

本机日志：`本机归档/P0测试/2026-12-23-IME-API-CI/`。
