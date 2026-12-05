#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""代码和内置资源里有没有不该进去的东西。

搬自达尔文 3.0 的 `darwin.py check`（E0 级、零 token 体检）：路由写没写清、
正文超没超行数、**引用的文件在不在、有没有密钥和个人路径**。
前三条本项目另有工具管，后一条一直是空的 —— 而它恰好是唯一会造成
不可逆后果的一条：key 一旦进了 git 历史，删掉文件也捞得回来。

扫三处，因为只有这三处值得扫：

  app/src/            —— 代码里写死的密钥会跟着 APK 发出去
  assets + strings.xml —— 这两样是**用户手机上能看到的**，写进个人绝对路径
                          等于把开发机的目录结构一起发出去
  local.properties / 环境变量 —— 这三个值（HELP_BASE_URL/HELP_API_KEY/HELP_MODEL）
                          会被 build.gradle.kts 写进 BuildConfig，随 APK 明文分发。
                          它**不在 app/src 下**，所以前两段永远扫不到它 —— 这是
                          "本机能过 CI 也过，包里却有真 key"的唯一通道。

不扫 tools/ 和 .workbuddy/：前者是本机脚本，后者本来就只有本机能读，
把它们的绝对路径报出来只会让人习惯性忽略这条检查。

用法：
    python tools/verify_no_secrets.py
"""
import io
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, "app", "src")

# 疑似凭据。宁可窄一点：误报一次，这条检查就会被当成噪音关掉。
SECRET_PATTERNS = [
    (r"sk-[A-Za-z0-9]{20,}", "OpenAI 风格的 key"),
    (r"sk-ant-[A-Za-z0-9\-_]{20,}", "Anthropic 风格的 key"),
    (r"ghp_[A-Za-z0-9]{30,}", "GitHub token"),
    (r"AKIA[0-9A-Z]{16}", "AWS access key"),
    (r"AIza[0-9A-Za-z\-_]{30,}", "Google API key"),
    # key = "很长的一串" —— 只认字面量，`config.llmApiKey` 这种属性访问不算
    (r'(?i)(?:api[_-]?key|apikey|secret|token|passwd|password)\s*[=:]\s*'
     r'["\'][A-Za-z0-9\-_.]{24,}["\']', "写死的凭据字面量"),
]

# 个人绝对路径。只查会进包的资源，代码注释里出现不算问题。
# 反斜杠数量不定：纯文本里是 `C:\Users`，Kotlin/JSON 源码里是 `C:\\Users`
# （转义），所以两种都要认，写成 {1,4} 而不是写死两个。
PATH_PATTERNS = [
    (r"[A-Za-z]:[/\\]{1,4}Users[/\\]{1,4}[^\\/\s\"']+", "Windows 用户目录"),
    (r"/Users/[A-Za-z][^/\s\"']*", "macOS 用户目录"),
    (r"/home/[a-z][^/\s\"']*", "Linux 用户目录"),
]

TEXT_EXT = {".kt", ".java", ".xml", ".json", ".md", ".txt", ".pro", ".gradle", ".kts", ".html", ".js"}

fail = 0


def scan(path, patterns, skip_comments):
    """逐个文件扫。skip_comments 为真时跳过 // 和 <!-- --> 里的内容。"""
    global fail
    rel = os.path.relpath(path, ROOT)
    try:
        text = io.open(path, encoding="utf-8", errors="replace").read()
    except Exception:
        return
    if skip_comments:
        text = re.sub(r"<!--[\s\S]*?-->", "", text)
        text = re.sub(r"(?m)^\s*(?://|\*|/\*).*$", "", text)
    for pat, why in patterns:
        for m in re.finditer(pat, text):
            line = text[:m.start()].count("\n") + 1
            hit = m.group(0)
            # 报位置和形状，不回显完整密钥 —— 这条输出会被贴进聊天记录。
            masked = hit[:12] + "…" if len(hit) > 14 else hit
            print("  FAIL %s:%d  %s：%s" % (rel, line, why, masked))
            fail += 1


# ---------------------------------------------------------------------------
# 会被内置进 APK 的三个助手值
#
# 这一段管的是**策略**，不是拼写错误。provider 的 key 当然允许存在，但不允许被
# 内置：一旦内置，它就不再是"我的密钥"，而是"这个包所有人的密钥"，并且能反编译
# 出来 —— 包已经装到别人手机上了，删文件也捞不回来。
#
# 允许内置的是**中转下发的设备令牌**（relay/relay.js 的 pinned 模式就是为这个写的）：
# 真 key 只在中转那台机器上，令牌可一键吊销、有日额度上限、泄露的损失有天花板。
# 所以判据不是"这串看着像不像随机码"，而是"拿到它能不能直接当 provider key 用"。
# ---------------------------------------------------------------------------

ASSIST_SLOTS = ("HELP_BASE_URL", "HELP_API_KEY", "HELP_MODEL")

# 直连这些域名 = 客户端自己就是 provider 的调用方 = 内置的那枚 key 必然是真的
# （provider 不认中转发的令牌，填了也调不通，能调通就说明是真 key）。
PROVIDER_HOSTS = (
    "api.openai.com", "api.anthropic.com", "api.deepseek.com",
    "generativelanguage.googleapis.com", "dashscope.aliyuncs.com",
    "open.bigmodel.cn", "api.moonshot.cn", "ark.cn-beijing.volces.com",
)


def read_local_props():
    f = os.path.join(ROOT, "local.properties")
    out = {}
    if not os.path.exists(f):
        return out
    for raw in io.open(f, encoding="utf-8", errors="replace"):
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, _, v = line.partition("=")
        out[k.strip()] = v.strip()
    return out


def baked_assistant_values():
    """返回 {名字: (值, 来源)}。来源必须报出来 —— 用户常以为是"没填"，其实是环境变量。

    环境变量这条路是给 CI 留的：仓库 Secret 一样会被写进 BuildConfig，
    所以它和 local.properties 是同一个风险，不能只查一处。
    """
    lp = read_local_props()
    got = {}
    for k in ASSIST_SLOTS:
        if lp.get(k):
            got[k] = (lp[k], "local.properties")
        elif (os.environ.get(k) or "").strip():
            got[k] = (os.environ[k].strip(), "环境变量")
    return got


def walk(base, exts):
    for dirpath, _, names in os.walk(base):
        for n in names:
            if os.path.splitext(n)[1].lower() in exts:
                yield os.path.join(dirpath, n)


def main():
    # scan() 累加到模块级 fail，第 3 段也要往里加 —— 不声明就是"局部变量赋值"，
    # 最后那句 if fail 会报 UnboundLocalError，而且只在**有命中时**才炸。
    global fail
    n_files = 0

    # 1) 代码里写死的凭据（注释里的示例不算 —— 注释不会进 APK，也不会被编译）
    for p in walk(SRC, TEXT_EXT):
        n_files += 1
        scan(p, SECRET_PATTERNS, skip_comments=True)

    # 2) 会进包的资源里的个人路径
    asset_dir = os.path.join(SRC, "main", "assets")
    if os.path.isdir(asset_dir):
        for p in walk(asset_dir, TEXT_EXT):
            n_files += 1
            scan(p, PATH_PATTERNS, skip_comments=True)
    strings = os.path.join(SRC, "main", "res", "values", "strings.xml")
    if os.path.exists(strings):
        scan(strings, PATH_PATTERNS, skip_comments=True)

    # 3) 会被内置进 APK 的助手值：令牌可以内置，provider 的 key 不可以
    built = baked_assistant_values()
    key = built.get("HELP_API_KEY")
    if key:
        val, where = key
        shape = ""
        for pat, why in SECRET_PATTERNS[:5]:
            if re.search(pat, val):
                shape = why
                break
        if shape:
            masked = val[:8] + "…" if len(val) > 10 else val
            print("  FAIL 内置的 HELP_API_KEY（来自 %s）是%s：%s" % (where, shape, masked))
            print("       内置就等于公开：这串会进 BuildConfig，随 APK 明文分发，能反编译出来。")
            print("       它在 local.properties / 环境变量里，**不在 app/src 下**，所以上面两段扫不到。")
            print("       要内置就内置中转的设备令牌（形如 设备id.凭证），真 key 留在中转那台机器上。")
            fail += 1
        base = (built.get("HELP_BASE_URL") or ("", ""))[0]
        host = re.sub(r"^[a-zA-Z]+://", "", base).split("/")[0].lower()
        for h in PROVIDER_HOSTS:
            if host == h or host.endswith("." + h):
                print("  FAIL 内置的接口地址直连 provider（%s）—— provider 只认自己的 key，" % h)
                print("       所以那栏一定是一枚真 key，每个分发出去的包都带着它。")
                print("       把 HELP_BASE_URL 指向中转（relay/），key 栏填设备令牌。")
                fail += 1
                break
    if built:
        print("  内置助手值：%s —— 会随 APK 明文分发，确认里面没有可吊销凭据以外的东西"
              % "、".join(sorted(built)))

    if fail:
        print()
        print("发现 %d 处不该进包的内容。" % fail)
        print("key 请改走设置页填写（存 SharedPreferences，不进仓库）；")
        print("要内置，就内置中转的设备令牌，不要内置 provider 的 key；")
        print("个人路径请换成占位符。")
        return 1
    print("  凭据与个人路径：%d 个文件，0 处" % n_files)
    return 0


if __name__ == "__main__":
    sys.exit(main())
