#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""沙盒假平台（mockplatform）与主 App 之间的接缝。

## 为什么需要它

沙盒的全部价值在于「它的节点结构，主 App 真的能按 profiles.json 读出来」。
这一点没法在编译期验证，而坏掉的症状又全都长得一样：

    演示开了，日志说"没读到消息" / "找不到发送按钮" / "原地不动"

三种症状对应三个完全不同的原因（id 拼错、后缀对不上、按钮文案被改了），
但界面上看不出区别，而且 precheck 现有任何一步都查不到 —— 沙盒的代码
在 `mockplatform/` 下，`app/src/main/java` 之外的检查一律不扫。

## 查什么

1. settings 里有没有 include 这个模块（没有的话 CI 少出一个产物，构建全绿）
2. 两个 applicationId 和 profiles.json 里的 key 是否**逐字**一致
3. profiles 里写的每个 viewId，ids.xml 里有没有定义（拼错 = 静默 null）
4. A 用 send 选择器、B 靠文案兜底 —— 这个分工被"顺手补齐"就丢了覆盖
5. 气泡 id 的名字和 message 选择器后缀对不对得上
6. 「发送必失败」那条分支必须 return 在清空输入框之前（顺序错了主 App 会误判成功）
7. 发送成功必须清空输入框（主 App 的唯一确认判据）
8. 「下一个未读」必须跟着未读数显隐（恒显示 = 永远切不到下一个平台）
9. CI 两个产物都在，且 Release 只挂主 App 那个

用法：
    python tools/verify_mock_platform.py
"""
import io
import json
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MOCK = os.path.join(ROOT, "mockplatform")
IDS = os.path.join(MOCK, "src", "main", "res", "values", "ids.xml")
MAIN_KT = os.path.join(MOCK, "src", "main", "java", "com", "mock", "chat", "MainActivity.kt")
GRADLE = os.path.join(MOCK, "build.gradle.kts")
PROFILES = os.path.join(ROOT, "app", "src", "main", "assets", "profiles.json")
SETTINGS = os.path.join(ROOT, "settings.gradle.kts")
WORKFLOW = os.path.join(ROOT, ".github", "workflows", "build.yml")

fail = 0
n_pass = 0


def read(path):
    if not os.path.exists(path):
        return ""
    return io.open(path, encoding="utf-8", errors="replace").read()


def strip_comments(text):
    """判代码之前先剥注释。

    踩过：接缝在注释里也写了一遍（"必须 return 在清空之前"这种说明），
    于是"删掉代码只留注释"照样绿。
    """
    text = re.sub(r"/\*[\s\S]*?\*/", "", text)
    text = re.sub(r"<!--[\s\S]*?-->", "", text)
    text = re.sub(r"(?m)//.*$", "", text)
    return text


def strip_hash_comments(text):
    """YAML 的注释是 `#` 打头。只剥整行注释 —— 行尾 `#` 可能出现在 URL 里。"""
    return "\n".join(
        ln for ln in text.splitlines() if not ln.lstrip().startswith("#")
    )


def ok(msg):
    global n_pass
    n_pass += 1
    print("  ✓ " + msg)


def bad(msg):
    global fail
    fail += 1
    print("  FAIL " + msg)


def block_of(text, header):
    """取 `header` 后面那个花括号块的**内容**（不含最外层括号）。

    只用来读"这个分支里做了什么"，不做语法分析。找不到返回 ""。
    """
    i = text.find(header)
    if i < 0:
        return ""
    j = text.find("{", i)
    if j < 0:
        return ""
    depth = 0
    for k in range(j, len(text)):
        if text[k] == "{":
            depth += 1
        elif text[k] == "}":
            depth -= 1
            if depth == 0:
                return text[j + 1:k]
    return ""


def skin_of(flavor):
    return read(os.path.join(MOCK, "src", flavor, "java", "com", "mock", "chat", "Skin.kt"))


def skin_id(skin_text, symbol):
    """从 Skin.kt 里取 `val inputId = R.id.et_input` 的 `et_input`。"""
    m = re.search(r"val\s+%s\s*=\s*R\.id\.([A-Za-z_]\w*)" % symbol, skin_text)
    return m.group(1) if m else ""


def main():
    ids_text = read(IDS)
    main_kt = strip_comments(read(MAIN_KT))
    gradle = strip_comments(read(GRADLE))
    workflow = strip_hash_comments(read(WORKFLOW))

    # 1. 模块有没有被 include
    #    先剥注释：`// include(":mockplatform")` 这种"注释掉"的写法，
    #    正则照样能匹配上 —— 而 CI 里那个模块其实已经被摘掉了。踩过。
    if re.search(r"include\s*\(\s*[\"']:mockplatform[\"']\s*\)", strip_comments(read(SETTINGS))):
        ok("settings 里 include 了 :mockplatform")
    else:
        bad("settings.gradle.kts 没有 include(\":mockplatform\") —— CI 会照样全绿，只是没有沙盒产物")

    # 2. applicationId ↔ profiles key
    flavor_pkgs = dict(
        re.findall(r'create\(\s*"(\w+)"\s*\)\s*\{[^}]*?applicationId\s*=\s*"([^"]+)"',
                   gradle, re.S)
    )
    if len(flavor_pkgs) >= 2:
        ok("两个 flavor 都有 applicationId：" + "、".join(sorted(flavor_pkgs.values())))
    else:
        bad("mockplatform/build.gradle.kts 里找不到两个 flavor 的 applicationId（实际 %d 个）"
            % len(flavor_pkgs))

    try:
        profiles = json.loads(read(PROFILES))
    except Exception as e:
        bad("profiles.json 解析失败：%s" % e)
        profiles = {}

    for pkg in sorted(flavor_pkgs.values()):
        if pkg in profiles:
            ok("profiles.json 里有 %s" % pkg)
        else:
            bad("profiles.json 里缺 %s —— App 认不出这个平台，表现是「读不到任何消息」" % pkg)

    # 3. profiles 里的 viewId 值必须在 ids.xml 里有定义
    #    场景层从 dump 生成的 id 落在 ids_gen.xml（mock_from_dump.py --write 的产物），
    #    同样是本包资源，一起算数 —— 只认 ids.xml 会把 Soul 场景的 93 个真实 id 全判成「没定义」。
    ids_defined = set(re.findall(r'<item\s+name="([A-Za-z_]\w*)"\s+type="id"', ids_text))
    ids_gen_path = os.path.join(MOCK, "src/main/res/values/ids_gen.xml")
    if os.path.exists(ids_gen_path):
        ids_defined |= set(re.findall(r'<item\s+name="([A-Za-z_]\w*)"\s+type="id"',
                                      read(ids_gen_path)))
    if not ids_defined:
        bad("ids.xml 里一个 id 都没有 —— 源码里 R.id.xxx 会编译失败，但先记一条")
    for pkg in sorted(flavor_pkgs.values()):
        prof = profiles.get(pkg) or {}
        for field in ("messageList", "input", "pageHint", "nextUnread", "send", "peerName"):
            for sel in prof.get(field) or []:
                if sel.get("by") != "viewId":
                    continue
                v = sel.get("value", "")
                if v not in ids_defined:
                    bad("%s.%s 引用了 viewId=%s，但 ids.xml 里没定义（静默 null，不报错）"
                        % (pkg, field, v))
    if not fail:
        ok("profiles.json 引用的 viewId 全部在 ids.xml 里有定义")

    # 每段都必须有 nextUnread：没有它演示只能在同一个会话里打转。
    # 例外：Soul 的消息列表页（#recycler_view 的行只暴露空 ViewGroup，昵称/最后一条/红点
    # 全对无障碍不可见，见 dumps/soul消息列表.txt）没法挑未读会话 —— 它没有 nextUnread
    # 是平台能力缺失，不是忘了配；主 App 的演示不会拿它当目标平台。
    NO_NEXT_UNREAD_OK = {"cn.soulapp.android"}
    for pkg in sorted(flavor_pkgs.values()):
        if pkg in NO_NEXT_UNREAD_OK:
            continue
        if not (profiles.get(pkg) or {}).get("nextUnread"):
            bad("%s 没有 nextUnread —— 演示永远切不到下一个会话" % pkg)

    # 4. A 用选择器、B 靠文案兜底
    pa = profiles.get("com.mock.chat.a") or {}
    pb = profiles.get("com.mock.chat.b") or {}
    if pa.get("send"):
        ok("假平台A 用 send 选择器（测「配对了就认得」）")
    else:
        bad("假平台A 的 send 是空的 —— 它应当配一个显式选择器")
    if pb.get("send"):
        bad("假平台B 的 send 不该有值：它存在的意义是压 findSendButton 的文案兜底")
    else:
        ok("假平台B 的 send 刻意留空（测「没配对也认得」）")

    # B 的按钮文案必须满足主 App 的兜底规则：以「发送」开头、长度 ≤ 8
    send_text = re.search(r'const\s+val\s+SEND_TEXT\s*=\s*"([^"]*)"', skin_of("chatB"))
    if send_text:
        t = send_text.group(1)
        if t.startswith("发送") and len(t) <= 8:
            ok("假平台B 的按钮文案「%s」在兜底规则内（前缀发送 / 长度≤8）" % t)
        else:
            bad("假平台B 的按钮文案「%s」不在兜底规则内 —— 演示会停在「找不到发送按钮」" % t)
    else:
        bad("读不到 chatB 的 SEND_TEXT")

    # 5. 气泡 id 与 message 选择器后缀
    for flavor, pkg in (("chatA", "com.mock.chat.a"), ("chatB", "com.mock.chat.b")):
        skin = skin_of(flavor)
        left = skin_id(skin, "bubbleLeftId")
        right = skin_id(skin, "bubbleRightId")
        msg = ((profiles.get(pkg) or {}).get("message") or [{}])[0]
        value = msg.get("value", "")
        if not left or not right:
            bad("%s 的 Skin.kt 里读不到 bubbleLeftId/bubbleRightId" % flavor)
            continue
        # 方向判定靠 id 前缀，读正文靠 message 选择器命中容器 —— 两者必须都成立
        if not (left.startswith("left_") and right.startswith("right_")):
            bad("%s 的气泡 id 没有 left_/right_ 前缀（%s / %s）—— 方向判定会掉到位置那几档"
                % (flavor, left, right))
        if msg.get("by") == "viewIdEnds" and value and left.endswith(value) and right.endswith(value):
            ok("%s 的 message 后缀「%s」同时命中左右两个气泡" % (flavor, value))
        else:
            bad("%s 的 message 选择器（%s=%s）命中不了气泡容器"
                % (flavor, msg.get("by"), value))

    # 6. 「发送必失败」分支：return 在清空之前，且块内不动输入框
    fail_block = block_of(main_kt, "if (failNext)")
    if not fail_block:
        bad("MainActivity 里找不到 if (failNext) 分支 —— 沙盒就没有「发送失败」这个负样本")
    else:
        if "return" in fail_block and "clear(" not in fail_block and "commitSend" not in fail_block:
            ok("「发送必失败」分支只提示、不碰输入框就返回（主 App 才能识别出没发出去）")
        else:
            bad("「发送必失败」分支里清空或上屏了 —— 主 App 会把它当成发出去了，演示计数虚高")

    # 7. 发送成功要清空输入框
    commit = block_of(main_kt, "private fun commitSend")
    if "clear()" in commit and "msgs.add" in commit:
        ok("发送成功：先清空输入框，再把消息上屏")
    else:
        bad("commitSend 里没有清空输入框 —— 主 App 的唯一确认判据（输入框变空）永远不成立")

    # 8. 「下一个未读」跟着未读数显隐
    if re.search(r"nextBtn\.visibility\s*=\s*if\s*\(\s*convs\.any\s*\{[^}]*unread\s*>\s*0", main_kt):
        ok("「下一个未读」只在有未读时出现（没未读 = 告诉主 App 该切平台了）")
    else:
        bad("「下一个未读」的显隐不再依赖未读数 —— 演示会以为永远还有会话，切不到下一个平台")

    # 9. 换会话要清空输入框
    #    真平台每个会话各有各的草稿，不会把上一条没发出去的字带过来。
    #    假平台复用同一个 EditText，残留会让主 App 的「已有内容不覆盖」守卫
    #    从第二个会话起全部跳过 —— 看起来像演示循环坏了，其实是对面不像真的。
    openc = block_of(main_kt, "private fun openChat")
    if "input.text?.clear()" in openc:
        ok("换会话会清空输入框（否则第二个会话起会被「已有内容不覆盖」全跳过）")
    else:
        bad("openChat 没清空输入框 —— 残留草稿会让后续会话全部跳过，且症状像程序坏了")

    # 10. CI：两个产物都在，Release 只挂主 App
    if "mock-platform-apk" in workflow and "autoreply-apk" in workflow:
        ok("CI 同时上传主 App 与沙盒两个产物")
    else:
        bad("CI 少了沙盒产物（mock-platform-apk）—— 手机会装不到假平台")
    if re.search(r"download-artifact@v\d+[\s\S]{0,200}?name:\s*autoreply-apk", workflow):
        ok("Release 只下载主 App 那个产物")
    else:
        bad("Release 的 download-artifact 没点名 autoreply-apk —— 沙盒 APK 会跟着挂到 Release 页面上")

    # 11. 场景层（按真实 dump 重建界面）—— 这一层的每个错法都"不崩、只是测错了"
    scene_kt = strip_comments(read(os.path.join(MOCK, "src/main/java/com/mock/chat/SceneView.kt")))
    main_kt2 = strip_comments(read(MAIN_KT))
    scenes_dir = os.path.join(MOCK, "src/main/assets/scenes")

    # 空输入框在 dump 里显示的是**占位提示**。setText 它，主 App 会以为框里已有草稿，
    # 于是"已有内容不覆盖"守卫挡住一切填入 —— 症状是"场景能看，但一个字都填不进去"。
    if re.search(r"v\.setHint\(text\)", scene_kt) and not re.search(r"v\.setText\(text\)", scene_kt):
        ok("EditText 用 setHint（占位提示不能当成已有草稿）")
    else:
        bad("SceneView 把占位提示 setText 了 —— 重建后主 App 会以为输入框有草稿")

    if "getIdentifier(idName, \"id\", ctx.packageName)" in scene_kt:
        ok("id 按名字查本包资源（不写死 R.id）")
    else:
        bad("SceneView 没有按名字查 id —— 真平台的 id 名一个都设不上")

    # margin 是相对父的；用"减根原点"的绝对坐标会让父的偏移再叠加一遍，逐层漂开。
    if re.search(r"box\.getInt\(0\) - \(par\?\.second", scene_kt):
        ok("margin 相对父节点算（绝对坐标会逐层漂移）")
    else:
        bad("SceneView 的 margin 不是相对父算的 —— 层级一深整屏就散")

    if re.search(r"parent\.addView\(v, lp\)[\s\S]{0,400}?clipChildren = false", scene_kt):
        ok("关掉父的裁剪（引用框会溢出气泡）")
    else:
        bad("没有 clipChildren=false —— 撑高的引用框会被父裁掉")

    # 场景层必须把原界面 GONE：否则无障碍树里同时有两套节点，读屏会读到重复消息。
    if re.search(r"contentCol\.visibility = View\.GONE", main_kt2) and \
            re.search(r"nextBtn\.visibility = View\.GONE", main_kt2):
        ok("场景层开启时原界面 GONE（否则树里有两套节点）")
    else:
        bad("场景层没把原界面藏起来 —— 读屏会读到重复消息")

    if re.search(r"sceneHolder\.setOnLongClickListener[\s\S]{0,200}?toggleScene\(\)", main_kt2):
        ok("场景层有退出通道（标题已 GONE，控制台叫不出来）")
    else:
        bad("场景层没有退出通道 —— 进去就只能重启 App")

    # 场景文件是生成物，缺了不会编译失败，只会"点开重建界面→提示没有场景"。
    for f in ("com_mock_chat_a.json", "com_mock_chat_b.json"):
        p = os.path.join(scenes_dir, f)
        if os.path.exists(p) and os.path.getsize(p) > 200:
            ok("场景文件在位：%s" % f)
        else:
            bad("缺场景文件 %s（跑 tools/mock_from_dump.py --write）" % f)

    # 12. 场景里出现的每个 id 都得有资源，否则重建时 setId 静默跳过 ——
    #     节点画得出来、选择器一条都命中不了，而日志里什么都不会说。
    declared = set(re.findall(r'<item\b[^>]*\bname="([^"]+)"', read(IDS)))
    gen = os.path.join(MOCK, "src/main/res/values/ids_gen.xml")
    if os.path.exists(gen):
        declared |= set(re.findall(r'<item\b[^>]*\bname="([^"]+)"', read(gen)))
    missing = []
    if os.path.isdir(scenes_dir):
        for f in sorted(os.listdir(scenes_dir)):
            if not f.endswith(".json"):
                continue
            try:
                scene = json.load(io.open(os.path.join(scenes_dir, f), encoding="utf-8"))
            except Exception:
                bad("场景 %s 不是合法 JSON" % f)
                continue
            for n in scene.get("nodes") or []:
                i = n.get("id")
                if i and i not in declared and i not in missing:
                    missing.append(i)
    if not missing:
        ok("场景里的 id 都有资源声明（否则 setId 静默失效）")
    else:
        bad("这些 id 在场景里出现、却没资源声明：%s" % ", ".join(missing[:6]))

    # 13. 场景文件名必须是 profiles.json 里真有的包名 —— 防止拿测试数据生成的
    #     假场景混进仓库（这类文件不报错，只会让"重建"看起来发生了、内容却是编的）。
    known = set((json.loads(read(PROFILES)).get("profiles")
                 or json.loads(read(PROFILES))).keys())
    stray = []
    if os.path.isdir(scenes_dir):
        for f in sorted(os.listdir(scenes_dir)):
            if f.endswith(".json") and f[:-5].replace("_", ".") not in known:
                stray.append(f)
    if not stray:
        ok("场景文件名都对得上 profiles.json 里的包名")
    else:
        bad("来历不明的场景：%s（测试数据生成的？）" % ", ".join(stray))

    # 14. 必须能复现「发送键在树里、但矩形是 0×0」（同城「框里有字」的真形态）。
    #
    # 主 App 对这种情况只能按屏幕右缘量（NodeQuery.sendEdgePoint）。沙盒不给这个态，
    # 那条路在本机就永远走不到 —— 而它正是真机上唯一能用的那条。
    # 试过两条不管用的路（importantForAccessibility / 关掉 clickable），
    # 都不影响节点是否出现；真正能被主 App 判掉的是**矩形失效**。
    if "setBoundsInScreen(android.graphics.Rect(0, 0, 0, 0))" in main_kt:
        ok("沙盒能把发送键的上报矩形压成 0×0（复刻同城「框里有字」）")
    else:
        bad("沙盒没有把发送键的矩形压成 0×0 这条路 —— sendEdgePoint 在真机上唯一的"
            "指望，在本机永远验不到")
    if re.search(r'hasExtra\("hiddenSend"\)', main_kt) and 'hiddenSend = !hiddenSend' in main_kt:
        ok("hiddenSend 既能从 am start 注入，也能在控制台里切换")
    else:
        bad("hiddenSend 缺注入入口或控制台开关：跑一遍就得改一次代码")
    if (pa.get("sendEdgeTap") is True):
        ok("假平台A 打开了 sendEdgeTap（否则锚点命中，右缘那条路走不到）")
    else:
        bad("假平台A 没开 sendEdgeTap —— 满屏节点下锚点总能命中，sendEdgePoint 永远不跑")

    # 15. 必须能复现「空框时右端是表情键、有字才变成发送键」。
    #
    # 2026-12-06 第三轮真机：同城空框也点"右端那一格"，那一格其实是表情键 ——
    # 手势成功、日志写着「已点发送」，平台一条没收到，而且连点三次。
    # 沙盒原来两种态长得一样（发送键一直在），这条错在本机永远复现不出来。
    # 判据三条：开关能注入/切换、空框时发送键 GONE、有字时把上报矩形压成 0×0。
    if re.search(r'hasExtra\("swapSend"\)', main_kt) and "swapSend = !swapSend" in main_kt:
        ok("swapSend 既能从 am start 注入，也能在控制台里切换")
    else:
        bad("swapSend 缺注入入口或控制台开关：这个态只能拿真号去调")
    if "sendBtn.visibility = if (swapSend && !hasText) View.GONE else View.VISIBLE" in main_kt:
        ok("空框时把发送键藏起来（右端只剩表情键，和真机一致）")
    else:
        bad("swapSend 下空框没把发送键藏起来：主 App 会以为右端它是发送键，点下去弹表情面板")
    if re.search(r"swapSend\s*&&\s*!input\.text\.isNullOrEmpty\(\)", main_kt):
        ok("有字时把发送键的上报矩形压成 0×0（同城「有字」那一份的真形态）")
    else:
        bad("swapSend 下没把「有字」时的矩形压成 0×0：锚点会直接命中，"
            "sendEdgePoint 在沙盒里永远走不到")
    if "hiddenByDraft" in main_kt and "val hiddenByDraft = swapSend" in main_kt:
        ok("框里有字时那颗「下一个未读」跟着消失（同城 #fastreplyview 就是这么 hidden 的）")
    else:
        bad("框里有字时箭头还在：主 App 分不出「这条没发出去」和「这一轮做完了」")

    if fail:
        print()
        print("沙盒接缝有 %d 处对不上。" % fail)
        return 1
    print("  沙盒接缝：%d 项全过" % n_pass)
    return 0


if __name__ == "__main__":
    sys.exit(main())
