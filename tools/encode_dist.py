#!/usr/bin/env python3
"""把分发配置（地址 + 固定假 key）压成一段混淆 blob，写进 assets/distribution.json。

为什么要有这一步：分发版要「装上就能用、不用填地址和 key」，可明文写进 assets
等于把「一个可以直接 curl 的地址 + 一枚能用的凭据」印在包里，`strings` 一扫
就能捞走、转发给别人也能直接拿去跑。blob 让批量扫包拿不到能直接用的东西
（不是加密，反编译照样能解 —— 详见 DistBlob.kt 里的取舍说明）。

算法必须和 DistBlob.kt 逐字节一致：十六进制 + 按 MASK 循环异或。
MASK **从这个 .kt 里读**，不在这里再抄一份 —— 抄一份的下场是某天只改了一边，
线上所有包解出来全是乱码，而开发机上一切正常。

用法：
    # 第一次（地址 + 模型显式给，sharedKey 从 relay/relay.env 读）
    python tools/encode_dist.py --relay-url https://xxx.cpolar.top/v1 --model cn:deepseek-v4-flash --write

    # 之后只想刷新一遍（参数沿用上次的，存在 relay/dist-source.json，已被 git 忽略）
    python tools/encode_dist.py --write

    # 只看解出来是什么，不改文件
    python tools/encode_dist.py --show
"""
import argparse
import json
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BLOB_KT = os.path.join(ROOT, "app/src/main/java/com/autoreply/app/core/DistBlob.kt")
RELAY_ENV = os.path.join(ROOT, "relay/relay.env")
DIST_JSON = os.path.join(ROOT, "app/src/main/assets/distribution.json")
SOURCE_JSON = os.path.join(ROOT, "relay/dist-source.json")


def read_mask():
    with open(BLOB_KT, encoding="utf-8") as f:
        src = f.read()
    m = re.search(r'MASK\s*=\s*"([^"]+)"', src)
    if not m:
        sys.exit("DistBlob.kt 里找不到 MASK，编码器拒绝猜一个值")
    return m.group(1).encode("utf-8")


def xor(data, mask):
    return bytes(b ^ mask[i % len(mask)] for i, b in enumerate(data))


def encode(payload, mask):
    return xor(json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8"), mask).hex()


def decode(blob, mask):
    return xor(bytes.fromhex(blob), mask).decode("utf-8")


def read_relay_shared_key():
    if not os.path.exists(RELAY_ENV):
        sys.exit("relay/relay.env 不存在：先 copy relay.env.example relay.env 并填 SHARED_KEY")
    with open(RELAY_ENV, encoding="utf-8", errors="replace") as f:
        for line in f.read().splitlines():
            if line.startswith("SHARED_KEY="):
                v = line.split("=", 1)[1].strip()
                if v:
                    return v
    sys.exit("relay/relay.env 里 SHARED_KEY 是空的：先 node relay.js keygen 生成一把")


def load_source():
    if os.path.exists(SOURCE_JSON):
        try:
            with open(SOURCE_JSON, encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return {}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--relay-url", help="成员设备访问的地址，带 /v1")
    ap.add_argument("--shared-key", help="固定假 key（默认读 relay/relay.env 的 SHARED_KEY）")
    ap.add_argument("--model", help="钉死的模型名（留空则沿用 App 默认值，成员可改）")
    ap.add_argument("--write", action="store_true", help="写进 assets/distribution.json")
    ap.add_argument("--show", action="store_true", help="把现有 blob 解出来打印")
    args = ap.parse_args()

    mask = read_mask()

    if args.show:
        with open(DIST_JSON, encoding="utf-8") as f:
            obj = json.load(f)
        blob = obj.get("blob", "")
        if not blob:
            print("distribution.json 里没有 blob（还是明文版）")
            return
        print(decode(blob, mask))
        return

    src = load_source()
    relay_url = args.relay_url or src.get("relayUrl")
    model = args.model if args.model is not None else src.get("model", "")
    shared_key = args.shared_key or read_relay_shared_key()

    if not relay_url:
        sys.exit("缺地址：--relay-url https://<穿透域名>/v1")
    if not relay_url.startswith("http"):
        sys.exit(f"地址必须是 http(s) 开头：{relay_url}")
    if "/v1" not in relay_url:
        sys.exit(f"地址要带 /v1（App 会自己拼 /chat/completions）：{relay_url}")
    if len(shared_key) < 16:
        sys.exit("sharedKey 太短：它要满足 relay pinned 的 >=16 位门槛")

    payload = {"relayUrl": relay_url.rstrip("/"), "sharedKey": shared_key}
    if model:
        payload["model"] = model
        payload["reportOn"] = True
    # 地址发现引导：固定地址池（GitHub 仓库里的 bootstrap.json），域名变了只改引导文件，
    # 旧包失败时按这个列表去拉新 relayUrl，不必重装 APK。
    bootstrap = src.get("bootstrap") or []
    if not isinstance(bootstrap, list) or not all(isinstance(x, str) and x.startswith("https://") for x in bootstrap):
        sys.exit(f"dist-source.json 的 bootstrap 必须是 https:// 字符串数组：{bootstrap!r}")
    if bootstrap:
        payload["bootstrap"] = [x.strip() for x in bootstrap if x.strip()]

    blob = encode(payload, mask)
    # 自检：解回来必须完全一样，否则写进去的就是一包乱码
    assert json.loads(decode(blob, mask)) == payload, "编解码不一致"

    print("blob 长度", len(blob))
    print("内容（本地可读，包里是十六进制）:", json.dumps(payload, ensure_ascii=False))

    if not args.write:
        print("\n（没写文件，加 --write 才落盘）")
        return

    note = (
        "分发版配置。enabled=true 时 App 忽略设置页里的一切地址与 Key，"
        "全部用 blob 里内置的那一份：装完就能跑，界面上看不到、也复制不出来。"
    )
    obj = {"_note": note, "enabled": True, "blob": blob}
    with open(DIST_JSON, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2)
        f.write("\n")

    with open(SOURCE_JSON, "w", encoding="utf-8") as f:
        json.dump({"relayUrl": payload["relayUrl"], "model": model, "bootstrap": bootstrap}, f, ensure_ascii=False, indent=2)

    print(f"\n已写入 {os.path.relpath(DIST_JSON, ROOT)}")
    print(f"参数已存 {os.path.relpath(SOURCE_JSON, ROOT)}（含地址与模型，不含 key；已 git 忽略）")


if __name__ == "__main__":
    main()
