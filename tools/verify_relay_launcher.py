#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
「中转如果是本机的话，relay.js 怎么更新」—— 本机这条启动路径要能被复现，而不是靠记忆。

## 为什么要有这个文件

README 里的起法是 `KEY=value node relay.js`，那是 bash 语法。这台机器是 PS 5.1：
`UPSTREAM_KEY=sk-xxx node relay.js` 会被当成一条命令名，环境变量**一个都不生效** ——
relay 起来了、端口通了、每个请求却 500，而报错看起来像「上游 Key 失效」。

启动脚本自身也容易被两个地方悄悄弄坏，两种都不报错：

  · **行尾**：LF-only 的 .env 会让 cmd 的 `for /f` 吞掉第一条数据行。
    2026-12-13 实测：relay.env 存成 LF，探针里 GOT 从 SHARED_KEY 才开始，
    UPSTREAM_KEY 整行消失 → relay 启动日志打「没设 UPSTREAM_KEY」，
    而文件里明明写着。判据必须是"文件里有没有 CR"这种机器能查的东西。
  · **把 Key 写进脚本**：写进仓库文件之后，换 Key = 改代码，且历史留底。

## 判据守什么

1. 启动脚本是 cmd 能读的形态（纯 ASCII、全 CRLF、首行 @echo off）；
2. 配置只从 relay.env 来，脚本里不许出现真 Key；
3. 缺变量要出声，且判断用 `if not defined`（不受 `%VAR%` 展开时机影响）；
4. 没有 relay.env 就**不起服务**（空 Key 起服务比不启动更难查）；
5. 退出码留住（崩了别让窗口一闪而过像成功）；
6. 模板同样 CRLF、键名与 relay.js 真读的变量一致（写错名 = 静默少一项）；
7. relay.env 在 .gitignore 里，模板不在（否则新人 clone 下来没有模板）。
"""
import os
import re

ROOT = os.environ.get("AR_ROOT") or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RELAY = os.path.join(ROOT, "relay")
BAT = os.path.join(RELAY, "start-windows.bat")
EXAMPLE = os.path.join(RELAY, "relay.env.example")
JS = os.path.join(RELAY, "relay.js")
GITIGNORE = os.path.join(ROOT, ".gitignore")

fail = 0


def bad(msg):
    global fail
    fail += 1
    print("  FAIL " + msg)


def ok(msg):
    print("  ok   " + msg)


def read_bytes(p):
    with open(p, "rb") as f:
        return f.read()


def read_text(p):
    with open(p, encoding="utf-8") as f:
        return f.read()


def line_ending_report(raw):
    """(CRLF 数, 孤立 LF 数)。孤立 LF = 真正的 LF-only 行，cmd 的 for /f 会看它出问题。"""
    crlf = raw.count(b"\r\n")
    lone = raw.count(b"\n") - crlf
    return crlf, lone


def config_keys(text):
    """从 env 模板里取出赋值行的键名（跳过 # 注释与空行）。"""
    keys = []
    for line in text.splitlines():
        s = line.strip()
        if not s or s.startswith("#") or "=" not in s:
            continue
        keys.append(s.split("=", 1)[0].strip())
    return keys


def js_env_names(src):
    return set(re.findall(r"process\.env\.([A-Za-z0-9_]+)", src))


print("== 1. 启动脚本是 cmd 能读的形态 ==")
if not os.path.isfile(BAT):
    bad("relay/start-windows.bat 不存在：本机就没有一条能复现的启动路径")
    bat = ""
    raw_bat = b""
else:
    raw_bat = read_bytes(BAT)
    bat = raw_bat.decode("ascii", errors="replace")
    ok("relay/start-windows.bat 在")

if raw_bat:
    non_ascii = sum(1 for b in raw_bat if b > 127)
    if non_ascii:
        bad("脚本里有 %d 个非 ASCII 字节：cmd 在中文代码页下会把这些行读成乱码，"
            "而乱码行里的命令不会执行（症状是「某个变量莫名其妙没设」）" % non_ascii)
    else:
        ok("纯 ASCII（不受代码页影响）")

    crlf, lone = line_ending_report(raw_bat)
    if lone:
        bad("脚本里有 %d 个孤立 LF：cmd 解析 .bat 依赖 CRLF，`for /f ... do (` 会被拆行"
            "（真实症状是报 `'/f' 不是内部或外部命令`）" % lone)
    elif crlf == 0:
        bad("脚本一行 CRLF 都没有：整个文件会被当成一行")
    else:
        ok("全 CRLF（%d 行）" % crlf)

    first = raw_bat.split(b"\r\n")[0].strip().lower()
    if first != b"@echo off":
        bad("首行不是 @echo off（现在是 %r）：每条命令都会回显，看日志时噪音盖住关键行"
            % raw_bat.split(b"\r\n")[0][:40])
    else:
        ok("首行 @echo off")

print("== 2. 配置只从 relay.env 来，脚本里不许有真 Key ==")
if bat:
    if re.search(r'for\s+/f[^\r\n]*\(\\?"relay\.env\\?"\)', bat) or '"relay.env"' in bat:
        ok("从 relay.env 读配置")
    else:
        bad("没有从 relay.env 读配置：Key 要么写死在脚本里，要么根本没设")

    hard = re.search(r'set\s+"(UPSTREAM_KEY|SHARED_KEY|ADMIN_TOKEN)\s*=', bat)
    if hard:
        bad("脚本里硬编码了 %s：换 Key 要改代码，而且 git 历史里留底"
            % hard.group(1))
    else:
        ok("三个敏感项都没有硬编码赋值")

    if "sk-" in bat:
        bad("脚本里出现 `sk-`：上游 Key 的字面量不该进仓库文件")
    else:
        ok("脚本里没有上游 Key 字面量")

print("== 3. 缺变量要出声，判断不受展开时机影响 ==")
for name in ("UPSTREAM_KEY", "SHARED_KEY", "ADMIN_TOKEN"):
    if ("if not defined %s" % name) in bat:
        ok("%s：用 `if not defined`" % name)
    else:
        bad("%s 没有 `if not defined` 那条告警：空 Key 起服务，请求 500 时看不出是没配" % name)

# `%VAR%` 在 for 循环同块里会被提前展开，是这次差点漏掉的写法；
# 这条判据要求启动脚本里三种敏感项都用 defined 形式，不许混进旧的 %..% 判断。
old_form = re.findall(r'if\s+not\s+"%(UPSTREAM_KEY|SHARED_KEY|ADMIN_TOKEN)%"==',
                      bat)
if old_form:
    bad("仍然有 `if not \"%%%s%%\"==\"\"` 这种写法：在同一个括号块里它会读到展开前的空值，"
        "告警永远不响" % old_form[0])
else:
    ok("没有混用 `%VAR%` 判断")

print("== 4. 没有 relay.env 就不起服务 ==")
if "goto :noenv" in bat and ":noenv" in bat:
    ok("缺配置跳到 :noenv")
else:
    bad("没有 noenv 分支：缺配置时会带着空 Key 直接起服务")
tail = bat[bat.find(":noenv"):] if ":noenv" in bat else ""
if tail and "exit /b 1" in tail:
    ok("noenv 分支以 exit /b 1 结束（不会往下跑 node）")
elif bat:
    bad("noenv 分支没有 exit /b 1：走完提示还会继续往下把服务起起来")
if "relay.env.example" in tail:
    ok("提示里给了 `copy relay.env.example relay.env`")
elif bat:
    bad("noenv 提示里没告诉他从模板 copy 一份")

print("== 5. 真的去起 relay.js，且退出码留住 ==")
if re.search(r"^\s*node\s+relay\.js\s*$", bat, re.M):
    ok("最后一行起的是 `node relay.js`")
elif bat:
    bad("没有 `node relay.js` 那一行：脚本只设了变量，没起服务")
if 'set "RC=%ERRORLEVEL%"' in bat and "exit /b %RC%" in bat:
    ok("退出码经 RC 透出")
elif bat:
    bad("退出码没留住：node 崩了窗口也看不出，用户只会说\"它没反应\"")

print("== 6. 模板：同样 CRLF，键名与 relay.js 真读的一致 ==")
if not os.path.isfile(EXAMPLE):
    bad("relay/relay.env.example 不存在：新人没有可 copy 的模板")
    ex = ""
else:
    raw_ex = read_bytes(EXAMPLE)
    ex = raw_ex.decode("utf-8", errors="replace")
    if raw_ex[:3] == b"\xef\xbb\xbf":
        bad("模板带 BOM：第一行的键名会变成 `\\ufeffUPSTREAM_KEY`，for /f 读不到这个变量")
    else:
        ok("模板无 BOM")
    crlf_ex, lone_ex = line_ending_report(raw_ex)
    if lone_ex:
        bad("模板里有 %d 个孤立 LF：直接 copy 成 relay.env 就会吞掉第一行数据"
            "（2026-12-13 实测：UPSTREAM_KEY 整行消失）" % lone_ex)
    else:
        ok("模板全 CRLF（%d 行）" % crlf_ex)

    keys = config_keys(ex)
    for need in ("UPSTREAM_KEY", "SHARED_KEY", "ADMIN_TOKEN", "AUTH_MODE",
                 "DAILY_LIMIT", "PORT"):
        if need not in keys:
            bad("模板里没有 %s" % need)
    if all(k in keys for k in ("UPSTREAM_KEY", "SHARED_KEY", "ADMIN_TOKEN",
                               "AUTH_MODE", "DAILY_LIMIT", "PORT")):
        ok("六项必填都在模板里")

    js = read_text(JS)
    known = js_env_names(js)
    unknown = [k for k in keys if k not in known]
    if unknown:
        bad("模板里的 %s 不是 relay.js 读的变量名：写成这样不会报错，只是那一项永远不生效"
            % "、".join(unknown))
    else:
        ok("模板里每个键名都在 relay.js 的 process.env 里出现过")

    if re.search(r"sk-(?!x)", ex):
        bad("模板里像是填了真的上游 Key：模板入库，等于把 Key 交出去")
    else:
        ok("模板只有占位值")

    if "CRLF" in ex or "line ending" in ex.lower():
        ok("模板里写明了行尾要求")
    else:
        bad("模板没提行尾要求：用户用编辑器存成 LF，症状是\"第一个变量没生效\"，"
            "而报错完全指不到行尾")

print("== 7. relay.env 忽略、模板入库 ==")
gi = read_text(GITIGNORE) if os.path.isfile(GITIGNORE) else ""
# 只看**生效的规则**：注释里写「模板 relay.env.example 才入库」这句话本身
# 就含这个文件名，按子串判会得出"模板被忽略了"的相反结论（第一次跑就撞上了）。
lines = [x.strip() for x in gi.splitlines() if x.strip() and not x.strip().startswith("#")]
if any(x in ("/relay/relay.env", "relay/relay.env") for x in lines):
    ok(".gitignore 挡掉了 relay/relay.env")
else:
    bad(".gitignore 没挡 relay/relay.env：真 Key 会被一次 `git add -A` 带走")
if any("relay.env.example" in x for x in lines):
    bad(".gitignore 把 relay.env.example 也挡了：模板进不了库，别人 clone 下来没有参照")
else:
    ok("模板没有被忽略")
if any(x in ("/relay/apk/", "relay/apk/") for x in lines) or any(
        x == "*.apk" for x in lines):
    ok("下发的安装包不进库")

print()
if fail:
    print("SUMMARY: %d 项不通过" % fail)
    raise SystemExit(1)
print("SUMMARY: 全部通过（7 节）")
