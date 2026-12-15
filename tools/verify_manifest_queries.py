#!/usr/bin/env python3
"""包可见性自检：profiles.json 里的平台在 Android 11+ 必须能被 PackageManager 看见。

2026-12-15 真机：填了 `com.hpbr.bosszhipin`、BOSS 也装了，点「打开目标应用」提示没有
软件可以打开，演示自检也说「填的 1 个包名一个都没装」。原因是 AndroidManifest 的
`<queries>` 漏了 BOSS（还有欢友 / 伊对 / 觅友）。Android 11+ 不声明 queries 时
`getLaunchIntentForPackage()` / `getPackageInfo()` 对不可见的包恒返回 null ——
**不崩、不报错，只是表现得像没装**。

判据：
  1. profiles.json 里每个平台的包名都在 <queries> 里显式声明；
  2. <queries> 里还有一条 MAIN + LAUNCHER 的 intent 兜底，这样用户手填的、
     profiles.json 里没有的包名（企业版 / 分身 / 新平台）也能看到。
"""
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PROFILES = ROOT / "app/src/main/assets/profiles.json"
MANIFEST = ROOT / "app/src/main/AndroidManifest.xml"

fails = []


def check(ok, msg):
    print(("  ok   " if ok else "  FAIL ") + msg)
    if not ok:
        fails.append(msg)


data = json.loads(PROFILES.read_text(encoding="utf-8"))
plats = [k for k in data
         if not k.startswith("_") and not k.startswith("com.mock.")]
# com.mock.* 是联调沙盒，precheck 第 37 步明令禁止进正式包清单，所以不要求声明。

src = MANIFEST.read_text(encoding="utf-8")
m = re.search(r"<queries>(.*?)</queries>", src, re.S)
body = m.group(1) if m else ""
check(bool(body), "AndroidManifest.xml 里有 <queries> 块")

declared = set(re.findall(r'<package\s+android:name="([^"]+)"', body))
missing = [pkg for pkg in plats if pkg not in declared]
check(not missing, "profiles.json 的每个平台包名都在 <queries> 显式声明"
      + ("" if not missing else f"（漏了：{'、'.join(missing)}）"))

for pkg in plats:
    if pkg in declared:
        print(f"       {pkg} → ok")

has_main = re.search(r'<action\s+android:name="android\.intent\.action\.MAIN"', body) is not None
has_launcher = re.search(r'<category\s+android:name="android\.intent\.category\.LAUNCHER"', body) is not None
check(has_main and has_launcher,
      "<queries> 有 MAIN + LAUNCHER 兜底（手填的非 profiles 包名也能打开）")

print()
if fails:
    print(f"{len(fails)} 项不通过。")
    sys.exit(1)
print("包可见性自检全部通过。")
