#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""代码和内置资源里有没有不该进去的东西。

搬自达尔文 3.0 的 `darwin.py check`（E0 级、零 token 体检）：路由写没写清、
正文超没超行数、**引用的文件在不在、有没有密钥和个人路径**。
前三条本项目另有工具管，后一条一直是空的 —— 而它恰好是唯一会造成
不可逆后果的一条：key 一旦进了 git 历史，删掉文件也捞得回来。

只扫两处，因为只有这两处值得扫：

  app/src/            —— 代码里写死的密钥会跟着 APK 发出去
  assets + strings.xml —— 这两样是**用户手机上能看到的**，写进个人绝对路径
                          等于把开发机的目录结构一起发出去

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


def walk(base, exts):
    for dirpath, _, names in os.walk(base):
        for n in names:
            if os.path.splitext(n)[1].lower() in exts:
                yield os.path.join(dirpath, n)


def main():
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

    if fail:
        print()
        print("发现 %d 处不该进包的内容。" % fail)
        print("key 请改走设置页填写（存 SharedPreferences，不进仓库）；")
        print("个人路径请换成占位符。")
        return 1
    print("  凭据与个人路径：%d 个文件，0 处" % n_files)
    return 0


if __name__ == "__main__":
    sys.exit(main())
