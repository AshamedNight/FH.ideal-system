#!/usr/bin/env python3
"""签名一致性判据（2026-12-17「安装偶尔签名不一致」事故后补）。

背景：同一项目两把密钥并存 —— 本机 local-dev.sh 用 D:/android-local/autoreply.p12
（证书 SHA-256 7907d466…），GitHub Actions Release 用 Secret KEYSTORE_B64 里的另一把
（4a45d089…）。中转/下载页发本机签的包，谁装过 CI 包再覆盖就被拒：手机只报
「签名不一致 / 应用未安装」，完全不提是哪把密钥。

守五件事：
  1. signing.json 是唯一指纹真相，apk_signature 真解析 APK 签名块并比对；
  2. 当前分发的 APK 证书指纹 == signing.json（防有人换密钥没同步）；
  3. publish 先验签再拷贝，错签的包绝不进 relay/apk（运行时用假包验证会拒绝）；
  4. local-dev.sh 不再现场生成新密钥；密钥不存在/指纹不符直接拒绝出包；
  5. CI workflow 不再用临时密钥兜底；密钥指纹与 signing.json 不一致直接 exit 1。
"""
from __future__ import annotations

import json
import os
import re
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
fails: list[str] = []


def check(ok: bool, msg: str) -> None:
    print(("  ok   " if ok else "  FAIL ") + msg)
    if not ok:
        fails.append(msg)


def strip_sh_comments(src: str) -> str:
    return "\n".join(ln.split("#", 1)[0] for ln in src.splitlines())


def body_between(src: str, start_marker: str, end_marker: str) -> str:
    i = src.find(start_marker)
    if i < 0:
        return ""
    j = src.find(end_marker, i + len(start_marker))
    return src[i:j] if j > 0 else src[i:]


# ---------------------------------------------------------------------------
print("[1] signing.json 唯一指纹 + apk_signature 解析器")
# ---------------------------------------------------------------------------
signing_json = ROOT / "signing.json"
check(signing_json.exists(), "signing.json 存在")
from apk_signature import (  # noqa: E402
    SignatureError,
    apk_signer_sha256,
    normalize_digest,
    pinned_digest,
    verify_apk_signature,
)

try:
    pin = pinned_digest()
    check(len(pin) == 64 and all(c in "0123456789abcdef" for c in pin),
          f"signing.json.certSha256 是 64 位小写 hex（{pin[:16]}…）")
except Exception as e:  # noqa: BLE001
    pin = ""
    check(False, f"signing.json 可读且指纹合法（{e}）")
try:
    normalize_digest("79:07:D4:66:" + "00:" * 27 + "00")
    check(True, "normalize_digest 接受带冒号/大写指纹")
except Exception as e:  # noqa: BLE001
    check(False, f"normalize_digest 接受带冒号/大写指纹（{e}）")
try:
    normalize_digest("xyz")
    check(False, "normalize_digest 拒绝非法长度/字符")
except SignatureError:
    check(True, "normalize_digest 拒绝非法长度/字符")

sig_src = (ROOT / "tools/apk_signature.py").read_text(encoding="utf-8")
for needle, why in [
    ("APK Sig Block 42", "认 APK Signing Block magic"),
    ("0x7109871A", "解析 v2 签名块"),
    ("0xF05368C0", "解析 v3 签名块"),
    ("hashlib.sha256(cert_der)", "对证书 DER 求 SHA-256（不是别的字节）"),
    ('if magic != MAGIC', "magic 不对报错而不是硬算"),
    ('if size1 != size2', "首尾大小不一致报错"),
    ("class SignatureError", "有明确的签名错误类型"),
    ("def verify_apk_signature", "提供「与 signing.json 比对」入口"),
]:
    check(needle in sig_src, why)

# ---------------------------------------------------------------------------
print("[2] 当前分发的 APK 指纹 == signing.json")
# ---------------------------------------------------------------------------
uj = ROOT / "relay/apk/update.json"
apk_path: Path | None = None
if uj.exists():
    try:
        u = json.loads(uj.read_text(encoding="utf-8"))
        cand = ROOT / "relay/apk" / str(u.get("file") or f"app-{u.get('code')}.apk")
        if cand.exists():
            apk_path = cand
    except Exception:  # noqa: BLE001
        pass
if apk_path is None:
    cands = sorted((ROOT / "relay/apk").glob("app-*.apk"))
    if cands:
        apk_path = cands[-1]

if apk_path and apk_path.exists():
    try:
        got = apk_signer_sha256(apk_path)
        check(bool(pin) and got == pin,
              f"{apk_path.name} 证书指纹 == signing.json（{got[:16]}…）")
        try:
            verify_apk_signature(apk_path)
            check(True, "verify_apk_signature 对当前包通过")
        except SignatureError as e:
            check(False, f"verify_apk_signature 对当前包通过（{e}）")
        with tempfile.TemporaryDirectory() as td:
            bad = Path(td) / "bad.apk"
            raw = bytearray(apk_path.read_bytes())
            i = raw.rfind(b"APK Sig Block 42")
            if i > 0:
                raw[i:i + 16] = b"X" * 16
            bad.write_bytes(bytes(raw))
            try:
                apk_signer_sha256(bad)
                check(False, "篡改签名块 magic 的 APK 被拒绝")
            except SignatureError:
                check(True, "篡改签名块 magic 的 APK 被拒绝")
            junk = Path(td) / "junk.apk"
            junk.write_bytes(b"not an apk at all")
            try:
                apk_signer_sha256(junk)
                check(False, "非 APK 文件被拒绝（不返回假指纹）")
            except SignatureError:
                check(True, "非 APK 文件被拒绝（不返回假指纹）")
    except Exception as e:  # noqa: BLE001
        check(False, f"真实 APK 指纹校验过程报错（{e}）")
else:
    check(True, "（本机尚无 relay/apk/app-*.apk，跳过真实包指纹核对）")

# ---------------------------------------------------------------------------
print("[3] publish 先验签再拷贝（运行时 + 静态）")
# ---------------------------------------------------------------------------
av_py = ROOT / "tools/app_version.py"
av_src = av_py.read_text(encoding="utf-8")
import app_version as av  # noqa: E402

idx_verify = av_src.find("verify_apk_signature(APK_SRC)")
idx_copy = av_src.find("shutil.copyfile(APK_SRC, dst)")
check(idx_verify > 0 and idx_copy > 0 and idx_verify < idx_copy,
      "publish 里 verify_apk_signature 在 shutil.copyfile 之前")
check("except SignatureError" in av_src and "return 2" in av_src,
      "publish 校验失败时明确拒绝并非零退出（return 2）")

# 运行时验证：假 APK 必须被拒，且 relay/apk 里一个字节都不能动
with tempfile.TemporaryDirectory() as td:
    tdp = Path(td)
    fake = tdp / "fake.apk"
    fake.write_bytes(b"definitely not signed apk")
    out_dir = tdp / "apk"
    out_dir.mkdir()
    old = (av.APK_SRC, av.APK_DIR, av.UPDATE_JSON)
    try:
        av.APK_SRC = fake
        av.APK_DIR = out_dir
        av.UPDATE_JSON = out_dir / "update.json"
        try:
            av.publish("should-not-publish")
            check(False, "publish(错签/无签名 APK) 必须抛 SignatureError")
        except SignatureError:
            check(True, "publish(错签/无签名 APK) 必须抛 SignatureError")
        check(list(out_dir.glob("app-*.apk")) == [] and not (out_dir / "update.json").exists(),
              "被拒的包没有落进 relay/apk、也没写 update.json")
    finally:
        av.APK_SRC, av.APK_DIR, av.UPDATE_JSON = old

# ---------------------------------------------------------------------------
print("[4] local-dev.sh：不现场造新密钥，指纹不符拒绝编译")
# ---------------------------------------------------------------------------
ld_py = ROOT / "tools/local-dev.sh"
ld_raw = ld_py.read_text(encoding="utf-8")
ld_src = strip_sh_comments(ld_raw)
ke = body_between(ld_src, "keystore_env()", "need_emu()")
check("keytool -genkeypair" not in ld_src and "genkeypair" not in ke,
      "keystore_env 不再现场生成密钥（杜绝悄悄多一把密钥）")
check("缺少本机固定签名密钥" in ke and "return 1" in ke,
      "密钥不存在时直接报错退出（不是自动生成）")
check("--pinned" in ke and "apk_signature.py" in ke,
      "出包前从 signing.json 读唯一指纹")
check('if [ -z "$got" ] || [ -z "$want" ] || [ "$got" != "$want" ]' in ke
      and "已拒绝出包" in ke,
      "密钥指纹与 signing.json 不一致时拒绝出包")
check("KEYSTORE_PASS=autoreply-test-2026" in ke and 'KEYSTORE_FILE="$ks"' in ke,
      "local-dev 仍用固定路径/口令注入 KEYSTORE_*")

# ---------------------------------------------------------------------------
print("[5] CI workflow：固定密钥 + 指纹校准，绝不放行临时密钥")
# ---------------------------------------------------------------------------
wf = ROOT / ".github/workflows/build.yml"
wf_src = wf.read_text(encoding="utf-8")
check("keytool -genkeypair" not in wf_src,
      "CI 不再现场生成临时密钥（每次不同的密钥=永远覆盖安装失败）")
check("未配置 KEYSTORE_B64" in wf_src and wf_src.count("exit 1") >= 2
      and 'if [ -z "${KEYSTORE_B64:-}" ]; then' in wf_src,
      "缺 KEYSTORE_B64 或指纹不符都 exit 1（不发布错签包）")
check("signing.json" in wf_src and "certSha256" in wf_src and '"$FP" != "$PIN"' in wf_src,
      "CI 把 Secret 密钥指纹与 signing.json 校准")
i_prep = wf_src.find("Prepare signing keystore")
i_build = wf_src.find("Build release APK")
check(0 < i_prep < i_build, "校验发生在 Build release APK 之前")
# 2026-12-17 attempt 3：Secret 从剪贴板粘进 CRLF → base64 -d 静默 exit 1，
# 失败页只剩「日志尾部 / 没有 e: 行」三条连带 annotation。以下守住新诊断。
i_clean = wf_src.find("B64=$(printf")
i_dec = wf_src.find('base64 -d > "$RUNNER_TEMP/autoreply.p12"')
check(i_clean > 0 and i_dec > i_clean, "先剥空白再 base64 解码（CRLF 不再让解码静默失败）")
check("[:space:]" in wf_src and wf_src.count("[:space:]") >= 2,
      "KEYSTORE_B64 与 KEYSTORE_PASS 都去掉空白（粘贴带换行/空格不误判）")
check("*[!A-Za-z0-9+/=]*)" in wf_src and "含 base64 以外的字符" in wf_src
      and "不是 4 的倍数" in wf_src,
      "解码前校验字符集与长度（带引号/复制不全报人话）")
check("if ! printf '%s' \"$B64\" | base64 -d" in wf_src and "base64 解码失败" in wf_src,
      "base64 解码失败有 ::error:: 诊断（不再只剩 exit code 1）")
check("if ! KT_OUT=$(keytool -list -v" in wf_src and "密钥打不开" in wf_src
      and "KEYSTORE_PASS 与 KEYSTORE_B64" in wf_src,
      "keytool 打不开密钥单独报（区分口令不对与指纹不一致）")
_ld = (ROOT / "tools/local-dev.sh").read_text(encoding="utf-8")
_m = re.search(r"^\s*export KEYSTORE_PASS=(\S+)\s*$", _ld, re.M)
_pw = _m.group(1) if _m else ""
_cands = set(re.findall(r'KEYSTORE_PASS(?::?-|=| 填 )([A-Za-z0-9-]+)', wf_src))
check(bool(_pw) and _cands == {_pw},
      "CI 文案里的口令与 local-dev.sh 一致（不会把用户指到错口令）")
_pin = json.loads((ROOT / "signing.json").read_text(encoding="utf-8"))
check(bool(_pw) and _pw in _pin.get("detail", ""),
      "signing.json 说明里的口令与 local-dev.sh 一致")
i_fp = wf_src.find('if [ -z "$FP" ] || [ "$FP" != "$PIN" ]')
i_env = wf_src.find('echo "KEYSTORE_FILE=$RUNNER_TEMP/autoreply.p12" >> "$GITHUB_ENV"')
check(0 < i_fp < i_env < i_build, "校验通过后才导出 KEYSTORE_FILE/PASS（失败步骤不污染后续 env）")
readme = (ROOT / "relay/README.md").read_text(encoding="utf-8")
check("唯一允许的证书指纹钉在仓库根 `signing.json`" in readme and "签名不一致" in readme,
      "README 写明唯一指纹与换密钥同步步骤")

print()
if fails:
    print(f"签名一致性判据未通过：{len(fails)} 项")
    for f in fails:
        print("  - " + f)
    sys.exit(1)
print("签名一致性判据全部通过。")
sys.exit(0)
