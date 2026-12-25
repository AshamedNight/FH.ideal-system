# 01B · P0 首次 GitHub Actions 验证

- 状态：首次远程 CI 验收通过（2026-12-24 05:31 UTC）；P0 整体仍进行中，不封存。
- 已按授权将审查后的 38 个代码、测试和配置文件推到独立分支 `ci/p0-ime-api-20261223`，提交 `288f2826b35fb1f06e1481c62f5864a9a766c998`（基线 `51c9e2c`）。没有推 `main`、打标签、升版或开 PR。本机归档、工作笔记、交接和文案改动未纳入此次推送。
- [GitHub Actions run 51517919769](https://github.com/AshamedNight/FH.ideal-system/actions/runs/51517919769) 的分支和 SHA 已核对。本轮推送前本机 Relay 复跑 163/163；暂存差异检查通过。
- 此工作流不运行模拟器用例，也不运行完整 `tools/precheck.sh`。API 26/34 的基础及 IME 实测见 [01A](01A-IME-API26-CI复验.md)；完整预检仍有 17 项待查，真实平台、实体机和真实模型质量/费用仍未验收。

## 远程验收结果

| 项目 | 结果 |
|---|---|
| 总体 / Android APK | `success` / `success` |
| Relay 行为、凭据与路径、Android JVM 测试 | 均 `success` |
| 签名指纹校验、APK 构建、`update.json` | 均 `success` |
| CI 产物 | 已确认 `autoreply-apk`、`mock-platform-apk` 均已上传 |
| `Publish release (latest)` | `skipped`；未发布，远程 `main` 仍为 `51c9e2c` |

接手：无需重推此提交。下一步按主交接分别处理完整预检的 17 项失败，并继续补真实平台验收。不要把 CI 通过当成 IME 或完整 P0 的封存依据。
