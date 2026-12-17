#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""本机联调（tools/local-dev.sh + 模拟器）的接缝。

## 为什么需要它

这套东西全在 CI 之外：脚本不进 APK，模拟器不在仓库里，debug 清单只有本地构建才用。
所以它们坏了 CI 全绿 —— 而坏掉的症状又都指向别处：

- PATH 塞了 Windows 形式（`D:/...`）→ `gradle: command not found`，
  看起来像"没装 Gradle"，其实装了，只是 Git Bash 只认 `/d/...`
- 忘了造签名密钥 → `validateSigningDebug FAILED`，
  看起来像编译错误，其实 46 个编译 task 全过了
- 忘了 `appops ACCESS_RESTRICTED_SETTINGS` → 无障碍开关在界面上是灰的，
  看起来像"应用有问题"，其实是 Android 13+ 不给侧载应用受限设置
- mock 包名写进 main 清单 → 沙盒包名随正式包发给所有用户
- logcat 镜像忘了 gate 在 DEBUG → 对方的原话进系统日志

## 查什么

1. 脚本存在，且路径分流（JVM 用 `D:/`，PATH 用 `/d/`）还在
2. build 之前会造/复用固定密钥（否则 debug 根本编不出来）
3. install 装的是三个包（主 App + 假平台 A/B）
4. wire 里三件套齐：受限设置放行、无障碍服务、通知监听
5. 假平台包名只在 debug 清单里，main 清单一个都没有
6. 日志镜像存在，且 gate 在 `BuildConfig.DEBUG`
7. 帮助文本里提到的子命令都能 dispatch（copy 漏一个分支会静默退出 0）

用法：
    python tools/verify_local_dev.py
"""
import io
import os
import re

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(ROOT, "tools", "local-dev.sh")
DBG_MANIFEST = os.path.join(ROOT, "app", "src", "debug", "AndroidManifest.xml")
MAIN_MANIFEST = os.path.join(ROOT, "app", "src", "main", "AndroidManifest.xml")
CAPTURE = os.path.join(ROOT, "app", "src", "main", "java", "com", "autoreply", "app",
                       "capture", "CaptureService.kt")

fail = 0
n_pass = 0


def read(path):
    if not os.path.exists(path):
        return ""
    return io.open(path, encoding="utf-8", errors="replace").read()


def ok(msg):
    global n_pass
    n_pass += 1
    print("  ✓ " + msg)


def bad(msg):
    global fail
    fail += 1
    print("  FAIL " + msg)


def strip_sh_comments(text):
    """shell 脚本剥注释。`#` 要排除 `$#`、`${#x}`、`#!/` 和字符串里的井号。"""
    out = []
    for ln in text.splitlines():
        if ln.lstrip().startswith("#"):
            out.append("")
            continue
        # 行尾注释：前面必须有空白，且不在引号里（够用即可，不写解析器）
        buf = []
        in_s = in_d = False
        i = 0
        while i < len(ln):
            ch = ln[i]
            if ch == "'" and not in_d:
                in_s = not in_s
            elif ch == '"' and not in_s:
                in_d = not in_d
            elif ch == "#" and not in_s and not in_d:
                if i == 0 or ln[i - 1] in " \t":
                    break
            buf.append(ch)
            i += 1
        out.append("".join(buf))
    return "\n".join(out)


def fn_body(sh, name):
    """取 `name() {` 到下一个顶层 `}` 的内容。"""
    m = re.search(r"^%s\(\)\s*\{" % re.escape(name), sh, re.M)
    if not m:
        return ""
    i = sh.find("{", m.start())
    depth = 0
    for k in range(i, len(sh)):
        if sh[k] == "{":
            depth += 1
        elif sh[k] == "}":
            depth -= 1
            if depth == 0:
                return sh[i + 1:k]
    return ""


def main():
    sh_raw = read(SCRIPT)
    sh = strip_sh_comments(sh_raw)

    # 1. 存在性 —— 后面所有判据都建立在它上面，先单独报一条
    if not sh_raw:
        bad("tools/local-dev.sh 不存在")
        print("\n本机联调脚本缺失。")
        return 1
    ok("tools/local-dev.sh 存在")

    # 2. 路径分流：两套写法各有各的用处
    #    踩过：PATH 里放 `$LOCAL/...`（即 D:/...），Git Bash 找不到命令，
    #    报的却是 `gradle: command not found`，看起来像没装。
    if re.search(r"^LOCAL_POSIX=\$\(cd\b", sh, re.M):
        ok("有 LOCAL_POSIX 换算")
    else:
        bad("没有 LOCAL_POSIX 换算：PATH 里塞 Windows 形式会 command not found")

    path_line = ""
    for ln in sh.splitlines():
        if ln.startswith("PATH="):
            path_line = ln
    if not path_line:
        bad("没有 PATH 赋值")
    elif "$LOCAL_POSIX/" in path_line and "$LOCAL/" not in path_line.replace("$LOCAL_POSIX/", ""):
        ok("PATH 用的是 POSIX 形式")
    else:
        bad("PATH 里混进了 $LOCAL/（Windows 形式），Git Bash 找不到 gradle/adb")

    # 3. 签名：debug 也走 stable 配置，没有密钥文件就是编译期红灯
    if "keystore_env" in fn_body(sh, "cmd_build"):
        ok("build 之前调了 keystore_env")
    else:
        bad("build 没调 keystore_env → validateSigningDebug 会失败（看起来却像编译错）")

    kb = fn_body(sh, "keystore_env")
    # 2026-12-17：禁止现场新生成密钥（新密钥签出的包手机报「签名不一致」），
    # 改为固定密钥 + 指纹必须等于 signing.json，缺密钥/指纹不符直接 return 1。
    if ("缺少本机固定签名密钥" in kb and "apk_signature.py" in kb and "--pinned" in kb
            and "已拒绝出包" in kb and "genkeypair" not in kb):
        ok("keystore_env 固定密钥 + signing.json 指纹校验（不现场生成新密钥）")
    else:
        bad("keystore_env 必须拒绝缺密钥/指纹不符且不再现场生成（否则又多一把签名密钥）")

    # 4. install 要装三个包：只装主 App 的话，演示里"切平台"没有第二个平台可切
    inst = fn_body(sh, "cmd_install")
    n_apk = len(re.findall(r'"?\$APK_[A-Z]+"?', inst))
    if n_apk >= 3 and "APK_MAIN" in inst and "APK_A" in inst and "APK_B" in inst:
        ok("install 装三个包（主 App + 假平台 A/B）")
    else:
        bad("install 没装满三个包（找到 %d 个）→ 切平台那条验不了" % n_apk)

    # 5. wire 三件套
    wire = fn_body(sh, "cmd_wire")
    if re.search(r"appops\s+set\b.*ACCESS_RESTRICTED_SETTINGS\s+allow", wire):
        ok("wire 放行了受限设置（Android 13+ 侧载应用必需）")
    else:
        bad("wire 没有 appops ACCESS_RESTRICTED_SETTINGS allow → 无障碍开关在界面上是灰的")

    if "enabled_accessibility_services" in wire and "$SVC" in wire:
        ok("wire 指定了无障碍服务")
    else:
        bad("wire 没把 enabled_accessibility_services 设成 $SVC")

    # 顺序：先清空、再写。
    # 踩过：把同一个值再写一遍系统当 no-op，不触发重绑 —— force-stop 或重装之后
    # 无障碍一直显示「未开启」，而 dumpsys 里其实已经绑上了。
    #
    # 清空那句的两种写法都要认：`... ""` 里的空参数会被 adb 丢掉，远端只收到 2 个
    # 参数 → "Bad arguments" + exit 255，配 set -e 就是「wire 打一行标题就没了」，
    # 所以现在写的是 `adb shell "settings put ... ''"`（整条命令当字符串传）。
    m = re.search(r"""enabled_accessibility_services\s+(""|'')""", wire)
    i_empty = m.start() if m else -1
    i_real = wire.find('enabled_accessibility_services "$SVC"')
    if i_empty >= 0 and i_real > i_empty:
        ok("wire 先清空再写无障碍（同值重写不会重绑）")
    else:
        bad("wire 没有先清空再写无障碍 —— 重装/force-stop 之后会一直显示「未开启」")

    if re.search(r"notification\s+allow_listener", wire):
        ok("wire 放行了通知监听")
    else:
        bad("wire 没 allow_listener → L1 通知档用不了，而且不报错")

    # 6. 沙盒包名不许进正式清单
    dbg = read(DBG_MANIFEST)
    main_m = read(MAIN_MANIFEST)
    if "com.mock.chat.a" in dbg and "com.mock.chat.b" in dbg:
        ok("debug 清单声明了假平台包可见性")
    else:
        bad("debug 清单缺 com.mock.chat.a/b → 「打开目标应用」对沙盒返回 null")

    if "com.mock.chat" in main_m:
        bad("main 清单里出现了 com.mock.chat —— 沙盒包名会随正式包发给所有用户")
    else:
        ok("main 清单干净（没有沙盒包名）")

    # 7. 日志镜像：无头跑时界面上的 4 条读不到，只能靠 logcat
    cap = read(CAPTURE)
    body = ""
    m = re.search(r"fun logAuto\(", cap)
    if m:
        i = cap.find("{", m.start())
        depth = 0
        for k in range(i, len(cap)):
            if cap[k] == "{":
                depth += 1
            elif cap[k] == "}":
                depth -= 1
                if depth == 0:
                    body = cap[i + 1:k]
                    break
    gate = re.search(r"if\s*\(\s*BuildConfig\.DEBUG\s*\)\s*android\.util\.Log\.i\(", body)
    if gate:
        ok("logAuto 镜像到 logcat，且 gate 在 BuildConfig.DEBUG")
    else:
        bad("logAuto 没有 DEBUG 门控的 logcat 镜像（无头跑就读不到它停在哪一步）")
    if len(re.findall(r'Log\.i\("AutoReply"', cap)) > 1:
        bad("AutoReply 日志有多处（可能有没门控的，正式包会把对方原话写进系统日志）")
    else:
        ok("AutoReply 日志只有一处（全部在 DEBUG 门控里）")

    # 8. 帮助文本列的子命令都能 dispatch
    help_txt = "\n".join(
        ln for ln in sh_raw.splitlines() if ln.lstrip().startswith("#") and "local-dev.sh" in ln
    )
    subcmds = sorted(set(re.findall(r"local-dev\.sh\s+([a-z]+)", help_txt)))
    case_block = ""
    m = re.search(r"case\s+\"?\$\{1", sh)
    if m:
        case_block = sh[m.start():]
    missing = [c for c in subcmds if c != "help" and not re.search(r"\b%s\|" % c, case_block)
               and not re.search(r"\|%s\b" % c, case_block)]
    if subcmds and not missing:
        ok("帮助里列的 %d 个子命令都能 dispatch" % len(subcmds))
    else:
        bad("帮助里这些子命令没有 dispatch 分支：%s（会走 help 静默退出 0）"
            % (", ".join(missing) or "（帮助文本为空）"))

    print()
    if fail:
        print("本机联调有 %d 处接不上。" % fail)
        print("这些全是 CI 抓不到的：脚本不进包、模拟器不在仓库、debug 清单只有本地构建才用。")
        return 1
    print("本机联调 %d 项接缝正常。" % n_pass)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
