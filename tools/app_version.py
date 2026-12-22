#!/usr/bin/env python3
"""应用版本号的唯一来源与推进规则（构建期工具，APK 零依赖）。

背景（2026-12-16 真机 -25 事故）：
  update.json 的 code 被手动改成 211/212/213，但本地编译没注入 APP_VERSION，
  APK 里恒为 versionCode=100 / versionName=0.1.0。手机装了 code 211 后，
  再用 code 100 覆盖 → Android INSTALL_FAILED_VERSION_DOWNGRADE(-25)。
  根因是「版本号有两处真相」。本脚本让 version.json 成为唯一真相：
    - bump    推进版本（末位+1，满10中间+1末位归0）
    - build   输出 APP_VERSION / APP_VERSION_CODE 给 local-dev.sh 注入
    - publish 把编译产物放进 relay/apk 并按同一份版本写 update.json

用法：
  python tools/app_version.py get          # 打印当前版本（JSON）
  python tools/app_version.py bump         # 末位+1，满10进位；打印新版本
  python tools/app_version.py --env        # 输出 shell 可 eval 的 APP_VERSION=... 行
  python tools/app_version.py publish      # 复制 APK + 写 update.json（同一 code/name）
"""
from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sys
import time
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
VERSION_FILE = ROOT / "version.json"
APK_SRC = ROOT / "app/build/outputs/apk/debug/app-debug.apk"
APK_DIR = ROOT / "relay/apk"
UPDATE_JSON = APK_DIR / "update.json"

sys.path.insert(0, str(Path(__file__).resolve().parent))
from apk_signature import SignatureError, verify_apk_signature  # noqa: E402


def read() -> dict:
    d = json.loads(VERSION_FILE.read_text(encoding="utf-8"))
    if not isinstance(d.get("code"), int) or d["code"] <= 0:
        raise ValueError(f"version.json 的 code 非法: {d.get('code')!r}")
    name = d.get("name", "")
    if not isinstance(name, str) or not name:
        raise ValueError("version.json 缺 name")
    return d


def write(d: dict) -> None:
    VERSION_FILE.write_text(json.dumps(d, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def next_name(name: str) -> str:
    """版本号末位 +1，满 10 就中间 +1、末位归 0。

    name 形如 0.1.0-dev.213 或 0.1.0 —— 取最后一段纯数字做末位，
    前面 -dev.N 那段是构建号，由 code 决定，不在这里动。
    例：0.1.0-dev.213 → 0.1.1-dev.214；0.1.9-dev.219 → 0.2.0-dev.220
    """
    # 拆成 "主版本.次版本.补丁" 与可选后缀
    core, sep, tail = name.partition("-")
    parts = core.split(".")
    if len(parts) != 3:
        raise ValueError(f"版本号主段必须是 x.y.z: {name!r}")
    try:
        major, minor, patch = (int(x) for x in parts)
    except ValueError as e:
        raise ValueError(f"版本号段必须是数字: {name!r}") from e

    patch += 1
    if patch >= 10:
        patch = 0
        minor += 1
        if minor >= 10:
            minor = 0
            major += 1

    core_new = f"{major}.{minor}.{patch}"
    # 后缀只保留结构（-dev.N），N 由调用方用新 code 重写，避免和 code 打架
    suffix = ""
    if sep:
        head = tail.split(".")[0] if "." in tail else tail  # dev
        suffix = f"-{head}.{{code}}"
    return core_new + suffix


def bump() -> dict:
    d = read()
    new_code = d["code"] + 1
    templ = next_name(d["name"])
    d["name"] = templ.replace("{code}", str(new_code)) if "{code}" in templ else templ
    d["code"] = new_code
    d.pop("_note", None)
    write(d)
    return d


def verify_apk_distribution(apk: Path) -> None:
    """发布前验包内 assets/distribution.json：必须是 enabled=true 且带 blob。

    2026-12-22 回归：#232/#233 用默认 build 出的 debug 包直接 publish，但当时
    debug 源集里有一份 enabled=false 的 distribution.json（给离线评测用），
    结果装到手机后「模型接口地址 / 上报地址」全空，要手填。
    这里失败关闭：没有内置分发配置的包绝不能进 relay/apk。
    """
    try:
        with zipfile.ZipFile(apk) as z:
            raw = z.read("assets/distribution.json")
    except KeyError:
        raise RuntimeError("APK 里没有 assets/distribution.json（内置地址丢了）")
    except zipfile.BadZipFile as e:
        raise RuntimeError(f"APK 读不开: {e}")
    try:
        dist = json.loads(raw.decode("utf-8"))
    except Exception as e:
        raise RuntimeError(f"APK 内 distribution.json 解析失败: {e}")
    if dist.get("enabled") is not True or not str(dist.get("blob", "")).strip():
        raise RuntimeError(
            "APK 的 distribution.json 没开分发或没有 blob（像是 EVAL_BUILD=1 的评测包）；"
            "请用默认 build 重新出包再 publish"
        )


def publish(notes: str | None = None) -> dict:
    d = read()
    code, name = d["code"], d["name"]
    if not APK_SRC.exists():
        raise FileNotFoundError(f"找不到编译产物: {APK_SRC}")
    # 2026-12-17：发布前先验签名指纹（signing.json 唯一真相）。
    # 混用两把密钥时手机只会报「签名不一致/应用未安装」；绝不能把错签的包发进 relay。
    verify_apk_signature(APK_SRC)
    # 2026-12-22：再验包里的分发配置，别把评测包（地址留空）发出去。
    verify_apk_distribution(APK_SRC)
    APK_DIR.mkdir(parents=True, exist_ok=True)
    apk_name = f"app-{code}.apk"
    dst = APK_DIR / apk_name
    shutil.copyfile(APK_SRC, dst)
    raw = dst.read_bytes()
    sha = hashlib.sha256(raw).hexdigest()

    if UPDATE_JSON.exists():
        old = json.loads(UPDATE_JSON.read_text(encoding="utf-8"))
    else:
        old = {}
    old.update(
        code=code,
        name=name,
        size=len(raw),
        sha256=sha,
        file=apk_name,
        notes=notes or f"构建 #{code}",
        publishedAt=round(time.time() * 1000),
    )
    # asset 字段是 CI/GitHub release 用的；本地 relay 用 file，别写成两个名字打架
    old.pop("asset", None)
    UPDATE_JSON.write_text(json.dumps(old, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    # 删旧包，只留当前 code 的那份
    for f in APK_DIR.glob("app-*.apk"):
        if f.name != apk_name:
            f.unlink()
    return old


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--env", action="store_true", help="输出 shell 可 eval 的 APP_VERSION 行")
    ap.add_argument("--notes", default=None, help="publish 的更新说明")
    ap.add_argument("cmd", nargs="?", choices=["get", "bump", "publish"], default="get")
    a = ap.parse_args()

    if a.env:
        d = read()
        print(f"APP_VERSION={d['name']}")
        print(f"APP_VERSION_CODE={d['code']}")
        return 0

    if a.cmd == "bump":
        d = bump()
    elif a.cmd == "publish":
        try:
            d = publish(a.notes)
        except SignatureError as e:
            print("publish 拒绝（签名不一致）：" + str(e), file=sys.stderr)
            return 2
        except RuntimeError as e:
            print("publish 拒绝（内置地址校验没过）：" + str(e), file=sys.stderr)
            return 3
    else:
        d = read()
    print(json.dumps(d, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
