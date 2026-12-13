#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
verify_bottom_guard.py 的反向验证。

每一向都把代码弄成「真机上会出现的那个样子」，然后要求判据**必须**变红。
某一向是绿的，说明那条判据恒真 —— 本项目已经抓到过六种：读注释、单字符锚点、
只查子串不查条件、查函数名不查分支、写死行尾、把 detail 文案当成执行。

另有一条同样重要：**MISS 也算失败**。锚点找不到时，那一向根本没构造出来，
判据当然不会红 —— 看着像"判据很准"，其实是"什么都没改"。

跑法：python tools/_rev_bottom_guard.py
"""
import os
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
VERIFY = os.path.join(ROOT, "tools", "verify_bottom_guard.py")

FILES = [
    "app/src/main/java/com/autoreply/app/platform/NodeQuery.kt",
    "app/src/main/java/com/autoreply/app/capture/CaptureService.kt",
    "app/src/main/java/com/autoreply/app/platform/ReplyRunner.kt",
]


def make_copy():
    tmp = tempfile.mkdtemp(prefix="revbottom_")
    for rel in FILES:
        src = os.path.join(ROOT, rel)
        dst = os.path.join(tmp, rel)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        shutil.copyfile(src, dst)
    return tmp


def rd(p):
    with open(p, "rb") as f:
        return f.read()


def wr(p, raw):
    with open(p, "wb") as f:
        f.write(raw)


def sub(path, old, new):
    raw = rd(path)
    if old not in raw:
        raise AssertionError("MISS 锚点 %r in %s" % (old[:70], os.path.basename(path)))
    wr(path, raw.replace(old, new, 1))


def run(tmp_root):
    p = subprocess.run(
        [sys.executable, VERIFY],
        cwd=ROOT,
        env={**os.environ, "AR_ROOT": tmp_root},
        capture_output=True,
        text=True,
    )
    return p.returncode, p.stdout



def del_line(path, stripped):
    """按「去掉行首尾空白后完全相等」删掉一行。

    锚点必须整行相等：`lastScrollAt = 0L` 在 NodeQuery 里出现两次，上面那次是
    `private var lastScrollAt = 0L`（声明）—— 拿子串替换会先撞上它，
    改的是声明不是逻辑，判据照样绿。
    """
    raw = rd(path)
    lines = raw.split(b"\n")
    for i, line in enumerate(lines):
        if line.strip() == stripped:
            del lines[i]
            wr(path, b"\n".join(lines))
            return
    raise AssertionError("MISS 行 %r" % stripped.decode("utf-8"))


def sub_in_line(path, line_needle, old, new):
    """只改「含 line_needle 的那一行」里的 old → new（同样是为了不误伤别处）。"""
    raw = rd(path)
    lines = raw.split(b"\n")
    for i, line in enumerate(lines):
        if line_needle in line and old in line:
            lines[i] = line.replace(old, new, 1)
            wr(path, b"\n".join(lines))
            return
    raise AssertionError("MISS 行 %r / %r" % (line_needle.decode("utf-8"), old.decode("utf-8")))

CASES = []


def case(name):
    def deco(fn):
        CASES.append((name, fn))
        return fn
    return deco


@case("R1 不破 2 秒节流（上滑后这次根本不滚，读数一模一样）")
def r1(tmp):
    del_line(os.path.join(tmp, FILES[0]), b"lastScrollAt = 0L")


@case("R2 keepTail 时照样回退到上滑那屏（底部新到的招呼被丢掉）")
def r2(tmp):
    sub(os.path.join(tmp, FILES[0]),
        b"if (keepTail) mergeTail(beforeScroll, afterScroll) else beforeScroll",
        b"beforeScroll")


@case("R3 mergeTail 返回到底那屏（整段真实对话被替换掉）")
def r3(tmp):
    sub(os.path.join(tmp, FILES[0]),
        b"        return if (tail.isEmpty()) before else before + tail",
        b"        return after")


@case("R4 readBottomTail 不传 keepTail（照样回退）")
def r4(tmp):
    sub(os.path.join(tmp, FILES[0]),
        b"readMessages(root, profile, scrollToBottom = true, keepTail = true)",
        b"readMessages(root, profile, scrollToBottom = true)")


@case("R5 演示主循环的闸门被删（回到「末条是我方就切走」）")
def r5(tmp):
    p = os.path.join(tmp, FILES[1])
    raw = rd(p).decode("utf-8")
    start = raw.find("// ---- 「最后一句是我方说的」只有**到底了**才算数 ----")
    if start < 0:
        raise AssertionError("MISS 注释锚点（删闸门的起点）")
    end = raw.find("val lastOther = messages.lastOrNull { it.fromOther }", start)
    if end < 0:
        raise AssertionError("MISS lastOther 锚点")
    wr(p, (raw[:start] + raw[end:]).encode("utf-8"))


@case("R6 闸门挪到 lastOther 之后（跳过判定已经做完，补滚没用）")
def r6(tmp):
    p = os.path.join(tmp, FILES[1])
    raw = rd(p).decode("utf-8")
    start = raw.find("if (batchActive && !justFilled && messages.isNotEmpty()")
    if start < 0:
        raise AssertionError("MISS 闸门锚点")
    end = raw.find("        val lastOther = messages.lastOrNull { it.fromOther }", start)
    if end < 0:
        raise AssertionError("MISS lastOther 锚点")
    guard = raw[start:end]
    tail = raw[end:end + len("        val lastOther = messages.lastOrNull { it.fromOther }") + 40]
    after_line = raw.find("\n", end + 10)
    rest = raw[after_line + 1:]
    wr(p, (raw[:start] + tail + "\n" + guard + rest).encode("utf-8"))


@case("R7 闸门条件写反：末条是对方才滚（永久救不到本 bug）")
def r7(tmp):
    raw = rd(os.path.join(tmp, FILES[1]))
    old = b"&& !messages.last().fromOther"
    if old not in raw:
        raise AssertionError("MISS 条件锚点")
    wr(os.path.join(tmp, FILES[1]), raw.replace(old, b"&& messages.last().fromOther", 1))


@case("R8 手动生成的路径没接（点生成能回、演示照样跳）")
def r8(tmp):
    p = os.path.join(tmp, FILES[2])
    raw = rd(p).decode("utf-8")
    start = raw.find("if (messages.isNotEmpty() && !messages.last().fromOther) {")
    if start < 0:
        raise AssertionError("MISS runOnce 闸门锚点")
    end = raw.find("        // 上下文来源计数", start)
    if end < 0:
        raise AssertionError("MISS 上下文来源计数锚点")
    wr(p, (raw[:start] + raw[end:]).encode("utf-8"))


@case("R9 mergeTail 按正文认人（对方重复同一句会被吞掉）")
def r9(tmp):
    sub(os.path.join(tmp, FILES[0]),
        b"(it.fromOther to it.text) !in seen",
        b"it.text !in seen")


@case("R10 只留最后一条（底部一排卡接不完，仍会漏掉招呼）")
def r10(tmp):
    sub_in_line(os.path.join(tmp, FILES[0]), b"!in seen", b".takeLast(2)", b".takeLast(0)")


def main():
    failed = []
    for name, fn in CASES:
        tmp = make_copy()
        try:
            fn(tmp)
        except AssertionError as e:
            failed.append((name, "MISS %s" % e))
            shutil.rmtree(tmp, ignore_errors=True)
            continue
        code, out = run(tmp)
        shutil.rmtree(tmp, ignore_errors=True)
        if code == 0:
            failed.append((name, "判据仍全绿 —— 这一向恒真"))
        else:
            bad = [l.strip() for l in out.splitlines() if l.strip().startswith("FAIL")]
            print("  ✓ 红 %-52s %s" % (name, bad[0] if bad else "(无 FAIL 行，但退出码非 0)"))

    print()
    if failed:
        for name, why in failed:
            print("  ✗ 绿 %-52s %s" % (name, why))
        print("\n反向验证未通过：%d/%d 向没红。" % (len(failed), len(CASES)))
        return 1
    print("反向验证通过：%d 向全红。" % len(CASES))
    return 0


if __name__ == "__main__":
    sys.exit(main())
