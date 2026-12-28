#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
方案稿 4.3：版本指纹 + 安全模式（审稿 P1 #3）。

## 为什么要有这一层

读屏配置（`assets/profiles.json` 的选择器）是**对着某个平台版本的界面 dump 写出来的**。
平台一升级，viewId / 布局一变，同一套选择器就可能从「命中 8 条消息」变成「0 条」
或**误命中**。受影响的不是「回复好不好」，是「往错的地方写」：
输入框找不到 → 点边缘兜底 → 可能点在别处；或者把一句话填进压根不是输入框的 EditText。

所以「写」之前加一道闸：
- **配置指纹** `ProfileFingerprint.configFingerprint(profile)`：只看影响读写的字段；
- **运行时指纹** `runtimeFingerprint`：设备上该 App 的 `versionName|versionCode`；
- **安全模式** `verdict(profile, runtime, baseline)`：`WRITE` / `READ_ONLY` / `UNKNOWN`。

`ReplyRunner` 在 `runOnMain` 算一次 `ProfileFingerprintStore.verdictFor(service, profile)`，
随 `deliver(...)` 传下去；非 `WRITE` 时 **Fill / Hold 都不写**（不填框、不点发送/兜底、
不写剪贴板），只生成草稿并说清「只读模式」。

## 判据

1. 纯逻辑文件存在，三态 / 两指纹 / canWrite 齐全，hint 文案带「只读不写」；
2. Android 侧 Store 存在：runtimeFingerprint / baseline / confirmBaseline / verdictFor / clearBaseline；
3. ReplyRunner 接入：`verdictFor(service, profile)`、`!verdict.mode.canWrite()` 闸在
   `deliver` 的写侧之前（Fill 与 Hold 都要拦），`finish` 文案带「只读模式」，且 **WRITE 路径不变**
   （没有把 `TextWriter.write` 删掉/挪进闸里）；
4. JUnit `ProfileFingerprintTest.kt` 存在且 `@Test` 数量 ≥ 8；
5. `UiSurface.profileSignature` 还在（4.1 的接口契约不动），`NodeQuery.kt` 不碰。
"""
import os
import re

ROOT = os.environ.get("AR_ROOT") or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
J = os.path.join(ROOT, "app", "src", "main", "java", "com", "autoreply", "app")
SURF = os.path.join(J, "platform", "surface")
FP = os.path.join(SURF, "ProfileFingerprint.kt")
STORE = os.path.join(SURF, "ProfileFingerprintStore.kt")
RUNNER = os.path.join(J, "platform", "ReplyRunner.kt")
IFACE = os.path.join(SURF, "UiSurface.kt")
TEST = os.path.join(ROOT, "app", "src", "test", "java", "com", "autoreply", "app", "ProfileFingerprintTest.kt")

fail = 0


def bad(msg):
    global fail
    fail += 1
    print("  FAIL " + msg)


def ok(msg):
    print("  ok   " + msg)


def read(p):
    with open(p, encoding="utf-8") as f:
        return f.read()


def strip_comments(src):
    """剥 // 与 /* */ 注释（保留换行）；字符串里的 // 保住。"""
    src = re.sub(r"/\*.*?\*/", lambda m: "\n" * m.group(0).count("\n"), src, flags=re.S)
    out = []
    for line in src.splitlines():
        res, in_s, q, i = [], False, "", 0
        while i < len(line):
            c = line[i]
            if in_s:
                if c == "\\":
                    res.append(line[i:i + 2]); i += 2; continue
                if c == q:
                    in_s = False
                res.append(c); i += 1
                continue
            if c in "\"'":
                in_s, q = True, c
                res.append(c); i += 1
                continue
            if c == "/" and i + 1 < len(line) and line[i + 1] == "/":
                break
            res.append(c); i += 1
        out.append("".join(res))
    return "\n".join(out)


def main():
    print("1) ProfileFingerprint.kt：纯逻辑（三态 / 两指纹 / 闸）")
    if not os.path.isfile(FP):
        bad("ProfileFingerprint.kt 不存在")
        fp = ""
    else:
        fp = strip_comments(read(FP))
        for kw in ("enum class Mode", "WRITE", "READ_ONLY", "UNKNOWN",
                   "data class Verdict", "fun configFingerprint(",
                   "fun runtimeFingerprint(", "fun verdict(", "fun canWrite()"):
            if kw in fp:
                ok("有 %s" % kw)
            else:
                bad("ProfileFingerprint 缺 %s" % kw)
        if 'base == runtime -> Verdict(Mode.WRITE' in fp:
            ok("基线一致 → WRITE")
        else:
            bad("verdict 没有「基线一致 → WRITE」分支")
        if "runtime.isBlank()" in fp and "base.isBlank()" in fp:
            ok("runtime 空 / 基线空 → UNKNOWN（两条分开说）")
        else:
            bad("verdict 缺「runtime 空 / 基线空 → UNKNOWN」")
        if "只读不写" in fp:
            ok("文案带「只读不写」")
        else:
            bad("hint 文案没带「只读不写」")
        # 配置指纹必须只看读写字段：不能把整段 json / 别的平台也混进来
        if "profile.messageList" in fp and "profile.input" in fp and "profile.send" in fp:
            ok("配置指纹覆盖 messageList / input / send")
        else:
            bad("配置指纹没收 messageList / input / send 这些读写字段")

    print("\n2) ProfileFingerprintStore.kt：Android 侧（PackageManager + SharedPreferences）")
    if not os.path.isfile(STORE):
        bad("ProfileFingerprintStore.kt 不存在")
        store = ""
    else:
        store = strip_comments(read(STORE))
        for kw in ("fun runtimeFingerprint(", "fun baseline(",
                   "fun confirmBaseline(", "fun verdictFor(", "fun clearBaseline("):
            if kw in store:
                ok("有 %s" % kw)
            else:
                bad("ProfileFingerprintStore 缺 %s" % kw)
        if "getPackageInfo(" in store and "longVersionCode" in store:
            ok("runtimeFingerprint 读 versionName + longVersionCode")
        else:
            bad("runtimeFingerprint 没读包版本（getPackageInfo / longVersionCode）")
        if "ProfileFingerprint.verdict(" in store:
            ok("verdictFor 委托纯逻辑 verdict")
        else:
            bad("verdictFor 没委托 ProfileFingerprint.verdict")
        if "putString(" in store and "getString(" in store:
            ok("基线落 SharedPreferences（putString/getString）")
        else:
            bad("基线没落盘（无 putString/getString）")

    settings = strip_comments(read(os.path.join(J, "ui", "SettingsActivity.kt")))
    if ("refreshers.add { refreshVersions(versions) }" in settings
            and "ProfileFingerprintStore.confirmBaseline(this, pkg, v.runtime)" in settings
            and "ProfileFingerprintStore.clearBaseline(this, pkg)" in settings):
        ok("设置页有版本刷新、确认及撤销入口")
    else:
        bad("设置页缺少版本确认闭环")
    if os.path.isfile(STORE) and "ProfileFingerprint.canConfirm(pkg, shown, Profiles.forPackage(pkg), rt)" in store:
        ok("确认前核对配置与弹窗版本")
    else:
        bad("未复核用户看到的版本")

    print("\n3) ReplyRunner：写侧闸 ≥ 安全模式")
    if not os.path.isfile(RUNNER):
        bad("ReplyRunner.kt 不存在")
        rr = ""
    else:
        rr = strip_comments(read(RUNNER))
        if "ProfileFingerprintStore.verdictFor(service, profile)" in rr:
            ok("runOnMain 调 verdictFor(service, profile)")
        else:
            bad("ReplyRunner 没有接 ProfileFingerprintStore.verdictFor")
        if re.search(r"val modeVerdict: ProfileFingerprint\.Verdict\s*=", rr):
            ok("modeVerdict 声明为 ProfileFingerprint.Verdict（强类型）")
        else:
            bad("ReplyRunner 没声明 modeVerdict: ProfileFingerprint.Verdict")
        if "initialVerdict = modeVerdict" in rr:
            ok("主路径 deliver(..., initialVerdict = modeVerdict)")
        else:
            bad("runOnMain 的 deliver 没传 verdict")
        if "runGreetOnly(pkg, profile, peer, onDone, modeVerdict)" in rr:
            ok("打招呼短路也拿到同一份判定")
        else:
            bad("runGreetOnly 没传 modeVerdict（打招呼会绕过安全模式）")
        if "ProfileFingerprint.forDelivery(" in rr and rr.count("ProfileFingerprintStore.verdictFor(service, profile)") >= 2:
            ok("交付前复查版本授权")
        else:
            bad("交付前未复查版本授权")
        m_gate = re.search(r"if \(!verdict\.mode\.canWrite\(\) && outcome is ReplyFlow\.Outcome\.Fill\)", rr)
        if not m_gate:
            bad("deliver 没有「非 WRITE 且 Fill → 只读」的闸")
            i_gate = -1
        else:
            ok("deliver 有非 WRITE 闸（!verdict.mode.canWrite()）")
            i_gate = m_gate.start()
        i_clip = rr.find("if (writeToClipboard && outcome is ReplyFlow.Outcome.Fill)")
        i_write = rr.find("val write = TextWriter.write(service, profile, parts.first())")
        if i_gate >= 0 and i_clip > i_gate and i_write > i_gate:
            ok("闸在剪贴板分支与 TextWriter.write 之前（只读时两条写路都进不来）")
        else:
            bad("闸的位置不对：必须在 writeToClipboard 分支和 TextWriter.write 之前")
        if "只读模式：草稿已生成，未填入" in rr:
            ok("只读时 finish 文案说清「草稿已生成，未填入」")
        else:
            bad("只读模式没有给人看的「草稿已生成，未填入」文案")
        # Hold 分支也在只读模式下拦剪贴板（它在闸之外，因为闸只拦 Fill）
        m_hold = re.search(r"is ReplyFlow\.Outcome\.Hold ->.*?(?=is ReplyFlow\.Outcome\.Wait)", rr, re.S)
        if m_hold and "readOnly" in m_hold.group(0) and "if (readOnly) false else sink.copyToClipboard" in m_hold.group(0):
            ok("Hold 分支只读时不写剪贴板")
        else:
            bad("Hold 分支在只读模式下仍会写剪贴板")
        # WRITE 路径不得被改坏：原三通道调用必须还在
        for needle, what in (
            ("sink.copyToClipboard(parts.first())", "Fill 的剪贴板兜底"),
            ("tracker.markPending(peer, parts.first(), now)", "SentTracker 挂起基线"),
            ("DraftQueue.reset(", "断句队列 reset"),
        ):
            if needle in rr:
                ok("WRITE 路径仍在：%s" % what)
            else:
                bad("WRITE 路径被删/改：缺 %s" % what)

    print("\n4) JUnit：ProfileFingerprintTest.kt（纯 JVM，脱离 Android 跑）")
    if not os.path.isfile(TEST):
        bad("ProfileFingerprintTest.kt 不存在")
    else:
        t = read(TEST)
        n = len(re.findall(r"@Test", t))
        if n >= 8:
            ok("ProfileFingerprintTest 有 %d 个 @Test（≥8）" % n)
        else:
            bad("ProfileFingerprintTest 只有 %d 个 @Test（应 ≥8）" % n)
        for kw in ("configFingerprint(", "runtimeFingerprint(", "canWrite()",
                   "Mode.READ_ONLY", "Mode.UNKNOWN", "Mode.WRITE"):
            if kw in t:
                ok("单测覆盖 %s" % kw)
            else:
                bad("单测缺 %s" % kw)

    print("\n5) 4.1 接口契约不动：UiSurface.profileSignature 仍在，NodeQuery 不碰")
    if os.path.isfile(IFACE) and "fun profileSignature(" in read(IFACE):
        ok("UiSurface 仍有 fun profileSignature(")
    else:
        bad("UiSurface.profileSignature 被删了（4.1 接口契约）")

    print()
    if fail:
        print("FAILED: %d" % fail)
        raise SystemExit(1)
    print("verify_profile_fingerprint: 全部通过")


if __name__ == "__main__":
    main()
