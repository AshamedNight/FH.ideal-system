#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""「地址发现」判据：cpolar 随机域名再变时，旧包能不能自己活过来。

背景：分发版把 cpolar 免费随机域名写死在 assets/distribution.json 的 blob 里。
隧道重新分配域名后，旧包的更新检查 / 心跳 / 模型调用全部 404（cpolar 边缘的
HTML 404），用户只能一台台重装。这一版加了一层「地址发现」：
  · 仓库根 bootstrap.json 写当前 relayUrl（稳定地址：GitHub 仓库公开）；
  · APK 里登记几路引导地址（jsDelivr ×2 + GitHub raw 兜底）；
  · 请求失败时拉引导、校验、缓存到 SharedPreferences，后续三处都用它。

判据守这些（缺一项都会"看起来能跑、域名一变又全体阵亡"）：
  A. bootstrap.json 合法且是 https + /v1；与 distribution blob、dist-source 一致；
  B. blob 里带 bootstrap 数组（多路 https 镜像，指向仓库 bootstrap.json）——
     不登记的话 App 只能退回写死的默认列表，换仓库/换 CDN 就得改代码出包；
  C. AppConfig：模型/心跳/更新三处统一走 activeRelayUrl；发现到的地址优先；
     引导地址只认 https；配置键与 DEFAULT_BOOTSTRAP 齐全；
  D. AddressDiscovery：3 分钟限频、逐路兜底、校验 https+/v1、10 分钟缓存桶、
     短超时 + 读取上限、后台线程、失败不抛；拉到的地址写入 discoveredRelayUrl；
  E. 接线：App.onCreate 启动发现；Diag.beat 失败后刷新并立即用新地址重试；
     UpdateChecker.check 失败后刷新并重试一次（不重试等于白拉）；
  F. 换域名工具 set_public_relay.py 存在、可编译、拒绝 http、会写引导+重编码、带 purge。
"""
import json
import os
import re
import subprocess
import sys

ROOT = os.environ.get("AR_ROOT") or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BOOT = os.path.join(ROOT, "bootstrap.json")
DIST = os.path.join(ROOT, "app/src/main/assets/distribution.json")
SRC = os.path.join(ROOT, "relay/dist-source.json")
BLOB = os.path.join(ROOT, "app/src/main/java/com/autoreply/app/core/DistBlob.kt")
CFG = os.path.join(ROOT, "app/src/main/java/com/autoreply/app/core/AppConfig.kt")
DISC = os.path.join(ROOT, "app/src/main/java/com/autoreply/app/core/AddressDiscovery.kt")
UPD = os.path.join(ROOT, "app/src/main/java/com/autoreply/app/core/update/UpdateChecker.kt")
DIAG = os.path.join(ROOT, "app/src/main/java/com/autoreply/app/core/diag/Diag.kt")
APP = os.path.join(ROOT, "app/src/main/java/com/autoreply/app/App.kt")
TOOL = os.path.join(ROOT, "tools/set_public_relay.py")
ENCODER = os.path.join(ROOT, "tools/encode_dist.py")

ok_n = 0
bad_n = 0


def read(p):
    with open(p, encoding="utf-8") as f:
        return f.read()


def ok(msg):
    global ok_n
    ok_n += 1
    print(f"  ok   {msg}")


def bad(msg):
    global bad_n
    bad_n += 1
    print(f"  FAIL {msg}")


def need(cond, msg):
    (ok if cond else bad)(msg)


def code_only(src):
    src = re.sub(r"/\*.*?\*/", "", src, flags=re.S)
    return re.sub(r"(?m)(?<![:\"'])//.*$", "", src)


def body_of(src, anchor, limit=6000):
    """从 anchor 起取一段（到下一个同缩进函数或 limit），给"在这函数里"的判断用。"""
    i = src.find(anchor)
    if i < 0:
        return ""
    return src[i:i + limit]


def decode_dist():
    mask = re.search(r'MASK\s*=\s*"([^"]+)"', read(BLOB)).group(1).encode("utf-8")
    obj = json.loads(read(DIST))
    blob = obj.get("blob", "")
    raw = bytes.fromhex(blob)
    return json.loads(bytes(b ^ mask[i % len(mask)] for i, b in enumerate(raw)).decode("utf-8"))


def main():
    # ---------- A. bootstrap.json 与一致性 ----------
    print("== A. bootstrap.json 与分发配置一致 ==")
    try:
        boot = json.loads(read(BOOT))
    except Exception as e:
        bad(f"bootstrap.json 读不了：{e}")
        boot = {}
    bu = str(boot.get("relayUrl") or "")
    need(bu.startswith("https://") and bu.endswith("/v1") and " " not in bu,
         f"bootstrap.relayUrl 是 https 且以 /v1 结尾：{bu!r}")
    need(bool(str(boot.get("updatedAt") or "").strip()), "bootstrap.updatedAt 有值（排查时知道是哪次改的）")

    try:
        payload = decode_dist()
    except Exception as e:
        bad(f"distribution blob 解不开：{e}")
        payload = {}
    need(str(payload.get("relayUrl", "")).rstrip("/") == bu.rstrip("/"),
         "bootstrap.relayUrl 与包内 blob 的 relayUrl 一致（换域名工具同时写两处）")
    if os.path.exists(SRC):
        try:
            src = json.loads(read(SRC))
            need(str(src.get("relayUrl", "")).rstrip("/") == bu.rstrip("/"),
                 "relay/dist-source.json 与 bootstrap.relayUrl 一致")
            need(src.get("bootstrap") == payload.get("bootstrap"),
                 "relay/dist-source.json 的 bootstrap 与 blob 里的一致（重新编码不会丢引导列表）")
        except Exception:
            pass

    # ---------- B. blob 里的引导列表 ----------
    print("== B. 包内引导地址列表 ==")
    bl = payload.get("bootstrap")
    need(isinstance(bl, list) and len(bl) >= 2, f"blob.bootstrap 是 >=2 项数组：{bl!r}")
    if isinstance(bl, list):
        need(all(isinstance(x, str) and x.startswith("https://") for x in bl), "引导地址全部 https")
        need(all(x.endswith("/bootstrap.json") for x in bl), "引导地址都指向 bootstrap.json")
        need(any("cdn.jsdelivr.net" in x for x in bl), "含 jsDelivr 一路")
        need(any("raw.githubusercontent.com" in x for x in bl), "含 GitHub raw 兜底一路")

    enc = read(ENCODER)
    need('src.get("bootstrap")' in enc and 'payload["bootstrap"]' in enc,
         "encode_dist.py 会把 dist-source.bootstrap 编进 blob（否则重新编码会丢）")

    # ---------- C. AppConfig ----------
    print("== C. AppConfig：三处统一走 activeRelayUrl ==")
    cfg = code_only(read(CFG))
    need("val activeRelayUrl: String" in cfg, "有 activeRelayUrl")
    ab = body_of(cfg, "val activeRelayUrl: String", 700)
    need("discoveredRelayUrl" in ab and "distributionEnabled" in ab,
         "activeRelayUrl 只对分发模式生效，且优先 discoveredRelayUrl")

    for name, anchor in [("llmBaseUrl", "var llmBaseUrl: String"),
                         ("reportUrl", "val reportUrl: String"),
                         ("updateUrl", "val updateUrl: String")]:
        b = body_of(cfg, anchor, 1400)
        need("activeRelayUrl" in b, f"{name} 用 activeRelayUrl（域名变了能跟随发现结果）")
        need('dist!!.optString("relayUrl")' not in b, f"{name} 不再直读 dist.relayUrl")

    need('optJSONArray("bootstrap")' in cfg, "bootstrapUrls 从 distribution 的 bootstrap 数组读")
    bb = body_of(cfg, "val bootstrapUrls: List<String>", 900)
    need('startsWith("https://")' in bb, "bootstrapUrls 只收 https")
    need("DEFAULT_BOOTSTRAP" in bb, "distribution 没配 bootstrap 时有默认兜底列表")
    db = body_of(cfg, "val DEFAULT_BOOTSTRAP", 900)
    need(db.count("https://") >= 3 and "cdn.jsdelivr.net" in db and "raw.githubusercontent.com" in db,
         "DEFAULT_BOOTSTRAP 至少三路（jsDelivr ×2 + raw）")
    for k in ["KEY_DISCOVERED_RELAY", "KEY_DISCOVERY_TRY_AT", "KEY_DISCOVERY_OK_AT"]:
        need(k in cfg, f"配置键 {k} 已声明")
    for prop in ["var discoveredRelayUrl: String", "var discoveryTryAt: Long", "var discoveryOkAt: Long"]:
        need(prop in cfg, f"有 {prop}")

    # ---------- D. AddressDiscovery ----------
    print("== D. AddressDiscovery 实现 ==")
    need(os.path.exists(DISC), "AddressDiscovery.kt 存在")
    ds = code_only(read(DISC)) if os.path.exists(DISC) else ""
    need("object AddressDiscovery" in ds, "是单例 object")
    need("const val RETRY_GAP_MS = 3 * 60 * 1000L" in ds, "失败限频 3 分钟")
    rb = body_of(ds, "fun refresh(config: AppConfig", 1800)
    need("discoveryTryAt" in rb and "RETRY_GAP_MS" in rb, "refresh 里按 RETRY_GAP_MS 限频并落 discoveryTryAt")
    need("distributionEnabled" in rb, "非分发模式不拉（别改开发版用户的地址）")
    need("for (base in config.bootstrapUrls)" in rb, "逐路兜底遍历 bootstrapUrls")
    need("parseRelay(text)" in rb, "解析并校验引导内容")
    need("config.discoveredRelayUrl = relay" in rb, "成功的地址写入 discoveredRelayUrl")
    need("config.discoveryOkAt = now" in rb, "记录成功时间")
    need("return null" in rb, "全部失败返回 null（不抛）")

    nb = body_of(ds, "fun normalizeRelay", 700)
    need('startsWith("https://")' in nb and 'endsWith("/v1")' in nb,
         "normalizeRelay 只认 https + /v1")
    need("isWhitespace()" in nb, "normalizeRelay 拒绝含空白")
    cb = body_of(ds, "fun withCacheBust", 400)
    need('"_="' in cb and "600_000" in cb, "withCacheBust 用 10 分钟桶（改完引导最多 10 分钟生效）")

    fb = body_of(ds, "private fun fetch", 1200)
    need("connectTimeout" in fb and "readTimeout" in fb and "MAX_BYTES" in fb,
         "fetch 有短超时 + 读取上限（不能把心跳线程拖死）")
    need("refreshAsync" in ds and "isDaemon = true" in ds, "refreshAsync 用后台 daemon 线程")

    # ---------- E. 接线 ----------
    print("== E. 接线：启动 / 心跳 / 更新 ==")
    app = code_only(read(APP))
    need("AddressDiscovery.refreshAsync(cfg)" in app, "App.onCreate 启动地址发现")
    need("import com.autoreply.app.core.AddressDiscovery" in app, "App 里 import 了 AddressDiscovery")

    dg = code_only(read(DIAG))
    bb2 = body_of(dg, "fun beat(ctx: Context", 3600)
    need("AddressDiscovery.refresh(cfg)" in bb2, "Diag.beat 失败时触发地址发现")
    need("val next = cfg.reportUrl" in bb2 and "next != target" in bb2,
         "发现成功后换 cfg.reportUrl 重试（不等下一轮心跳）")
    need("upFail.incrementAndGet()" in bb2, "最终失败仍计 upFail（恢复计数逻辑不变）")
    need("import com.autoreply.app.core.AddressDiscovery" in dg, "Diag 里 import 了 AddressDiscovery")
    # 重试必须在失败分支里：refresh 出现在 send 之后、result.fold 之前
    i_send = bb2.find("runCatching { send(target")
    i_ref = bb2.find("AddressDiscovery.refresh(cfg)")
    i_fold = bb2.find("result.fold")
    need(0 <= i_send < i_ref < i_fold, "刷新发生在首次 send 失败之后、结果汇总之前")

    up = code_only(read(UPD))
    need("import com.autoreply.app.core.AddressDiscovery" in up, "UpdateChecker 里 import 了 AddressDiscovery")
    ck = body_of(up, "fun check(config: AppConfig", 1500)
    need("attempt(first, config, timeoutMs)" in ck, "check 先按当前 updateUrl 试一次")
    need("AddressDiscovery.refresh(config)" in ck, "分发版失败时做地址发现")
    need("next != first" in ck and "attempt(next, config, timeoutMs)" in ck,
         "发现到新地址后重试一次（不重试等于白拉）")
    at = body_of(up, "private fun attempt(url: String", 2200)
    need("Net.open(URL(url), config.llmProxy)" in at, "attempt 用传入的 url 发请求")
    need("resolveApkUrl(url," in at, "attempt 里 APK 地址按本次 url 拼（换域名后下载也走新域）")

    # ---------- F. 换域名工具 ----------
    print("== F. 换域名工具 set_public_relay.py ==")
    need(os.path.exists(TOOL), "tools/set_public_relay.py 存在")
    if os.path.exists(TOOL):
        ts = read(TOOL)
        for anchor, why in [
            ('BOOTSTRAP = os.path.join(ROOT, "bootstrap.json")', "工具写仓库根 bootstrap.json"),
            ("ENCODER, \"--write\"", "工具调用 encode_dist.py --write 同步包内配置"),
            ("purge.jsdelivr.net", "工具带 --purge 清 CDN 缓存"),
            ("relay/dist-source.json", "工具同步 dist-source"),
        ]:
            need(anchor in ts, why)
        bad_run = subprocess.run(
            [sys.executable, TOOL, "--relay-url", "http://example.com/v1"],
            capture_output=True, text=True, encoding="utf-8", errors="replace")
        need(bad_run.returncode != 0, "工具拒绝 http:// 地址（只认 https）")
        comp = subprocess.run([sys.executable, "-m", "py_compile", TOOL],
                              capture_output=True, text=True, encoding="utf-8", errors="replace")
        need(comp.returncode == 0, "set_public_relay.py 可编译")

    print(f"\n{ok_n} 项通过，{bad_n} 项失败")
    return 0 if bad_n == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
