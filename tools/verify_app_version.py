#!/usr/bin/env python3
"""版本号单一真相判据（2026-12-16 -25 降级安装事故后补）。

守四件事：
  1. version.json 是唯一真相：code>0、name 的 -dev.N 段 N 必须 == code；
  2. next_name 进位规则正确：末位+1，满10中间+1末位归0（含 0.1.9->0.2.0）；
  3. local-dev.sh 的 cmd_build 真从 version.json 注入 APP_VERSION/APP_VERSION_CODE，
     且把这两个变量传给 gradle —— 否则 APK 又恒为 code=100；
  4. update.json 的 code/name 与 version.json 一致（防止再手动改元数据造成
     「元数据 213 / APK 100」的分裂）。
  5. CI 也读 version.json（不再拿 github.run_number 当 app 版本号，否则
     「CI 217 < 线上 219」出来的包手机不当它是更新）。

注意：这里查的是"真接线"不是"名字出现"。剥注释后再查，避开 verify 脚本 reads 注释的老坑。
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
fails: list[str] = []


def check(ok: bool, msg: str) -> None:
    print(("  ok   " if ok else "  FAIL ") + msg)
    if not ok:
        fails.append(msg)


def strip_py_comments(src: str) -> str:
    """去掉 # 注释与三引号文档串，避免把说明文字当接线。"""
    src = re.sub(r'""".*?"""', "", src, flags=re.S)
    src = re.sub(r"'''.*?'''", "", src, flags=re.S)
    return "\n".join(ln.split("#", 1)[0] for ln in src.splitlines())


def strip_sh_comments(src: str) -> str:
    return "\n".join(ln.split("#", 1)[0] for ln in src.splitlines())


def body_between(src: str, start_marker: str, end_marker: str) -> str:
    """取两个顶层 marker 之间的函数体（大括号/缩进用 marker 切，足够判接线）。"""
    i = src.find(start_marker)
    if i < 0:
        return ""
    j = src.find(end_marker, i + len(start_marker))
    return src[i:j] if j > 0 else src[i:]


# ---------------------------------------------------------------------------
print("[1] version.json 是唯一真相")
# ---------------------------------------------------------------------------
vf = ROOT / "version.json"
check(vf.exists(), "version.json 存在")
v = json.loads(vf.read_text(encoding="utf-8")) if vf.exists() else {}
code = v.get("code")
name = v.get("name", "")
check(isinstance(code, int) and code > 0, f"code 是正整数（实际 {code!r}）")
check(isinstance(name, str) and bool(name), "name 非空")

m = re.match(r"^(\d+)\.(\d+)\.(\d+)(?:-dev\.(\d+))?$", name)
check(m is not None, f"name 形状是 x.y.z 或 x.y.z-dev.N（实际 {name!r}）")
if m and m.group(4) is not None:
    check(int(m.group(4)) == code,
          f"name 的 -dev.{m.group(4)} 与 code={code} 一致 —— 两处数字打架就是分裂的开始")

# ---------------------------------------------------------------------------
print("[2] 进位规则：末位+1，满10中间+1末位归0")
# ---------------------------------------------------------------------------
av = ROOT / "tools/app_version.py"
av_src = strip_py_comments(av.read_text(encoding="utf-8")) if av.exists() else ""
sys.path.insert(0, str(ROOT / "tools"))
try:
    from app_version import next_name  # type: ignore
except Exception as e:  # noqa: BLE001
    next_name = None  # type: ignore
    check(False, f"app_version.next_name 可导入（{e}）")

if next_name is not None:
    cases = [
        ("0.1.0-dev.213", "0.1.1-dev.{code}"),
        ("0.1.8-dev.218", "0.1.9-dev.{code}"),
        ("0.1.9-dev.219", "0.2.0-dev.{code}"),
        ("0.2.9-dev.229", "0.3.0-dev.{code}"),
        ("0.9.9-dev.299", "1.0.0-dev.{code}"),
        ("0.1.0", "0.1.1"),
    ]
    for src, want in cases:
        try:
            got = next_name(src)
        except Exception as e:  # noqa: BLE001
            got = f"ERR:{e}"
        check(got == want, f"next_name({src}) == {want}（实际 {got}）")
    check("patch += 1" in av_src and "patch >= 10" in av_src and "patch = 0" in av_src
          and "minor += 1" in av_src,
          "进位逻辑真写在 next_name 函数体里（不是只写在注释里）")

# ---------------------------------------------------------------------------
print("[3] local-dev.sh 的 cmd_build 真注入版本号")
# ---------------------------------------------------------------------------
ld = ROOT / "tools/local-dev.sh"
ld_src = strip_sh_comments(ld.read_text(encoding="utf-8")) if ld.exists() else ""
build_body = body_between(ld_src, "cmd_build()", "cmd_emu()")
check("--env" in build_body and "app_version.py" in build_body,
      "cmd_build 调 app_version.py --env 读版本（不是另算一遍）")
check("eval" in build_body and "APP_VERSION_CODE" in build_body,
      "cmd_build eval 注入 APP_VERSION/APP_VERSION_CODE")
check(re.search(r'APP_VERSION_CODE\s*=\s*"?\$APP_VERSION_CODE"?', build_body) is not None
      and "gradle" in build_body,
      "cmd_build 把 APP_VERSION/APP_VERSION_CODE 传给 gradle —— 少了这步 APK 又恒为 100")

# ---------------------------------------------------------------------------
print("[4] update.json 与 version.json 同源")
# ---------------------------------------------------------------------------
# relay/apk/ 整个目录被 .gitignore 忽略（那是「跑起来才有的产物」：本机 publish
# 或 relay 从 Release 拉包时才生成）。CI 的干净检出里根本没有 update.json ——
# 以前这里写死 check(uj.exists()) 恒红，precheck 一进 CI 就红。所以：有就比对
# （本机/发布机上咬住版本分裂），没有就跳过（CI 上由 [5][6] 的源码判据兜底）。
uj = ROOT / "relay/apk/update.json"
if uj.exists():
    u = json.loads(uj.read_text(encoding="utf-8"))
    check(u.get("code") == code,
          f"update.json.code == version.json.code（{u.get('code')} vs {code}）")
    check(u.get("name") == name,
          f"update.json.name == version.json.name（{u.get('name')} vs {name}）")
    expected_file = f"app-{code}.apk"
    check(u.get("file") == expected_file,
          f"update.json.file == {expected_file}（实际 {u.get('file')}）")
    check(bool(u.get("sha256")) and len(str(u.get("sha256", ""))) == 64,
          "update.json.sha256 是 64 位 hex")
    check(isinstance(u.get("size"), int) and u["size"] > 0, "update.json.size 是正数")
else:
    print("  skip 本机无 relay/apk/update.json（被 .gitignore 忽略，CI 干净检出里没有；跳过比对）")

# ---------------------------------------------------------------------------
print("[5] publish 真按同一份版本写 update.json")
# ---------------------------------------------------------------------------
check("def publish" in av_src and "read()" in av_src,
      "app_version.publish 从 read() 取 code/name（不是另算）")
check('code=code' in av_src and 'name=name' in av_src and 'UPDATE_JSON' in av_src,
      "publish 用同一 code/name 写 update.json")
check("APP_VERSION_CODE" in av_src and "APP_VERSION" in av_src,
      "--env 输出 APP_VERSION/APP_VERSION_CODE 两个变量")

# ---------------------------------------------------------------------------
print("[6] CI 版本号同源：读 version.json，不用 github.run_number")
# ---------------------------------------------------------------------------
# 2026-12-17 发现：本地 publish 的 #219 与 CI 第 217 次运行出的 0.1.0-dev.217
# 各说各话 —— CI 把工作流运行次数当 app 版本号，出来的包 versionCode 比线上小，
# 手机不当它是更新，GitHub Release latest 反而成了降级包。
wf_path = ROOT / ".github/workflows/build.yml"
wf_src = wf_path.read_text(encoding="utf-8") if wf_path.exists() else ""
wf_code = "\n".join(l for l in wf_src.splitlines() if not l.lstrip().startswith("#"))
check("Resolve version" in wf_code and "tools/app_version.py --env" in wf_code,
      "CI 有 Resolve version 步骤，用 app_version.py --env 读 version.json")
check('echo "APP_VERSION=$APP_VERSION" >> "$GITHUB_ENV"' in wf_code
      and 'echo "APP_VERSION_CODE=$APP_VERSION_CODE" >> "$GITHUB_ENV"' in wf_code,
      "CI 把 APP_VERSION / APP_VERSION_CODE 写进 GITHUB_ENV 传给后面步骤")
check("github.run_number" not in wf_code,
      "CI 不再把 github.run_number 当版本号（否则 CI 217 会小于线上 219）")
check(re.search(r"APP_VERSION(?:_CODE)?\s*:\s*\$", wf_code) is None,
      "Build 步骤不再用 workflow 表达式覆盖 APP_VERSION / APP_VERSION_CODE")
check('CODE="${APP_VERSION_CODE:' in wf_code,
      "Generate update.json 的 code 取 APP_VERSION_CODE（与 version.json 同源）")
if "Resolve version" in wf_code and "Build release APK" in wf_code:
    check(wf_code.find("Resolve version") < wf_code.find("Build release APK"),
          "Resolve version 排在 Build release APK 之前（GITHUB_ENV 才看得到）")
if "Resolve version" in wf_code and "Generate update.json" in wf_code:
    check(wf_code.find("Resolve version") < wf_code.find("Generate update.json"),
          "Resolve version 排在 Generate update.json 之前")

print()
if fails:
    print(f"版本号判据未通过：{len(fails)} 项")
    for f in fails:
        print("  - " + f)
    sys.exit(1)
print("版本号判据全部通过。")
sys.exit(0)
