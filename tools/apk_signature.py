#!/usr/bin/env python3
"""读 APK 的签名证书指纹（纯标准库，不依赖 apksigner/JDK）。

为什么需要它（2026-12-17 真机「签名不一致 / 应用未安装」）：
  CP 同一个项目有两套签名在工作 —— 本机 `local-dev.sh` 用 `D:/android-local/autoreply.p12`
  （证书 SHA-256 7907d466…），GitHub Actions 的 Release 用另一个 Secret 里的密钥
  （4a45d089…）。中转/下载页发的是本机包，谁装过 CI 的 Release 包，再用应用内更新
  覆盖就被系统拒绝（提示「签名不一致」或「应用未安装」）。
  现在 `signing.json` 钉死唯一指纹；出包/发布/CI 三处都先验指纹，不一致直接拒绝。

解析的是 APK Signing Block（v2 id 0x7109871a / v3 id 0xf05368c0）里第一张 X.509
证书，取 DER 的 SHA-256 —— 与 `apksigner verify --print-certs` 给的
「certificate SHA-256 digest」一致。

用法：
  python tools/apk_signature.py <apk>            # 打印证书 SHA-256（64 位小写 hex）
  python tools/apk_signature.py --pinned         # 打印 signing.json 钉的指纹
  python tools/apk_signature.py <apk> --verify   # 与 signing.json 比对，不一致退出 1
"""
from __future__ import annotations

import hashlib
import json
import struct
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PIN_FILE = ROOT / "signing.json"

MAGIC = b"APK Sig Block 42"
EOCD_MAGIC = b"PK\x05\x06"
CD_MAGIC = b"PK\x01\x02"
V2_ID = 0x7109871A
V3_ID = 0xF05368C0


class SignatureError(RuntimeError):
    """APK 无签名块、签名块损坏，或与钉住的指纹不一致。"""


def normalize_digest(raw: str) -> str:
    s = (raw or "").replace(":", "").strip().lower()
    if len(s) != 64 or any(c not in "0123456789abcdef" for c in s):
        raise SignatureError(f"证书指纹格式不合法（要 64 位 hex）: {raw!r}")
    return s


def pinned_digest(pin_file: Path | None = None) -> str:
    path = pin_file or PIN_FILE
    try:
        d = json.loads(path.read_text(encoding="utf-8"))
    except Exception as e:  # noqa: BLE001
        raise SignatureError(f"读不到钉住的签名指纹 {path}: {e}") from e
    return normalize_digest(str(d.get("certSha256", "")))


def _first_cert_sha256(v2_value: bytes) -> str:
    """从 v2/v3 的签名块 value 取第一个 signer 的第一张证书。"""
    if len(v2_value) < 8:
        raise SignatureError("签名块过短")

    def u32(off: int) -> int:
        if off + 4 > len(v2_value):
            raise SignatureError("签名块越界")
        return struct.unpack_from("<I", v2_value, off)[0]

    off = 0
    # signers: length-prefixed sequence
    signers_len = u32(off)
    off += 4
    if signers_len == 0 or off + signers_len > len(v2_value):
        raise SignatureError("signers 长度不合法")
    # signer: length-prefixed
    _signer_len = u32(off)
    off += 4
    # signed data: length-prefixed
    _signed_len = u32(off)
    off += 4
    # digests: length-prefixed sequence —— 跳过
    digests_len = u32(off)
    off += 4 + digests_len
    # certificates: length-prefixed sequence -> first length-prefixed cert
    _certs_len = u32(off)
    off += 4
    cert_len = u32(off)
    off += 4
    if cert_len == 0 or off + cert_len > len(v2_value):
        raise SignatureError("证书长度不合法")
    cert_der = v2_value[off:off + cert_len]
    if not cert_der:
        raise SignatureError("空证书")
    return hashlib.sha256(cert_der).hexdigest()


def apk_signer_sha256(apk: Path) -> str:
    raw = Path(apk).read_bytes()
    tail = raw.rfind(EOCD_MAGIC, max(0, len(raw) - 65557))
    if tail < 0 or tail + 22 > len(raw):
        raise SignatureError(f"不是合法 APK（找不到 EOCD）: {apk}")
    cd_off = struct.unpack_from("<I", raw, tail + 16)[0]
    if cd_off < 24 or cd_off + 4 > len(raw) or raw[cd_off:cd_off + 4] != CD_MAGIC:
        raise SignatureError(f"APK 中央目录偏移不合法: {apk}")
    if cd_off < 24:
        raise SignatureError("APK 没有签名块（未签名包）")
    size2, magic = struct.unpack_from("<Q16s", raw, cd_off - 24)
    if magic != MAGIC:
        raise SignatureError("没有 APK Signing Block（v2/v3 未签名）")
    start = cd_off - (size2 + 8)
    if start < 0 or start + 8 > cd_off - 24:
        raise SignatureError("签名块大小不合法")
    size1 = struct.unpack_from("<Q", raw, start)[0]
    if size1 != size2:
        raise SignatureError("签名块首尾大小不一致（签名块损坏）")

    pos = start + 8
    end = cd_off - 24
    blocks: dict[int, bytes] = {}
    while pos < end:
        if pos + 12 > end:
            raise SignatureError("签名块 ID-value 越界")
        pair_len = struct.unpack_from("<Q", raw, pos)[0]
        if pair_len < 4 or pos + 8 + pair_len > end:
            raise SignatureError("签名块条目长度不合法")
        pid = struct.unpack_from("<I", raw, pos + 8)[0]
        val = raw[pos + 12:pos + 8 + pair_len]
        if pid in (V2_ID, V3_ID):
            blocks[pid] = val
        pos += 8 + pair_len

    # 优先 v2（0x7109871a）；没有就试 v3
    for pid in (V2_ID, V3_ID):
        val = blocks.get(pid)
        if val:
            return _first_cert_sha256(val)
    raise SignatureError("签名块里没有 v2/v3 签名（只有 v1？）")


def verify_apk_signature(apk: Path, pin_file: Path | None = None) -> str:
    """APK 证书指纹必须等于 signing.json 钉住的唯一指纹，否则抛 SignatureError。"""
    expected = pinned_digest(pin_file)
    got = apk_signer_sha256(apk)
    if got != expected:
        raise SignatureError(
            "签名不一致：这个 APK 的证书指纹是 "
            f"{got}，与 signing.json 钉住的 {expected} 不同。\n"
            "  系统只会报「签名不一致 / 应用未安装」，不会说哪把密钥签的。\n"
            "  本机请用 D:/android-local/autoreply.p12（local-dev.sh），"
            "CI 请把 KEYSTORE_B64 / KEYSTORE_PASS 换成同一把密钥。"
        )
    return got


def main() -> int:
    args = sys.argv[1:]
    if not args:
        print(__doc__, file=sys.stderr)
        return 2
    if "--pinned" in args:
        try:
            print(pinned_digest())
        except SignatureError as e:
            print(str(e), file=sys.stderr)
            return 1
        return 0
    apk = Path(args[0])
    try:
        if "--verify" in args:
            print(verify_apk_signature(apk))
        else:
            print(apk_signer_sha256(apk))
    except SignatureError as e:
        print(str(e), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
