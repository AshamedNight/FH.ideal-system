#!/usr/bin/env python3
"""分发版「内置但看不见」这条链的判据。

守的是四件事，每一件坏掉都是线上症状、而不是编译报错：

  ① 资产里只能是 blob，不能同时躺着明文地址和 key —— 否则混淆等于没做，
     而「扫描包」这件事恰恰只看明文；
  ② blob 必须能被 DistBlob 那套算法解出来，且地址/令牌齐全 —— 解不出来时
     App 会安静地退回开发版（字段可见可改），症状是「装上还要手填」，不报错；
  ③ 缺项必须退回开发版：enabled=true 但解出来没地址，绝不能把用户锁在
     「界面被隐藏、又连不上」的死角里；
  ④ 更新包的地址拼接：服务端给的是根路径 `/v1/update/apk`，必须拼在主机上。
     拼在 updateUrl 父目录后面会得到 /v1/v1/update/apk —— 门户的路径纠偏会
     顺手救回来，中转直连时就是 404，于是「本机测试好的、发出去不能升级」。

判据里的算法**从源码读常量**（MASK 在 DistBlob.kt 里），复刻在这里只为了
「没有 Android 也能验」；两边对不上的那天，是这条判据先红，而不是用户的包。
"""
import json
import os
import re
import sys

ROOT = os.environ.get("AR_ROOT") or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BLOB_KT = os.path.join(ROOT, "app/src/main/java/com/autoreply/app/core/DistBlob.kt")
APP_CONFIG = os.path.join(ROOT, "app/src/main/java/com/autoreply/app/core/AppConfig.kt")
DIST_JSON = os.path.join(ROOT, "app/src/main/assets/distribution.json")
DEBUG_DIST = os.path.join(ROOT, "app/src/debug/assets/distribution.json")
EVAL_DIST = os.path.join(ROOT, "app/src/eval/assets/distribution.json")
GRADLE = os.path.join(ROOT, "app/build.gradle.kts")
APP_VERSION = os.path.join(ROOT, "tools/app_version.py")
ENCODER = os.path.join(ROOT, "tools/encode_dist.py")
UPDATER = os.path.join(ROOT, "app/src/main/java/com/autoreply/app/core/update/UpdateChecker.kt")
WORKFLOW = os.path.join(ROOT, ".github/workflows/build.yml")
TASKS = os.path.join(ROOT, ".vscode/tasks.json")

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


def strip_comments(src):
    """Kotlin/Python 单行注释去掉：判据读注释是最常见的假绿来源。"""
    out = []
    for line in src.splitlines():
        # 不处理字符串里含 // 的情况：判定用的锚点都在代码行上
        code = re.sub(r"(?<!:)//.*$", "", line)
        out.append(code)
    return "\n".join(out)


def code_only(src):
    """再去掉块注释（/** ... */）。

    DistBlob 的说明里**故意**写了「不碰 android.util.Base64」，只去 `//` 的话
    那句说明还在，判据就会把文档当成代码判红 —— 这和把注释当规则读是同一个坑。
    """
    return re.sub(r"/\*.*?\*/", "", strip_comments(src), flags=re.S)


def block_of(src, anchor):
    """从 anchor 起找到第一个 { 并配对出整块，用来区分「在不在这个函数里」。"""
    i = src.find(anchor)
    if i < 0:
        return ""
    j = src.find("{", i + len(anchor))
    if j < 0:
        return ""
    depth = 0
    for k in range(j, len(src)):
        if src[k] == "{":
            depth += 1
        elif src[k] == "}":
            depth -= 1
            if depth == 0:
                return src[i:k + 1]
    return ""


def mask_of(src):
    m = re.search(r'MASK\s*=\s*"([^"]+)"', src)
    return m.group(1) if m else None


def forge_decode(blob, mask):
    """DistBlob.decode 的逐字节复刻（十六进制 + 循环异或）。"""
    raw = bytes.fromhex(blob.strip())
    mb = mask.encode()
    return bytes(b ^ mb[i % len(mb)] for i, b in enumerate(raw)).decode()


def main():
    blob_kt = code_only(read(BLOB_KT))
    app_config = strip_comments(read(APP_CONFIG))
    dist = json.loads(read(DIST_JSON))
    encoder = read(ENCODER)
    updater = strip_comments(read(UPDATER))
    wf = read(WORKFLOW)
    tasks = json.loads(read(TASKS))

    mask = mask_of(blob_kt)
    need(mask is not None and len(mask) >= 8, "DistBlob 有 MASK 常量（编码器从这里读，不另抄）")

    # ---- ① 解码实现：纯十六进制，不引入第二套 base64 行为
    body = block_of(blob_kt, "fun decode(")
    need("Character.digit" in body, "decode 用 Character.digit 解十六进制（JVM/Python 行为一致）")
    need("length % 2" in body, "decode 拒绝奇数长度的 hex")
    need("android.util.Base64" not in blob_kt, "decode 不依赖 android.util.Base64（否则判据与手机两套算法）")
    need("MASK_BYTES" in body, "decode 按 MASK 循环异或")

    # ---- ② AppConfig 把 blob 垫进同一个 JSONObject
    lazy = block_of(app_config, "private val dist: JSONObject? by lazy")
    need('optString("blob"' in lazy, "dist 读取里处理 blob 分支")
    need("DistBlob.decode" in lazy, "分支里真的调了 DistBlob.decode")
    need("obj.put(" in lazy, "解出的字段垫进同一个对象（getter 不必再分两套）")
    need("return@lazy null" in lazy, "资产缺失 / 解析失败时返回 null，不抛")

    # ---- ③ 缺项必须退回开发版
    # enabled 是 `get() = ...` 的表达式体（没有大括号），不能按块取；
    # 取锚点之后 6 行，正好盖住三个条件，又不会顺着往下吞掉别的东西。
    lines = app_config.splitlines()
    start = next((i for i, l in enumerate(lines) if "val distributionEnabled: Boolean" in l), -1)
    enabled = "\n".join(lines[start:start + 6]) if start >= 0 else ""
    need('optBoolean("enabled"' in enabled, "分发模式要求 enabled")
    need('optString("relayUrl"' in enabled and "isNotBlank()" in enabled,
         "分发模式要求 relayUrl 非空（漏填时不能隐藏设置页）")
    need('optString("sharedKey"' in enabled and enabled.count("isNotBlank()") >= 2,
         "分发模式要求 sharedKey 非空（漏填时不能隐藏设置页）")

    # ---- ④ 资产本身：只有 blob，没有明文
    need(dist.get("enabled") is True, "distribution.json enabled=true")
    need(isinstance(dist.get("blob"), str) and len(dist["blob"]) >= 64, "有 blob 且不是占位值")
    need(not str(dist.get("sharedKey") or ""), "资产里没有明文 sharedKey")
    need(not str(dist.get("relayUrl") or ""), "资产里没有明文 relayUrl")
    leaked = re.findall(r"https?://[^\s\"]+", read(DIST_JSON))
    need(not leaked, "整份 json 里没有任何明文 URL")

    # ---- ⑤ blob 能解出完整三项
    try:
        inner = json.loads(forge_decode(dist["blob"], mask))
        ok("blob 能用 DistBlob 的算法解出 JSON")
    except Exception as exc:  # noqa: BLE001
        inner = {}
        bad(f"blob 解不出来：{exc}")

    url = str(inner.get("relayUrl") or "")
    key = str(inner.get("sharedKey") or "")
    need(url.startswith("http") and "/v1" in url, "解出的 relayUrl 是 http(s) 且带 /v1")
    need(len(key) >= 16, "解出的 sharedKey 满足 relay pinned 的 >=16 位门槛")
    need(inner.get("reportOn") is True, "分发版默认上报（否则后台看不见设备）")

    # ---- ⑥ 编码器与实现同源
    need('MASK\\s*=\\s*"([^"]+)"' in encoder or "MASK" in encoder, "编码器从 .kt 读 MASK")
    need("assert" in encoder and "decode(blob" in encoder, "编码器自检：解回来必须等于原文")

    # ---- ⑦ 更新包地址：根路径拼主机
    resolve = block_of(updater, "private fun resolveApkUrl")
    need('raw.startsWith("/")' in resolve, "resolveApkUrl 单独处理根路径")
    need("https?://[^/]+" in resolve, "根路径拼在主机上（正则取出 scheme://host）")
    need("trimStart('/') + " not in resolve and "raw.trimStart('/')" not in resolve,
         "不再把根路径 trim 成相对路径去拼父目录")

    # ---- ⑧ CI 每次都发 latest，且带上 update.json
    need("startsWith(github.ref, 'refs/tags/v') && needs.android.result == 'success'" not in wf,
         "release job 不再只在 tag 上跑")
    need("refs/heads/main" in wf, "release job 认 main 分支")
    need("dist/**/update.json" in wf, "Release 资产里包含 update.json")
    need("tag_name:" in wf and "'latest'" in wf, "普通 push 落到 latest tag（下载地址恒定）")

    # ---- ⑨ 一键启动 / 拉包入口
    default_task = next((t for t in tasks.get("tasks", [])
                         if (t.get("group") or {}).get("isDefault")), None)
    need(default_task is not None, "存在默认 build 任务")
    if default_task:
        # 只看**真正被执行的那串**（command + args），不看 detail 文案：
        # 文案里提到 start-all.bat 不算数 —— 反向验证第一版就是这么绿的。
        invoked = " ".join([str(default_task.get("command", ""))] +
                           [str(a) for a in default_task.get("args", [])])
        need("start-all.bat" in invoked,
             "默认任务真的执行 start-all.bat（门户 + 中转 + 后台）")
    labels = " ".join(t.get("label", "") for t in tasks.get("tasks", []))
    need("拉最新包" in labels, "有「拉最新包到 relay/apk」任务")
    fetch = any("fetch-apk.js" in json.dumps(t, ensure_ascii=False) for t in tasks.get("tasks", []))
    need(fetch, "那个任务确实调 fetch-apk.js")

    # ---- ⑩ 本地 build/publish 不能把内置地址弄丢
    # 2026-12-22 线上回归：#232/#233 默认 build 出的 debug 包带上了评测用的
    # enabled=false distribution.json，装到手机后设置页「模型接口地址 / 上报地址」留空，
    # 要用户手填。评测覆盖必须只在显式 EVAL_BUILD=1 时并入，发布前还要验 APK 自身。
    need(not os.path.exists(DEBUG_DIST),
         "app/src/debug/assets/distribution.json 不存在（默认 debug 包必须沿用 main 内置地址）")
    if os.path.exists(EVAL_DIST):
        ev = json.loads(read(EVAL_DIST))
        need(ev.get("enabled") is False,
             "评测专用 src/eval/assets/distribution.json enabled=false")
    else:
        need(False, "评测覆盖文件存在（src/eval/assets/distribution.json）")
    if os.path.exists(GRADLE):
        gradle = read(GRADLE)
        need('System.getenv("EVAL_BUILD")' in gradle and '.trim() == "1"' in gradle,
             "build.gradle.kts 只在 EVAL_BUILD=1 时才认评测构建")
        p_if = gradle.find("if (evalBuild) {")
        p_src = gradle.find('sourceSets.getByName("debug").assets.srcDir(layout.projectDirectory.dir("src/eval/assets"))')
        need(0 <= p_if < p_src,
             "评测 distribution 只在 if (evalBuild) 分支里并入 debug assets")
        need("src/debug/assets" not in gradle,
             "构建脚本没有把评测覆盖写回 debug 源集")
    else:
        need(False, "app/build.gradle.kts 存在")
    if os.path.exists(APP_VERSION):
        apv = read(APP_VERSION)
        need("def verify_apk_distribution(" in apv and "zipfile.ZipFile" in apv
             and 'z.read("assets/distribution.json")' in apv,
             "app_version.py 有发布前校验：读 APK 内的 assets/distribution.json")
        need('dist.get("enabled") is not True' in apv and '"blob"' in apv,
             "校验要求 enabled=true 且带 blob（拒收评测包/缺地址包）")
        p_pub = apv.find("def publish(")
        p_main = apv.find("\ndef main(")
        pub = apv[p_pub:p_main] if 0 <= p_pub < p_main else ""
        p_chk = pub.find("verify_apk_distribution(APK_SRC)")
        p_cp = pub.find("shutil.copyfile(APK_SRC, dst)")
        need(0 <= p_chk < p_cp,
             "publish 在复制 APK 进 relay/apk 之前先验分发配置")
        need('except RuntimeError as e:' in apv and "内置地址校验没过" in apv,
             "publish 被拒时明确退出并打印原因")
    else:
        need(False, "tools/app_version.py 存在")

    print(f"\n  dist/内置：{ok_n} 项通过，{bad_n} 项失败")
    return 1 if bad_n else 0


if __name__ == "__main__":
    sys.exit(main())
