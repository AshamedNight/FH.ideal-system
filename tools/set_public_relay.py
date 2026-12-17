#!/usr/bin/env python3
"""换公网中转域名时的一键更新：引导文件 + 分发源 + 重新编码 + 清 CDN 缓存。

背景：分发地址是 cpolar 免费版随机子域名，隧道重分配后会变。App 里加了
「地址发现」——启动/心跳失败/更新失败时去 GitHub 仓库的 bootstrap.json
拉当前 relayUrl，所以换域名**不需要重装 APK**，只要把新地址写进引导文件。

用法：
    python tools/set_public_relay.py --relay-url https://<新域名>/v1
    python tools/set_public_relay.py --relay-url https://<新域名>/v1 --purge

步骤：
  1. 校验地址（https、以 /v1 结尾）；
  2. 写仓库根 bootstrap.json（成员机拉这个）；
  3. 更新 relay/dist-source.json 并调 encode_dist.py --write（下次出包用新地址）；
  4. --purge：尽力清 jsDelivr 两路 CDN 缓存（失败不影响，最多 10 分钟自然过期）。
"""
import argparse
import datetime
import json
import os
import subprocess
import sys
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BOOTSTRAP = os.path.join(ROOT, "bootstrap.json")
SOURCE = os.path.join(ROOT, "relay/dist-source.json")
ENCODER = os.path.join(ROOT, "tools/encode_dist.py")
PURGE_BASES = [
    "https://purge.jsdelivr.net/gh/AshamedNight/FH.ideal-system@main/bootstrap.json",
    "https://purge.jsdelivr.net/gh/AshamedNight/FH.ideal-system@main/bootstrap.json",
]


def normalize(raw):
    s = (raw or "").strip().rstrip("/")
    if not s.startswith("https://"):
        sys.exit("relay-url 必须是 https:// 开头")
    if not s.endswith("/v1"):
        sys.exit("relay-url 必须以 /v1 结尾（App 会自己拼 /chat/completions 等）")
    host = s[len("https://"):].split("/", 1)[0]
    if not host or " " in s:
        sys.exit("relay-url host 不合法")
    return s


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--relay-url", required=True)
    ap.add_argument("--purge", action="store_true", help="清 jsDelivr CDN 缓存（尽力）")
    args = ap.parse_args()
    relay = normalize(args.relay_url)

    now = datetime.datetime.now().astimezone().isoformat(timespec="seconds")
    body = {
        "_note": "地址发现引导：成员机在分发地址连不上时会拉这个文件取当前中转地址。cpolar 随机域名变了，只改这里并 push 即可，不重装 APK。",
        "relayUrl": relay,
        "updatedAt": now,
    }
    with open(BOOTSTRAP, "w", encoding="utf-8") as f:
        json.dump(body, f, ensure_ascii=False, indent=2)
        f.write("\n")
    print(f"已写 {BOOTSTRAP} → {relay}")

    src = {}
    if os.path.exists(SOURCE):
        try:
            with open(SOURCE, encoding="utf-8") as f:
                src = json.load(f)
        except Exception:
            src = {}
    src["relayUrl"] = relay
    with open(SOURCE, "w", encoding="utf-8") as f:
        json.dump(src, f, ensure_ascii=False, indent=2)
    subprocess.run([sys.executable, ENCODER, "--write"], check=True)
    print("已更新 relay/dist-source.json 并重新编码 assets/distribution.json")

    if args.purge:
        for u in dict.fromkeys(PURGE_BASES):
            try:
                with urllib.request.urlopen(u, timeout=8) as r:
                    print(f"purge {r.status} {u}")
            except Exception as e:
                print(f"purge 失败（忽略，10 分钟内自然过期）：{u} → {e}")
    print("下一步：git add bootstrap.json app/src/main/assets/distribution.json && git commit && git push origin main")
    print("旧包会在下次心跳失败/下次检查更新时自动拉到新地址（最多约 3 分钟 + 10 分钟 CDN 桶）。")


if __name__ == "__main__":
    main()
