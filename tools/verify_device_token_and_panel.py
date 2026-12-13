#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
「下游设备要被后台看见」这条链上，两处最容易一半对一半错的地方。

## 一、上报令牌（2026-12-13 现场：地址填对了，编号一直「还没上报成功过」）

开发版原来一律发裸 `deviceId`，注释写着「relay 的 open 模式认它」。可分发时
中转填的是 `AUTH_MODE=pinned` —— pinned 只认「点后面 = SHARED_KEY」，裸 id 一律 401。
症状极难查：地址是对的、请求也确实发出去了，回来的只有一句「令牌不对」，
它既不说"你发的是什么形状"，也不说该改成什么。

开发版手填的 Key 本来就是中转令牌（`phone720.<SHARED_KEY>`），所以按形状认它。
**绝不能用 llmApiKey 无条件兜底**：那是真上游 Key，发到上报口就等于写进对方日志 ——
这正是当初不敢用它的原因。

判据守：
1. 只有一份判据 `reportToken`，三处（心跳 / 现场包 / 补传）都调它，不许再散落旧写法；
2. 分发版优先 llmApiKey（pinned 形状）；
3. 开发版认 `<id>.<secret>`：id 6~32 位、secret ≥16 位。门槛不能放宽 ——
   有些第三方网关的 key 也带点（`sk-xxx.yyy`），点后只有三五位，放过去就把真 Key 发出去了；
4. 不是那个形状就回退裸 deviceId —— 回退项**不能**是 llmApiKey；
5. 401 的文案要能直接告诉人怎么改（现场只看到"令牌不对"会去查地址）。

## 二、一键开局（用户要求：在 VS Code 里一跑就起中转 + 打开面板）

面板地址带 `?token=`，每天都要先去 relay.env 抄一遍，抄错就是 403。自动打开
必须放在 listen 回调里 —— 放在启动前那一下就必然 ERR_CONNECTION_REFUSED，
看起来像"中转起不来"。所以判据要查**调用点在哪一块**，不是查函数存在。

另外端口被占是"起不来"的头号原因（双击两次、旧窗口没关、Termux 上 node 没退）。
不接 `error` 事件的话 Node 直接抛栈，那一屏看着像程序坏了。
"""
import json
import os
import re

ROOT = os.environ.get("AR_ROOT") or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DIAG = os.path.join(ROOT, "app", "src", "main", "java", "com", "autoreply", "app", "core", "diag", "Diag.kt")
JS = os.path.join(ROOT, "relay", "relay.js")
BAT = os.path.join(ROOT, "relay", "start-windows.bat")
TASKS = os.path.join(ROOT, ".vscode", "tasks.json")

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


def strip_comment_lines(text):
    """只去掉「整行注释」，不碰行内 —— 源码里有 `http://`，粗暴切 `//` 会把 URL 砍断。

    KDoc 每一行以 `*` 开头，块注释开头是 `/*`，够用。行内注释（`x = 1 // 说明`）
    留着不影响下面的判据：判据查的都是完整代码行/片段。
    """
    out = []
    in_block = False
    for line in text.splitlines():
        s = line.strip()
        if in_block:
            if "*/" in s:
                in_block = False
            out.append("")
            continue
        if s.startswith("/*"):
            if "*/" not in s:
                in_block = True
            out.append("")
            continue
        if s.startswith("//") or s.startswith("*"):
            out.append("")
            continue
        out.append(line)
    return "\n".join(out)


def block_from(text, idx):
    """从 idx 之后第一个 `{` 开始按花括号配对，返回整块（含两端）。

    不用"从某字符全局 find"那种定位：本项目已经踩过 —— 单字符 anchor 会在
    `package` 行就命中，切出的是文件里第一块花括号，于是所有检查都在看同一段代码。
    """
    b = text.find("{", idx)
    if b < 0:
        return None
    depth = 0
    for j in range(b, len(text)):
        c = text[j]
        if c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0:
                return text[b:j + 1]
    return None


def fn_block(text, sig):
    i = text.find(sig)
    if i < 0:
        return None
    return block_from(text, i + len(sig))


# ---------------------------------------------------------------- 一、上报令牌

print("== 1. 上报令牌：只有一份判据，形状不对不硬发 ==")

if not os.path.isfile(DIAG):
    bad("找不到 Diag.kt：%s" % DIAG)
    diag = ""
else:
    diag = strip_comment_lines(read(DIAG))

tok = fn_block(diag, "private fun reportToken(cfg: AppConfig): String")
if not tok:
    bad("没有 reportToken(cfg) —— 三处上报又各写各的取值了")
else:
    ok("reportToken 存在（唯一取值点）")

    if re.search(r"if\s*\(\s*cfg\.distributionEnabled\s*\)\s*return\s+cfg\.llmApiKey", tok):
        ok("分发版优先 llmApiKey（pinned 形状）")
    else:
        bad("分发版没有优先 llmApiKey —— 分发模式会上报裸 id，一律 401")

    if "looksLikeRelayToken(typed)" in tok:
        ok("开发版按形状认中转令牌")
    else:
        bad("开发版没有走 looksLikeRelayToken —— 手填 `id.key` 会被忽略")

    if re.search(r"else\s+cfg\.deviceId|:\s*cfg\.deviceId", tok):
        ok("回退是裸 deviceId（open 模式认它）")
    else:
        bad("回退项不是 cfg.deviceId —— 会不会拿 llmApiKey 兜底了？那是真 Key")

    if "cfg.llmApiKey" in tok.split("return")[-1]:
        bad("回退分支里出现了 llmApiKey —— 真上游 Key 会发到上报口")

shape = fn_block(diag, "private fun looksLikeRelayToken")
if not shape:
    bad("没有 looksLikeRelayToken —— 形状判断没落地")
else:
    ok("looksLikeRelayToken 存在")

    if re.search(r"secret\.length\s*>=\s*16", shape):
        ok("secret ≥16 位（第三方 `sk-x.y` 挡在外面）")
    else:
        bad("secret 门槛被放宽（<16）—— 带点的第三方 key 会被当成令牌发出去")

    if "TOKEN_ID" in shape and "TOKEN_SECRET" in shape:
        ok("id / secret 两个字符集都查了")
    else:
        bad("只查了其中一个字符集 —— 点前/点后有一个会放过非法字符")

    if re.search(r"i\s*<=\s*0|i\s*<\s*0|indexOf\('\.'\)", shape):
        ok("点必须在中间（点前/点后都不为空）")
    else:
        bad("没查点的位置 —— `.abc` / `abc.` 会被当成令牌")

if not re.search(r'TOKEN_ID\s*=\s*Regex\("\^\[A-Za-z0-9_-\]\{6,32\}\$"\)', diag):
    bad("TOKEN_ID 不是 `^[A-Za-z0-9_-]{6,32}$` —— 与 relay 的 deviceFromToken 不一致，发过去照样 401")
else:
    ok("TOKEN_ID 与 relay 的 id 规则一致（6~32 位）")

calls = diag.count("reportToken(cfg)")
if calls >= 3:
    ok("三处上报共用 %d 次调用" % calls)
else:
    bad("只有 %d 处调 reportToken —— 少的那处还在自己取值" % calls)

legacy = re.findall(r"if\s*\(\s*cfg\.distributionEnabled\s*\)\s*cfg\.llmApiKey\s+else\s+cfg\.deviceId", diag)
if legacy:
    bad("还留着旧的散落写法 %d 处（`if (distributionEnabled) llmApiKey else deviceId`）" % len(legacy))
else:
    ok("旧写法已清空（不会再出现一半对一半）")

# 只看 401 那一句所在函数，不在全文里找：注释里也写着这些词，
# 全文找等于恒真（本项目的老毛病：查到了注释/文档字符串）。
send_fn = fn_block(diag, "private fun send(url: String, token: String, body: String, proxy: String): Int")
if not send_fn:
    bad("找不到 send() —— 401 文案无从查起")
else:
    line401 = ""
    for ln in send_fn.splitlines():
        if re.search(r"\b401\b", ln):
            line401 = ln
            break
    if not line401:
        bad("send() 里没有 401 分支")
    elif ("中转假KEY" in send_fn or "AUTH_MODE" in send_fn or "设备ID." in send_fn):
        ok("401 文案给了下一步（改成 `设备ID.中转假KEY` 或 open）")
    else:
        bad("401 只说「令牌不对」—— 现场会去查地址")


# ---------------------------------------------------------------- 二、一键开局

print("== 2. 一键开局：端口就位后开面板，端口被占要出声 ==")

if not os.path.isfile(JS):
    bad("找不到 relay.js")
    js = ""
else:
    js = strip_comment_lines(read(JS))

fn = fn_block(js, "function openAdminPage()")
if not fn:
    bad("没有 openAdminPage() —— 自动开面板没落地")
else:
    ok("openAdminPage 存在")

    if re.search(r"OPEN_ADMIN", fn) and re.search(r"\^\(1\|true\|yes\|on\)\$", fn):
        ok("只认 1/true/yes/on（不会因为写了 `0` 也开）")
    else:
        bad("OPEN_ADMIN 的判断丢了 —— 设成 0 也会弹浏览器")

    if "/admin" in fn and "?token=" in fn and "encodeURIComponent(ADMIN_TOKEN)" in fn:
        ok("URL 带真 token（不用手抄，抄错就是 403）")
    else:
        bad("URL 没拼 `?token=` 或没编码 —— 打开的是 403 页")

listen_at = js.find("server.listen(")
listen_block = block_from(js, listen_at) if listen_at >= 0 else None
if not listen_block:
    bad("找不到 server.listen 回调")
else:
    if "openAdminPage();" in listen_block:
        ok("调用点在 listen 回调里（端口真的就位才开）")
    else:
        bad("openAdminPage 不在 listen 回调里 —— 启动前就开，必然 ERR_CONNECTION_REFUSED")

if re.search(r"server\.on\('error'", js):
    if "EADDRINUSE" in js and "已被占用" in js:
        ok("端口被占给一句人话（不再抛栈）")
    else:
        bad("接了 error 事件但没认 EADDRINUSE")
else:
    bad("没接 server.on('error') —— 双击两次就是一屏异常栈")

bat = ""
if not os.path.isfile(BAT):
    bad("找不到 start-windows.bat")
else:
    with open(BAT, "rb") as f:
        raw = f.read()
    bat = raw.decode("ascii", "replace")
    lone = raw.count(b"\n") - raw.count(b"\r\n")
    if re.search(r"if not defined OPEN_ADMIN set \"OPEN_ADMIN=1\"", bat):
        ok("启动脚本默认开面板（`if not defined`，env 里能覆盖）")
    else:
        bad("启动脚本没设 OPEN_ADMIN —— 双击 bat 不会开面板")
    if bat.find("OPEN_ADMIN=1") < bat.find("\nnode relay.js"):
        ok("OPEN_ADMIN 在 node 之前设好")
    else:
        bad("OPEN_ADMIN 设得比 node 还晚 —— 它读到的是空")
    if lone == 0:
        ok("bat 仍是全 CRLF")
    else:
        bad("bat 出现 %d 个孤立 LF —— cmd 会把 for /f 拆坏" % lone)

if not os.path.isfile(TASKS):
    bad("没有 .vscode/tasks.json —— 在 VS Code 里还得手敲")
else:
    try:
        with open(TASKS, encoding="utf-8-sig") as f:
            data = json.load(f)
    except Exception as e:
        data = None
        bad("tasks.json 不是合法 JSON（%s）—— 注意 JSON 不支持 // 注释" % e)
    if data:
        tasks = data.get("tasks") or []
        build = [t for t in tasks if isinstance(t.get("group"), dict) and t["group"].get("isDefault")]
        if build:
            ok("有一个默认 build 任务（Ctrl+Shift+B 直接跑）")
            t = build[0]
            joined = " ".join(str(x) for x in (t.get("args") or []))
            if "start-all.bat" in joined:
                ok("默认任务指向 start-all.bat（门户 + 中转 + 后台一把起）")
            elif "start-windows.bat" in joined:
                ok("默认任务指向 start-windows.bat（只起中转）")
            else:
                bad("默认任务没指向启动脚本（args=%r）" % joined)
            if (t.get("command") or "").lower() in ("cmd", "cmd.exe"):
                ok("用 cmd 启动（.bat 不经 cmd 会直接失败）")
            else:
                bad("command 不是 cmd —— .bat 在 process 型任务里跑不起来")
        else:
            bad("没有 isDefault 的 build 任务 —— Ctrl+Shift+B 会问你要跑哪个")

print()
if fail:
    print("[verify_device_token_and_panel] %d 项不通过" % fail)
    raise SystemExit(1)
print("[verify_device_token_and_panel] 全部通过")
