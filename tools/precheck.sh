#!/usr/bin/env bash
# 提交前自检：只查「必现失败」的五类问题。
#
# 本机没有 JDK / Android SDK，编译验证只能靠 CI（一次 1~6 分钟）。
# 但有几类错误完全不需要编译器就能查出来，而且每一类都已经让 CI 白跑过一轮：
#
#   1. 用了 R. 却没 import com.autoreply.app.R      （跨包引用不会自动可见）
#   2. layout 引用了不存在的 @string / @color
#   3. findViewById 的 id 没在 layout 或 ids.xml 里声明
#   4. Manifest 声明的类没有对应文件
#   5. assets 里的 JSON 不合法（运行时才炸，最隐蔽）
#   6. 用了项目内的类却没 import
#   7. 乱码字符 / 字符串没闭合 / 块注释嵌套（写了个"斜杠星号"把后面全注释掉）
#   8. addView 里调的构造函数不存在（改函数名漏改调用处）
#   9. 同一作用域里重复声明（新写一份忘了删旧的，报错位置完全对不上）
#  10. 会话记忆的接缝算法（Python 复刻 + 7 种窗口形状）
#  11. 事实抽取的正则（"她 28 岁"这类，错了不报错）
#  12. 平台类漏 import（ScrollView / AlertDialog…）
#  13. 心遇 dump 的消息抽取（噪音 / 左右判定）
#  14. SQLite selectionArgs 里混进 Long（编译期才报）
#  15. 多轮 messages 的组装规则（合并/首条 user/交替）
#  16. 提问模式（顺势追问 / 换题）与破功检测
#  17. 新平台 dump 的托管能力（按配置复现读取）
#  18. 人设丰富度（态度/生活碎片/幽默）
#  19. 情绪层（对方情绪判定 / 关系时间线闸门 / 提示词接缝）
#
# 用法：bash tools/precheck.sh
# 退出码非 0 就别 push。

set -u
cd "$(dirname "$0")/.." || exit 1

fail=0
say() { printf '%s\n' "$*"; }
bad() { printf '  ✗ %s\n' "$*"; fail=1; }

say "== 1. R 引用需要 import =="
r_fail=0
while IFS= read -r f; do
    uses=$(grep -c 'R\.\(id\|string\|layout\|drawable\|mipmap\|color\|style\)\.' "$f" || true)
    has=$(grep -c '^import com.autoreply.app.R$' "$f" || true)
    if [ "$uses" -gt 0 ] && [ "$has" -eq 0 ]; then
        bad "$f 用了 R. 但没有 import com.autoreply.app.R"
        r_fail=1
    fi
done < <(find app/src/main/java -name '*.kt')
[ "$r_fail" -eq 0 ] && say "  ✓ 通过"

say "== 2. layout 引用的 string / color =="
layout_fail=0
while IFS= read -r s; do
    grep -q "name=\"$s\"" app/src/main/res/values/strings.xml || { bad "缺少 string: $s"; layout_fail=1; }
done < <(grep -oh '@string/[a-z_0-9]*' app/src/main/res/layout/*.xml 2>/dev/null | sed 's|@string/||' | sort -u)
while IFS= read -r c; do
    grep -q "name=\"$c\"" app/src/main/res/values/colors.xml || { bad "缺少 color: $c"; layout_fail=1; }
done < <(grep -oh '@color/[a-z_0-9]*' app/src/main/res/layout/*.xml 2>/dev/null | sed 's|@color/||' | sort -u)
[ "$layout_fail" -eq 0 ] && say "  ✓ 通过"

say "== 3. findViewById 的 id 是否声明 =="
id_fail=0
while IFS= read -r i; do
    if grep -q "@+id/$i" app/src/main/res/layout/*.xml 2>/dev/null; then continue; fi
    if grep -q "name=\"$i\"" app/src/main/res/values/ids.xml 2>/dev/null; then continue; fi
    bad "id 未声明: $i（既不在 layout 也不在 ids.xml）"
    id_fail=1
done < <(grep -oh 'R\.id\.[a-zA-Z_0-9]*' app/src/main/java/com/autoreply/app/ui/*.kt 2>/dev/null | sed 's/R\.id\.//' | sort -u)
[ "$id_fail" -eq 0 ] && say "  ✓ 通过"

say "== 4. Manifest 声明的类 =="
man_fail=0
while IFS= read -r c; do
    p="app/src/main/java/com/autoreply/app/$(printf '%s' "$c" | tr '.' '/').kt"
    [ -f "$p" ] || { bad "Manifest 声明了 $c，但 $p 不存在"; man_fail=1; }
done < <(grep -o 'android:name="\.[a-zA-Z.]*"' app/src/main/AndroidManifest.xml | sed 's/android:name="\.//;s/"//')
[ "$man_fail" -eq 0 ] && say "  ✓ 通过"

say "== 5. assets 里的 JSON =="
json_fail=0
for f in app/src/main/assets/*.json app/src/main/assets/personas/*.json; do
    [ -f "$f" ] || continue
    if command -v python >/dev/null 2>&1; then
        python -c "import json,sys; json.load(open(sys.argv[1],encoding='utf-8'))" "$f" 2>/dev/null \
            || { bad "$f 不是合法 JSON"; json_fail=1; }
    fi
done
[ "$json_fail" -eq 0 ] && say "  ✓ 通过"

say "== 6. 项目内的类有没有漏 import =="
# 这一项是补上"类型错误只能靠 CI"的缺口里最容易命中的那类：
# 用了 PlatformProfile 却没 import，本地零成本可查，CI 上要跑几分钟才发现。
if command -v python >/dev/null 2>&1; then
    python tools/check_imports.py || fail=1
else
    say "  （没有 python，跳过）"
fi

say "== 7. 乱码字符 / 字符串闭合 / 块注释嵌套 / 续行运算符 =="
# 三项都是 CI 报错但极难看懂的：
#   乱码在界面上是个方块；
#   字符串没闭合会一次报四五条 "Expecting '"'" 且位置对不上真实原因；
#   块注释里写了"斜杠星号"（例如文档里提 assets 下的 json 文件名）会**再开一层注释**
#   —— Kotlin 的注释可以嵌套 —— 后面整个文件被吞掉，
#   报 `Missing '}'` + 满屏 Unresolved reference，真因离报错位置几百行；
#   `}` 收尾后换行接 `!=` 之类二元运算符 —— Kotlin 不允许，报 `Expecting an element`。
if command -v python >/dev/null 2>&1; then
    python tools/check_encoding.py || fail=1
else
    say "  （没有 python，跳过）"
fi

say "== 8. addView 里调的构造函数是否真的存在 =="
# 三页 UI 全是代码搭的：addView(xxx(...)) 里的 xxx 必然是同文件的私有函数。
# 改了函数名却漏改调用处时，Kotlin 只甩一句 Unresolved reference，
# 而那是 CI 跑几分钟之后才看到的（这次就是：label() 改成 mono() 漏了顶栏那行）。
if command -v python >/dev/null 2>&1; then
    python tools/check_local_calls.py || fail=1
else
    say "  （没有 python，跳过）"
fi

say "== 9. 同一作用域里有没有重复声明 =="
# 改一个已有属性时"新写一份、忘了删旧的"，Kotlin 会报成
# 「AppConfig.kt:19:65 Missing '}'」+ 满屏 Unresolved reference ——
# 真正的原因在文件中间，前后几条报错全是连带后果。
# 括号是平衡的、import 是全的、字符串也是闭合的，前 8 步一条都查不出来。
if command -v python >/dev/null 2>&1; then
    python tools/check_dupes.py || fail=1
else
    say "  （没有 python，跳过）"
fi

say "== 10. 会话记忆的接缝算法 =="
# "聊长了回复对不上"这类问题的根源，都是 merge 把窗口关系判错了。
# 这个脚本用 Python 复刻同一套判定，跑 7 种窗口形状
# （正常续聊 / 窗口滑动 / 用户翻历史 / 换人 / 顶部多一条 / 重复句 / 同文不同向）。
# 改了 ConversationMemory.merge 必须同步改它，否则这里会变成"假通过"。
if command -v python >/dev/null 2>&1; then
    python tools/verify_memory_merge.py || fail=1
else
    say "  （没有 python，跳过）"
fi

say "== 11. 事实抽取的规则 =="
# 抽事实错了不报错：把"我妹 28"记成"她 28"，模型会一本正经地说错话，
# 界面上却一切正常。这个脚本用同样几种真实会出现的句子钉住规则。
if command -v python >/dev/null 2>&1; then
    python tools/verify_fact_extractor.py || fail=1
else
    say "  （没有 python，跳过）"
fi

say "== 12. 用了 Android 平台类却没 import =="
# 第 6 步只查项目内的类（com.autoreply.*）。平台类漏 import 那边看不见，
# 本机不编译，只能等 CI —— 2026-11-28 因此白跑一轮（AutoReplyImeService:440 ScrollView）。
if command -v python >/dev/null 2>&1; then
    python tools/check_android_imports.py || fail=1
else
    say "  （没有 python，跳过）"
fi

say "== 14. selectionArgs 里有没有 Long =="
# `arrayOf(pkg, peer, now - 30L*86400000L)` 是 Array<Any>，签名要 Array<String>，
# 编译期才报（2026-11-30 CI 白跑一轮）。本机不编译，只能靠这一步兜。
if command -v python >/dev/null 2>&1; then
    python tools/check_selection_args.py || fail=1
else
    say "  （没有 python，跳过）"
fi

say "== 16. 提问模式 / 破功检测 =="
# ON_TOPIC 只许顺着追问（不给题库）、CHANGE_TOPIC 才给换题钩子；
# oocOf 抓套话/波浪号/复述/小作文，且不能误伤正常口语。
if command -v python >/dev/null 2>&1; then
    python tools/verify_style_and_ask.py || fail=1
else
    say "  （没有 python，跳过）"
fi

say "== 15. 多轮 messages 的组装规则 =="
# 合并同向气泡 / system 后首条必须是 user / 相邻不同角色 —— 错了网关直接 400，
# 或者模型开始"续写自己上一句"。纯逻辑，用 Python 复刻同一份规则。
if command -v python >/dev/null 2>&1; then
    python tools/verify_message_merge.py || fail=1
else
    say "  （没有 python，跳过）"
fi

say "== 18. 人设有没有「生活」（态度 / 生活碎片 / 幽默） =="
# 这三段缺了不会报错，模型只会悄悄变回"接话+提问"的平机器人。
if command -v python >/dev/null 2>&1; then
    python tools/check_persona_richness.py || fail=1
else
    say "  （没有 python，跳过）"
fi

say "== 17. 新平台 dump 能不能托管（按 profiles.json 的配置跑一遍） =="
# 新平台接入最容易自我欺骗：配了选择器、日志不报错，实际一条消息都没读出来。
# 这里用**同一套选择器语义**在 dump 上复现：能读出几条、方向对不对、输入框在不在。
if command -v python >/dev/null 2>&1; then
    for f in *dump.txt; do
        [ -f "$f" ] || continue
        case "$f" in 心遇*) continue ;; esac
        case "$f" in 语音*) continue ;; esac
        python tools/verify_dump_profile.py "$f" || fail=1
    done
    # 同城夜聊单独一条：它的**语音页**才是主形态，正文在 #tv_audio_to_text，
    # 整行没有 #ccv_content —— 只认文字气泡的配置会把对方说的话全读成我方，
    # 而且"可以托管"照样打印（2026-12-05 真踩）。dump 在 dumps/ 下，上面那轮扫不到。
    for f in dumps/同城*.txt; do
        [ -f "$f" ] || continue
        python tools/verify_dump_profile.py "$f" || fail=1
    done
else
    say "  （没有 python，跳过）"
fi

say "== 13. 心遇 dump：读出来的到底是不是人话 =="
# 心遇的消息节点没有 id，全靠「区域 + 长度/黑名单 + 跳过 WebView + 左右位置」筛。
# 配错不会报错，只会让草稿去回答「回复赚积分」，或把我方说的话当成对方的。
if command -v python >/dev/null 2>&1; then
    if [ -f 心遇dump.txt ]; then
        python tools/verify_xinyu_dump.py 心遇dump.txt || fail=1
    else
        say "  （没有 心遇dump.txt，跳过 —— 抓一份放根目录就能启用）"
    fi
    # 语音模式那一页：验「按住 说话」能不能被定位到（发语音条唯一可行的路径）
    if [ -f 心遇语音dump.txt ]; then
        python tools/verify_xinyu_dump.py 心遇语音dump.txt || fail=1
    else
        say "  （没有 心遇语音dump.txt，跳过）"
    fi
else
    say "  （没有 python，跳过）"
fi


say "== 19. 情绪层 =="
# 情绪判定是"判错不报错"的典型：把「好家伙」判成敷衍、把「积累」判成累，
# 回复就会对着平静的一句话加油添醋，界面上完全看不出来。
# 同时验两处接缝：system 有没有挂上情绪段、喊累时提问模式有没有真被关掉。
if command -v python >/dev/null 2>&1; then
    python tools/verify_emotion.py || fail=1
else
    say "  （没有 python，跳过）"
fi


say "== 20. 棘轮打分器 =="
# 这个自检防的不是崩溃，是"给出一个看起来合理的数字"。
# 它会核对词表是否仍与 Emotion.kt / ReplyEngine.kt 一致（改了 Kotlin 忘了改脚本时
# 打分器会静默变成另一套标准），并验证好坏两批回复的分差足够大。
if command -v python >/dev/null 2>&1; then
    python tools/verify_ratchet.py || fail=1
else
    say "  （没有 python，跳过）"
fi

# 21. 插件注册表
# 枚举写错不会报错，只会不生效：id 撞了 → 两个功能共用一个开关；
# needs 成环 → 那一项永远灰着；声明了却没接线 → 界面上有个点了没反应的开关。
# 这三种症状编译都能过、运行都不崩，只能靠静态一致性检查。
say "== 21. 插件注册表 =="
if command -v python >/dev/null 2>&1; then
    python tools/verify_features.py || fail=1
else
    say "  （没有 python，跳过）"
fi

say "== 22. 人设的声音指纹 =="
# 人设里声明的数字（emoji/emotion/口头禅）和示范句实际的声音经常不是一回事，
# 而模型学的是示范。最硬的一条是「示范句 p90 超过字数上限」：超了就会被
# ReplyEngine 截断，砍掉的多半是尾句语气词和追问 —— 每次生成都掉，必现。
# 顺带断言 tone.length 到底有没有被代码读取（这个字段死了一整轮，没人发现）。
if command -v python >/dev/null 2>&1; then
    python tools/voice_profile.py || fail=1
else
    say "  （没有 python，跳过）"
fi

say "== 23. Kotlin 语法陷阱 =="
# 本机没有 JDK，跑不了 kotlinc，而前 22 步全是"语义/一致性"检查，**没有一步看语法**。
# 2026-12-03 CI 就红在 `val has = { vararg kw: String -> … }`：Kotlin 的 lambda
# 参数不支持 vararg，但编译器报的是后面几行的 "Too many arguments for invoke"，
# 指着调用点，看着像别处坏了 —— 找错方向要花好几轮。
# 只收零误报的五条：vararg / for 冒号 / if 赋值 / 全角标点 / 字符串里 $var 紧跟汉字。
# 后两条是第二、三轮 CI 各抓到一个（`$label还没发过消息` 里的汉字会被当成变量名的一部分；
# `$label：` 反而安全，所以只有紧跟汉字才中招）。全角那条踩了两次假阳性才写对 ——
# 误报比漏报危险，一条检查一吵起来，第一个动作就是把它关掉。
if command -v python >/dev/null 2>&1; then
    python tools/verify_kotlin_syntax.py || fail=1
else
    say "  （没有 python，跳过）"
fi

say "== 24. 网页工坊与命令行工具的判据同步 =="
# tools/persona_studio.html 里有一份判据（六维口径、情绪词表、破功词表、阈值），
# 是 voice_profile.py 的浏览器端复刻 —— 因为网页读不到 Kotlin 源码，只能写死。
# 写死的东西一定会漂，而漂了不会报错，只会出现"网页说绿、命令行说红"，
# 然后两边都不被信任。这一条只做一件事：把网页里的常量抠出来逐项比。
#
# 顺带跑 reply_rate 的解析冒烟：真实测试的输出没有标准答案，但"版本切换 /
# 跳过草稿 / 连发合轮"这三件事有。
if command -v python >/dev/null 2>&1; then
    python tools/verify_studio_sync.py || fail=1
    python tools/reply_rate.py --selfcheck || fail=1
else
    say "  （没有 python，跳过）"
fi

say "== 25. 声音体检的三份实现有没有漂 =="
# 同一个判断现在写了三份：voice_profile.py（PC）、persona_studio.html（JS）、
# core/persona/VoiceCheck.kt（App）。三份必然漂，而漂了不报错 —— 只会出现
# "手机说绿、命令行说红"。这一条把会被复制的东西机器比一遍：
# 语气词表、三个问句正则、表情码位区间。
#
# 同时校验 App 用的那份基线（assets/voice_golden.json）有没有过期 ——
# 它一旦落后于内置人设，手机上的「声音体检」就会对用户报"与命令行不一致"，
# 而真正的原因是基线没更新。
if command -v python >/dev/null 2>&1; then
    python tools/verify_voice_sync.py || fail=1
    python tools/export_voice_golden.py --check || fail=1
else
    say "  （没有 python，跳过）"
fi

say "== 26. 人设工坊装进 App 之后，四处接缝有没有对上 =="
# 网页打进 APK 有四种「编译能过、运行静默失败」：
# 桥方法名改了、没 addJavascriptInterface、构建没复制进 assets、Manifest 没注册。
# 每一处都只表现为"点了没反应"，不报错、不留日志，所以只能靠比对名字。
if command -v python >/dev/null 2>&1; then
    python tools/verify_studio_app.py || fail=1
else
    say "  （没有 python，跳过）"
fi

say "== 27. 包里有没有不该进去的东西 =="
# 搬自达尔文 3.0 的 E0 体检（零 token、不碰模型）：密钥和个人绝对路径。
# 这是唯一一条**不可逆**的检查 —— key 进了 git 历史，删文件也捞得回来；
# 个人路径进了 assets，等于把开发机的目录结构发给每个用户。
if command -v python >/dev/null 2>&1; then
    python tools/verify_no_secrets.py || fail=1
else
    say "  （没有 python，跳过）"
fi

say "== 28. 多发开场白的续发接缝 =="
# 这条链路的错法全是"编译能过、CI 全绿、只是行为不对"：
# 续发分支写错位置（永远进不去）、greetingIndex 少传一层（重复填）、
# 冷却被改小（变成连发）。都对不出红来，只能比对名字和顺序。
if command -v python >/dev/null 2>&1; then
    python tools/verify_greeting_resume.py || fail=1
else
    say "  （没有 python，跳过）"
fi

say "== 29. 素材→人设 的分类落位 =="
# persona_forge 的核心是「哪句话该进哪个字段」。判错了不报错，
# 只是生成一份看着完整、实际把禁令写进好恶、把形容词写进身份的人设。
if command -v python >/dev/null 2>&1; then
    python tools/persona_forge.py --selfcheck || fail=1
else
    say "  （没有 python，跳过）"
fi

say "== 30. 引用的文件还在不在 =="
# 搬自达尔文 3.0 的 `darwin.py check`（四条里我们唯一缺的那条）：
# precheck → 脚本、Kotlin → assets、脚本 → 脚本。
# 这类错没有任何症状 —— 脚本改名后这一步会安静地跳过，你以为检查过了。
if command -v python >/dev/null 2>&1; then
    python tools/verify_refs.py || fail=1
else
    say "  （没有 python，跳过）"
fi

say "== 31. 人设预设档案柜不变量 =="
if command -v python >/dev/null 2>&1; then
    python tools/verify_presets.py || fail=1
else
    say "  （没有 python，跳过）"
fi

say "== 32. 工坊「追加 / 覆盖」的字段归属 =="
# 行为验证，不是查字符串：把 applyExtractedPersona 的原文抽出来在 node 里跑。
# 它踩过 —— 不勾「追加」时 `state.extra = {}` 顺手清掉了 boundaries / taboo_words
# （这两个字段本页不编辑、只负责原样带出去），导出的 json 静默缺两块，
# 界面上没有任何提示。改成查字符串的话，换个写法就漏，所以这里真跑一遍。
if command -v node >/dev/null 2>&1; then
    node tools/verify_studio_merge.js || fail=1
else
    say "  （没有 node，跳过）"
fi

say "== 33. 工坊模型提炼的 JSON 修复 =="
# 用户报的「模型没有返回合法 JSON」多半是 max_tokens 撞顶被截断，
# 而报错里那段"片段"永远是 JSON 开头，看不出真原因。
# 这一步跑 11 个语义用例（截断在数组中间 / 字符串中间 / 只剩开头），
# 再查 Kotlin 侧的调用顺序与 finish_reason 透传 —— 只查名字会假绿。
if command -v python >/dev/null 2>&1; then
    python tools/verify_json_repair.py || fail=1
else
    say "  （没有 python，跳过）"
fi

say "== 34. 问答助手的接线 =="
# 三处"两边各写一份字符串"的地方：跳转段名、EXTRA_FOCUS、入口三件套。
# 错了都不报错 —— 点了没反应 / 按钮不出现。段名集合直接从 SettingsActivity
# 的 section("…") 里读，两边改一边就红。
if command -v python >/dev/null 2>&1; then
    python tools/verify_help_wiring.py || fail=1
else
    say "  （没有 python，跳过）"
fi

say "== 35. 引用气泡取哪一段 =="
# 引用图片时引用框里只剩昵称「你」，老写法取第一个子节点 → 消息变成「你」
# → 下游走到「对方还没回」→ 真机现象是「有引用框就生成不出回复」。
# 13 个语义用例（Python 等价实现）+ Kotlin 侧接缝（含诊断入口是否接上）。
if command -v python >/dev/null 2>&1; then
    python tools/verify_quote_parse.py || fail=1
else
    say "  （没有 python，跳过）"
fi

say "== 36. 全自动演示闭环 =="
# 这是全项目唯一会点「发送」的地方。19 条文案用例（规则从 .kt 读）+ 40 多条接缝：
# 出厂默认关、点前确认输入框有字、条数/时长双闸、同会话只回一条、没未读才切平台、
# 停止一定停得住。任何一条失效，最坏的结果是半夜给一堆人发消息。
if command -v python >/dev/null 2>&1; then
    python tools/verify_demo_loop.py || fail=1
else
    say "  （没有 python，跳过）"
fi

say "== 37. 沙盒假平台的接缝 =="
# 沙盒的全部价值是「它的节点结构，主 App 真能按 profiles.json 读出来」。
# 这件事编译期验不到，坏掉的症状却全一样：读不到消息 / 找不到发送按钮 / 原地不动。
# 而且 mockplatform/ 在 app/src 之外，上面所有检查都不扫它。
if command -v python >/dev/null 2>&1; then
    python tools/verify_mock_platform.py || fail=1
else
    say "  （没有 python，跳过）"
fi

say "== 38. 本机联调脚本的接缝 =="
# 这套东西全在 CI 之外：脚本不进包、模拟器不在仓库、debug 清单只有本地构建才用。
# 坏了 CI 全绿，症状却都指向别处（command not found / 签名失败 / 无障碍开关是灰的）。
if command -v python >/dev/null 2>&1; then
    python tools/verify_local_dev.py || fail=1
else
    say "  （没有 python，跳过）"
fi

say "== 39. dump → 场景的转换器 =="
# 这条链的输出会直接变成假平台的界面和 id 资源。坏掉不会报错，只会：
# 生成一份空场景 / 把系统 id 当成本 App 的 id / 重复声明已有 id（编译失败）/
# 命中报告用错了匹配规则（看起来全命中，其实规则已经和 Selector.kt 不一致）。
if command -v python >/dev/null 2>&1; then
    python tools/mock_from_dump.py --selfcheck || fail=1
else
    say "  （没有 python，跳过）"
fi

say "== 40. 平台代发招呼（来自缘分小助手）=="
# 这条不读出来 = 新会话永远读空（2026-12-05 复发）。
# 但它跟 exclude / 系统提示词表是同一批文本，改一处忘一处，症状全一样：
# 界面只有「没读到消息」，而屏幕上明明挂着头像写着「来自缘分小助手」。
if command -v python >/dev/null 2>&1; then
    python tools/verify_assistant_greeting.py || fail=1
else
    say "  （没有 python，跳过）"
fi

echo
say "== 41. 边界词的否定语境 =="
# 对方说「自己自愿的，没法报警」被他自己的经历带出「报警」两个字，
# 老判据 contains 就整条转人工（2026-12-05 真机）。这条判据改错不会报错，
# 只会让"明明能接的话"无声地变成「这条不参与」。
if command -v python >/dev/null 2>&1; then
    python tools/verify_boundary_negation.py || fail=1
else
    say "  （没有 python，跳过）"
fi

echo
say "== 42. 演示三道闸门（挂起 / 列表页 / 换会话）=="
# 2026-12-05 真机：「能填入但不发送、直接退出会话、还有未读却说没未读了」。
# 三条都是接线错误，编译能过、运行时也不报错，只有查顺序和完整条件才抓得到。
if command -v python >/dev/null 2>&1; then
    python tools/verify_demo_guards.py || fail=1
else
    say "  （没有 python，跳过）"
fi

echo
say "== 43. 演示点发送的落点（自绘发送键）=="
# 2026-12-06 真机：面板写「已点发送」，输入框里那句还在，什么都没发出去。
# 位置错一个像素都表现成"点了等于没点"，没有报错、没有日志 ——
# 只能拿真机 dump 复刻落点，再查 Kotlin 里的基准和顺序。
if command -v python >/dev/null 2>&1; then
    python tools/verify_send_anchor.py || fail=1
else
    say "  （没有 python，跳过）"
fi

echo
say "== 44. 语义接地（对方问的事，回复答没答上）=="
# 2026-12-06 真机：「对方问天气，回答的是吃饭了」。编译能过、日志全是正常 token 数，
# 任何静态检查都抓不到 —— 它只是答了句废话。只能拿真实会出现的句子跑一遍判定，
# 而且「该拦下」和「该放行」同等重要：误伤一条好回复比漏判一条差回复更贵。
if command -v python >/dev/null 2>&1; then
    python tools/verify_grounding.py || fail=1
else
    say "  （没有 python，跳过）"
fi

echo
say "== 45. 聊久了会不会忘（上下文窗口 / 事实回收）=="
# 2026-12-07 用户：「和 A 聊到 20 轮左右会忘记之前说过的事实」。
# 这类问题编译能过、每句回复单看都没毛病 —— 只有把 40 条消息按 buildUser
# 的规则切一遍，才知道第 1 条还在不在模型眼前。忘记事实是"像不像人"里
# 唯一能用条数量化的部分，所以拿它当判据。
if command -v python >/dev/null 2>&1; then
    python tools/verify_recall.py || fail=1
else
    say "  （没有 python，跳过）"
fi

echo
say "== 46. 语料收割脚本本身（mine_corpus）=="
# 这个脚本每天被跑，却没人看它的源码 —— 它坏了的表现不是报错，
# 是把不该进人设的话悄悄写进去（56 字的长段、平台的刷单提示、测试员的口吻）。
# 所以判据必须写进自检，而不是等人肉发现"最近回复怎么变长了"。
if command -v python >/dev/null 2>&1; then
    python tools/mine_corpus.py --selfcheck >/dev/null || {
        python tools/mine_corpus.py --selfcheck
        fail=1
    }
    say "  ✓ 打分/解析/去重用例通过"
else
    say "  （没有 python，跳过）"
fi

echo
say "== 47. 草稿被平台清空之后：重放同一句，不许重新生成 =="
# 2026-12-07 真机：回复填进去，平台 200~300ms 内把输入框清空（内容落到剪贴板）。
# 输入法的 250ms 回读发现了，但**没告诉服务** —— 服务以为写好了，对着空框点发送，
# 等 5~6 秒发现没上屏，跳过会话、重新生成一条新话术（用户：「最后重复生成了一次」）。
# 这条链断在任何一处都不会报错：日志全绿、平台不弹窗，只有"同一句话说了两遍"。
if command -v python >/dev/null 2>&1; then
    python tools/verify_ime_clear_replay.py || fail=1
else
    say "  （没有 python，跳过）"
fi

echo
say "== 48. 演示的冷却自启动（箭头不在时别结束，等它回来） =="
# 2026-12-07 用户：没有下一个会话、三次重试用完之后箭头重新出现，演示已经结束，没人去点。
# 三次重试只覆盖约 4 秒，而"对面几分钟后才回"是常态。现在改成冷却待命：
# 定时退避 + 界面事件里一看到箭头就接上，且不消耗时长预算。
if command -v python >/dev/null 2>&1; then
    python tools/verify_demo_cool.py || fail=1
else
    say "  （没有 python，跳过）"
fi

echo
say "== 49. 草稿被连着清空之后不许卡死（框里有字就发出去） =="
# 2026-12-07 21:55 真机：连着两次「平台清空了输入框」之后，输入框里躺着一整句、
# 发送键亮着，程序一动不动（用户：「无论输入框有没有内容，都会一直卡在这里，不点发送」）。
# 根因是重放预算烧完的出口全是 return false → 停场/跳过，没人再看一眼输入框。
# 这一条把「框里有字就发」收成一个函数，并锁住四个出口 + 心跳兜底 + 状态清理。
if command -v python >/dev/null 2>&1; then
    python tools/verify_demo_recover.py || fail=1
else
    say "  （没有 python，跳过）"
fi

echo
say "== 50. 草稿进了剪贴板之后：手动粘贴也要能发出去 =="
# 2026-12-08 真机：连着两次「平台清空了输入框」之后面板再没有新的一行，用户已经把草稿
# 手动粘进输入框（框里一整句、发送键亮着），程序却不点发送。根因两个：
#   ① 重放预算烧完就「跳过这一条」= 走人，之后谁都不认这句；
#   ② 心跳的「已救过一次」标记是**先置位再试探**，试探那一下框还是空的，标记就烧掉了。
# 现在：留不住 → 停在这一页等手动粘贴（90 秒，每 3 秒看一眼），粘进来就点发送；
# 心跳只在真接手之后才记；再加一道「三个定时器全空 + 45 秒没动作 → 自己接上」的网。
if command -v python >/dev/null 2>&1; then
    python tools/verify_demo_paste_wait.py || fail=1
else
    say "  （没有 python，跳过）"
fi

echo
say "== 51. 平台配置的完整性（新平台接进来别只写一半） =="
# 接平台最隐蔽的失效不是选择器写错（跑一次 verify_dump_profile 就露馅），而是**少写一组**：
# 读消息的配了、箭头入口没配；或者 NodeQuery 的白名单里加了包名，profiles.json 忘了登记。
# 两种都不报错、不崩、界面看不出，只在真机上表现成「不知道往哪走」或「表情消息全丢」。
if command -v python >/dev/null 2>&1; then
    python tools/verify_platform_profiles.py || fail=1
else
    say "  （没有 python，跳过）"
fi

echo
say "== 52. 演示启动时不许把目标 App 重置回首页 =="
# RESET_TASK_IF_NEEDED 会把任务重置到根 Activity（消息列表）。用户在聊天页点演示
# 就被踢回列表，列表上读不到未读角标的设备当场停下 —— 之后字照样填进框里，
# 但桌面日志里没有「已点发送」，看起来就是「能填、不能发」。
if command -v python >/dev/null 2>&1; then
    python tools/verify_demo_front.py || fail=1
else
    say "  （没有 python，跳过）"
fi

echo
say "== 53. 设备心跳最小闭环（/v1/beat → 落盘 → 面板） =="
# M0：先把「手机能发出去、relay 能落盘、面板能读到」这条线走通，再往里填现场。
# 最容易假绿的三处：短号只在 /v1/beat 里发（旧包显示 #00）、心跳无条件覆盖字段
# （一条精简心跳抹掉机型）、saveStore 不建目录（nextNo 不落盘 → 重启后短号重发）。
if command -v python >/dev/null 2>&1; then
    python tools/verify_diag_beat.py || fail=1
else
    say "  （没有 python，跳过）"
fi

echo
say "== 54. 读屏服务重新绑定（「已授权，未连接」能不能自己回来） =="
# onUnbind 默认返回 false = 拒绝重新绑定，系统以后不再连，而开关还在白名单里 ——
# 首页就永久停在「已授权，未连接」，刷新多少次都不会变；onRebind 不接管则服务
# 活着但什么都没接回去（能生成、不自动、日志不红）。这两处比界面文案重要得多。
if command -v python >/dev/null 2>&1; then
    python tools/verify_service_rebind.py || fail=1
else
    say "  （没有 python，跳过）"
fi

echo
say "== 55. 总后台面板三色（失联不能从列表里消失） =="
# 面板是推送后唯一能看下游状况的地方。两条最容易改成"看起来更合理"的错：
# 失联设备被 filter 掉（你会以为它没装）、非演示设备按 idleSec 判黄（安静的机器全黄，
# 真坏的那台被淹没）。行为侧在 relay/selftest.js【11】【12】【13】。
if command -v python >/dev/null 2>&1; then
    python tools/verify_admin_panel.py || fail=1
else
    say "  （没有 python，跳过）"
fi

echo
say "== 56. 现场包：面板要能说出「这台坏在哪」 =="
# 心跳只说"活不活"，说不出"坏在哪"。这一条守的是它的几个反面：
# curInc 不认显式 null（红色永不消失）、崩溃处理器吞异常（进程假死）、
# 先上传再落盘（为了汇报错误丢掉现场）。行为侧在 relay/selftest.js【15】【16】【17】。
if command -v python >/dev/null 2>&1; then
    python tools/verify_incident.py || fail=1
else
    say "  （没有 python，跳过）"
fi

echo
say "== 57. 演示：「框里有没有字」只能有一份判据 =="
# 720x1600 那台发完一条就不点下一个未读。真因不是「点不中发送键」，是
# **这台空框时 inputRowTail 也恒回 SEND**（窄屏右边留 160px = 22.2%，
# 比 1080 有字时的 18.6% 还大）→ 乘以"读不到输入框内容"（这类平台全树 0 个
# 可编辑节点）→ 每轮都判「框里还留着没发出去的那句」→ 走 demoSkipDraft 返回，
# 永远到不了「点下一个未读」。修法不是调比例（任何单值都会把另一台判反），
# 而是加第二个证人：读不到内容时只认我们自己的账。
if command -v python >/dev/null 2>&1; then
    python tools/verify_demo_boxtext.py || fail=1
else
    say "  （没有 python，跳过）"
fi

echo
say "== 58. 演示：停在列表页、读不到红点时要能自己进去 =="
# 720x1600 那台不支持小窗，切来切去会把平台顶回列表页；而它的未读红点
# **不进无障碍树**（列表行 cl_content 命中，tv_unread_count 一个都没有），
# 于是 listUnreadRow 恒 null → 报「列表页上没有可识别的未读角标」直接停。
# 用户看到的是「只发了一条，而且中间只有一行日志、过了 7 秒以上」——
# 那 7 秒是跨会话主间隔（4~10 秒随机），不是卡住。
# 修法：红点找不到时退一步按「最上面一行」进去，两道上限防「点开→不用回→
# 又回列表→再点同一行」的空转。
if command -v python >/dev/null 2>&1; then
    python tools/verify_list_fallback.py || fail=1
else
    say "  （没有 python，跳过）"
fi

echo
say "== 59. 卡住时把前因留住：日志落盘 + 窗口轨迹 =="
# 2026-12-11 用户截图只能证明「它现在在桌面」：界面上四格被
# 「看不到目标界面 / 正在切到目标应用」刷满，内存环 30 条也早被刷穿，
# 「谁把它顶到桌面的」「顶之前最后在干什么」一条都不剩 —— 取证缺失，
# 不是功能缺失。修法：logAuto 每行落盘 + 记**非目标平台**的窗口切换
# （桌面 / 输入法 / 系统弹窗），停止时把轨迹写进文案和现场包。
if command -v python >/dev/null 2>&1; then
    python tools/verify_runlog_trace.py || fail=1
else
    say "  （没有 python，跳过）"
fi

echo
say "== 60. 前台自己看，不等事件：轮询 + 事件流体检 + 切换回看 =="
# 59 步把窗口轨迹落了盘，可 720 那台的截图还是读不出结论：轨迹最新一条
# 停在 21:05:21，结论写在 21:05:51，中间一条窗口事件都没有 —— 事件层对
# 「什么也没发生的那 30 秒」是瞎的。修法：演示/连点期间每 1.5 秒自己读一次
# 前台（变化就进轨迹）、连续 4.5 秒零事件判断流、tick 迟到记一行（带 screen）、
# 自己的 startActivity 动作也进轨迹、切完 0.8 秒回看「到底切过去没有」。
if command -v python >/dev/null 2>&1; then
    python tools/verify_fg_watch.py || fail=1
else
    say "  （没有 python，跳过）"
fi

echo
say "== 61. 多发开场白 = 五格，但填几条发几条 =="
# 3 → 5 是最容易只改一半的一类：加了两格输入框却没加存储 key（填了静默消失）、
# 加了存储却按固定 3 条切片（后两条永远发不出去）、或者反过来把空格子也塞进队列
# （往对话框里推空白）。三种都不报错。判据：槽位数只有 GREETING_MULTI_SLOTS 一份，
# 实发条数由 multiFilled 滤空行得出。
if command -v python >/dev/null 2>&1; then
    python tools/verify_greeting_slots.py || fail=1
else
    say "  （没有 python，跳过）"
fi

echo
say "== 62. 爱聊系统灰框：它占位，不是它该被读 =="
# 真机 dump（dumps/爱聊对话dump.txt）里 #system_info 是居中灰条，不匹配任何气泡 id，
# 却**占一条消息的高度** —— 连着两三条就把真实消息顶出视口，读消息直接读空。
# 旧链路只有一句「选择器一个都没命中」，看着像配置坏了。
# 这一条守四道接缝：配置登记、解析、上滑救援不再只给手动、救援只认真人说的话。
if command -v python >/dev/null 2>&1; then
    python tools/verify_ailiao_notice.py || fail=1
else
    say "  （没有 python，跳过）"
fi

echo
say "== 63. 发送键写着「发送」就直接点它（新机型 1080x2280 点了不发） =="
# sendEdgeTap 的平台原来一律跳过文案判据，只走几何：粘贴、同一行、贴着右缘。
# 几何是某一张 dump 量出来的关系，换机型/ROM 就在按钮边沿上飘 —— 2026-12-12 那台
# 粉色键上明明写着「发送」，公式点在边上，日志一路绿、框里那句一动不动。
# 这一条守四道接缝：新判据必须自己带「必须有输入框」的闸（否则退回右下角点成
# 「下一个未读」）、同一行 + 在右边（否则点中气泡里那句「发送一下试试」）、
# 只做加法不替代几何、失败三处都要留现场（屏幕/输入框/右侧键/文案发键）。
if command -v python >/dev/null 2>&1; then
    python tools/verify_send_text_button.py || fail=1
else
    say "  （没有 python，跳过）"
fi

echo
say "== 64. 人设模板 V2 扩展字段 / 轻量关系分寸 / 上下文扩容 =="
if command -v python >/dev/null 2>&1; then
    python tools/verify_persona_v2.py || fail=1
else
    say "  （没有 python，跳过）"
fi

echo
say "== 65. 44 秒静默：是代码卡住，还是进程被系统限速 =="
# 真机（OPPO R15 / ColorOS 7.1）面板只剩四行：已点发送（979,1802）→ 3 秒后确认 →
# 对方插话 → 然后 44 秒一行都没有。发送本身是好的，问题在那 44 秒 ——
# 而它有两种成因、处理方式相反：逻辑卡住（改代码）／进程被限速（改代码没用）。
# 区分只有一个数：心跳固定 15 秒跳一次，这次跳了 44 秒 → postDelayed 被拖住了。
# 这一条守四道接缝：lastBeatAt 是独立的数、算完要更新、按场清零、
# 以及「完整日志得有导出入口」（面板只画 4 行，用户截的永远是最后 4 行）。
if command -v python >/dev/null 2>&1; then
    python tools/verify_beat_and_export.py || fail=1
else
    say "  （没有 python，跳过）"
fi

echo
say "== 66. 回复别跟平台的运营话聊天 / 同一个会话别连发好几条 =="
# 2026-12-12 真机（OPPO R15）：我方气泡是「在呢，缘分小助手是给你派对象的那种吗」——
# 模型在跟平台的运营话聊天。同一天还有「这种回复一次性重复很多条发在同一会话」。
# 两条根因：平台的名字原样进了上下文；「这个会话已回过一条」的账在验证之前就清了。
if command -v python >/dev/null 2>&1; then
    python tools/verify_platform_noise.py || fail=1
else
    say "  （没有 python，跳过）"
fi

echo
say "== 67. 爱聊灰框：读到消息却没有对方的话，也要翻页找人 =="
# 2026-12-12 第三次复发。前两次都只修了「一条都没读到」：
# 可灰框最常见的形态是「视口里我方 2 条 + 灰框 2 条」，messages 非空、
# 也不全是代发招呼 → 老条件一次都不翻 → 「对方还没回」→ 演示把会话当已处理切走。
# 判据要同时管住：滚到底读进卡堆要回退、判据只认真人话、
# 页数够（一屏装不下那堆卡）、每页重取根节点、两个调用方共用一份实现、失败要有现场。
if command -v python >/dev/null 2>&1; then
    python tools/verify_read_rescue.py || fail=1
else
    say "  （没有 python，跳过）"
fi

echo
say "== 68. 「30 秒没有任何动作」这句告警，自己在结束静默 =="
# 2026-12-12 20:24 新设备：面板四条全是同一句告警，读数 30/35/30/37 秒来回晃，
# 心跳间隔正常（15/16 秒），却一条「重新接上」都没有。
# 原因：logAuto 每次都会 lastLogAt = now，而静默计时用的就是 now - lastLogAt ——
# 告警写一次、计时归零一次；阈值 30 秒告警 / 45 秒兜底，兜底永远轮不到。
# 判据守：独立计时、有事在等就归零、告警状态可查证、兜底排除该排除的、
# 接上前先销 autoRunning 与 demoPendingSend 两笔账、按场清零、落盘分得开两种静默。
if command -v python >/dev/null 2>&1; then
    python tools/verify_demo_quiet.py || fail=1
else
    say "  （没有 python，跳过）"
fi

echo
say "== 69. 治敷衍与高聊欲防线：收紧极短轮 / 软钩子 / 纯敷衍拦截 / 字数放宽 =="
if command -v python >/dev/null 2>&1; then
    python tools/verify_anti_perfunctory.py || fail=1
else
    say "  （没有 python，跳过）"
fi

echo
say "== 70. 发送键被自己的键盘挡住：落点压在面板上就不点，改走编辑器动作 =="
# 2026-12-13 10:39 720 那台：能填字（commitText 走 InputConnection，不碰屏幕），
# 点发送派发成功（dispatchGesture 返回 true 只说明手势进了系统），平台一条没收到 —— 三次。
# 输入法自己也是窗口，落点落在键盘上时触摸先到输入法。
# 判据守：报得出面板顶 y、遮挡时不点、改走编辑器动作、动作按输入框声明的来（SEND/GO/DONE，
# 多行不碰）、原样发回去、每行「点发送」带面板顶 y。
if command -v python >/dev/null 2>&1; then
    python tools/verify_keyboard_cover.py || fail=1
else
    say "  （没有 python，跳过）"
fi

echo
say "== 71. 上下文 1 条：我们自己展开的输入法面板把消息区压成一条 =="
# 2026-12-13：生成一条要「换一句」，面板写着「上下文 1 条」，换出来是破冰话，
# 之后「换一句 / 生成下一条 / 破冰」三个入口全都一样。
# 面板展开占半屏 → 聊天页 resize → 消息区只剩一两条 → readMessages 只读到 1 条。
# 翻页救援救不了：那道闸的触发条件是"没有对方的话"，这里读到的恰是对方的话。
# 判据守：临时折叠不动用户偏好、只在 ≤1 条时才收、收完等布局重读并比较条数、
# 收起重读没变多就写现场、还原收口在 finish 且先还原再回调、主线程直接重建。
if command -v python >/dev/null 2>&1; then
    python tools/verify_ime_collapse.py || fail=1
else
    say "  （没有 python，跳过）"
fi

echo
say "== 72. 分条交出去之后没人接手：队列一清，整场就停 =="
# 2026-12-13 新设备（dev.185）：面板每 30 秒刷一行「没有任何动作」，
# 用户原话「跑到一些回复就会停下卡住」「打招呼三条没发完、对方回了也会卡住」。
# 演示的发条是 batchStep，每一步都要把下一拍交给某个人；分条轮询的四个出口
# 却是裸 return —— 那一刻三个定时器全空，谁都不会再来叫主循环。
# 判据守：四个出口都走 demoHandBack（一个收口）、对方插话那条出口也交回、
# demoHandBack 不抢别人正在做的（排着的/待确认/生成中/冷却/等粘贴/只排一个）、
# 心跳把分条轮询算成「排着」、演示里「刚确认发出」的第一拍是 1.4 秒、按场清零。
if command -v python >/dev/null 2>&1; then
    python tools/verify_segment_handback.py || fail=1
else
    say "  （没有 python，跳过）"
fi

echo
say "== 73. 应用内更新：让设备自己去中转拿新版本 =="
# 发版一直是「push → CI 出包 → 电脑上下载 → 一台台 adb 装」。换到第三台设备之后，
# 最贵的不是写代码，是把包送到那台手机上。
# 判据守：更新地址从上报口推（不新增手填项）、下载先写 .part 再校验三样、
# 安装走 content:// 一次性授权、provider 只递 update/ 下的 .apk、
# 自动点「安装」三层闸且白名单没有「取消」、这道分支排在 isTarget 之前、
# 中转的缓存键含 update.json 的戳、CI 的 update.json 与 APK 一起进 artifact、
# 自动检查只查不下且排在 attached 闸之前。
if command -v python >/dev/null 2>&1; then
    python tools/verify_app_update.py || fail=1
else
    say "  （没有 python，跳过）"
fi

echo
say "== 74. 本机跑中转：一条能复现的启动路径 =="
# README 里的起法是 bash 的 `KEY=value node relay.js`，这台机器是 PS 5.1 ——
# 那行会让环境变量一个都不生效，relay 起来却每个请求 500，看着像"上游 Key 失效"。
# 判据守：启动脚本纯 ASCII + 全 CRLF（LF 的 .env 会被 for /f 吞掉第一行数据，
# 实测 UPSTREAM_KEY 整行消失）、Key 只从 relay.env 来、缺变量用 if not defined、
# 缺配置不起服务、退出码留住、模板同样 CRLF 且键名与 relay.js 读的一致、
# relay.env 被忽略而模板入库。
if command -v python >/dev/null 2>&1; then
    python tools/verify_relay_launcher.py || fail=1
else
    say "  （没有 python，跳过）"
fi

echo
say "== 75. 下游要被后台看见：上报令牌形状 + 一键开局 =="
# 2026-12-13 现场：上报地址填对了，本机编号一直「还没上报成功过」。真因是开发版
# 上报发裸 deviceId，而中转是 AUTH_MODE=pinned（只认「点后面 = SHARED_KEY」），
# 一律 401 —— 而文案只说「令牌不对」。判据守：只有一个取值点、三处共用、
# 形状判断有 16 位门槛（第三方 `sk-x.y` 不许被当成令牌）、回退项不是真 Key。
# 另半：面板自动打开必须发生在 listen 回调里（启动前开 = ERR_CONNECTION_REFUSED），
# 端口被占要给人话，VS Code 的 build 默认任务要指向启动脚本。
if command -v python >/dev/null 2>&1; then
    python tools/verify_device_token_and_panel.py || fail=1
else
    say "  （没有 python，跳过）"
fi

say "== 77. 「末条是我方」只有到底了才算数（不然还能回的会话被跳过）=="
# 2026-12-13 新设备：切进会话后程序上滑找过对方的话（或平台自己停在半路），
# 往下滑**没到底**就停住 —— 读到的最新一条是我方那条，它下面新到的平台代发招呼
# 没进视口，于是被判成「最后一句是我方说的 / 已经回过」，会话被跳过。
# 三个点少一个就复发：破 2 秒节流（上滑刚刷新过它，不清这次根本不滚）、
# keepTail 不回退（到底后只剩招呼时 readMessages 会退回上滑那屏）、两处都接
# （演示走 batchStep、手动走 runOnce）。判据只看代码行、不看注释。
if command -v python >/dev/null 2>&1; then
    python tools/verify_bottom_guard.py || fail=1
else
    say "  （没有 python，跳过）"
fi

say "== 76. 分发版内置地址与令牌（装完就能跑，但包里看不见）=="
# 2026-12-13: 下游「覆盖新包之后还要手填地址和 key」等于每次升级都要重新教一遍。
# 内置一份，但**不能明文**：assets 里写明文等于把「一个能直接 curl 的地址 + 一枚能用的
# 凭据」印在包上，strings 一扫就走。判据守：资产里只有 blob；blob 用 DistBlob 的算法
# 能解出三项；缺项必须退回开发版（否则界面隐藏 + 连不上 = 用户卡死）；更新包的根路径
# 必须拼主机（拼父目录 = /v1/v1/update/apk，直连 404）；CI 每次 main 都发 latest 且带
# update.json；VS Code 的默认任务真的执行 start-all.bat。
if command -v python >/dev/null 2>&1; then
    python tools/verify_dist_embed.py || fail=1
else
    say "  （没有 python，跳过）"
fi

say "== 78. 固定回复库（不调模型）=="
# 2026-12-14: BOSS 上「打招呼 → 固定话术引到微信」，全程不花 token。
# 这个功能坏起来**不崩、不报错**，只是静默退回模型 —— 界面上两句长得一样，
# 只有 token 账单和内容风格能分辨。判据守六处一错就静默的接缝：
# 三个键各是各的 / 引擎里排在模型之前 / 两半条件都在（开关 + 库非空）/
# 游标不串台 / 开关默认关 / 设置页真的写回 / 摘要三态。
if command -v python >/dev/null 2>&1; then
    python tools/verify_fixed_reply.py || fail=1
else
    say "  （没有 python，跳过）"
fi

say "== 79. BOSS 搜索并打招呼（预置关键词 → 搜索 → 逐个岗位立即沟通）=="
# 2026-12-15: BOSS 组新增「搜索并打招呼」。错法都不崩：默认开就会自己点立即沟通 / 单参
# feature 会跑到别的平台 / 不排消息页搜索框会把关键词写进聊天搜索 / 半截卡片会点到举报 /
# 不回读当写进去了 / 不落盘去重会重复打招呼 / 排程不登记 demoRestTask 停不掉。
if command -v python >/dev/null 2>&1; then
    python tools/verify_boss_search.py || fail=1
else
    say "  （没有 python，跳过）"
fi

say "== 80. 出包后拉 APK：API 限流时要自己绕过去 =="
# 2026-12-14 实测：匿名额度一小时就耗光，403 之后 release 明明是好的。
# 这条路径坏了不崩 —— 只是每次都教人去建 token，人就不再跑它，包停在上一个版本。
if command -v python >/dev/null 2>&1; then
    python tools/verify_fetch_apk.py || fail=1
else
    say "  （没有 python，跳过）"
fi

say "== 81. BOSS 限制模型调用 + 「全开」不再关掉已开项 =="
# 2026-12-15: BOSS 里模型的输出是陪聊风格，不适合招聘场景 —— 新增「限制模型调用」
#（BOSS 组、默认开）：开着时引擎在固定话术之后、建 client / client.chat 之前硬拦，
# 只返回固定话术；固定话术没命中就 Blocked 不回，绝不退回模型。开关按平台走 featureOn；
# 关掉之后才允许调模型。另修「全开」预设：actsForYou 项保持当前值，不再把用户特意
# 打开的演示 / 搜索并打招呼 / 换微信一键关掉（高亮也改走 presetMatches）。
if command -v python >/dev/null 2>&1; then
    python tools/verify_boss_no_model.py || fail=1
else
    say "  （没有 python，跳过）"
fi

say "== 82. Android 11+ 包可见性：目标应用必须看得见 =="
# 2026-12-15 真机：填了 com.hpbr.bosszhipin、BOSS 也装了，点「打开目标应用」说没有软件
# 可以打开，演示自检说「填的 1 个包名一个都没装」。AndroidManifest 的 <queries> 漏了
# BOSS（以及欢友 / 伊对 / 觅友）—— 不声明时 getLaunchIntentForPackage / getPackageInfo
# 对不可见包恒返回 null，不崩不报错，只是表现得像没装。判据守：profiles.json 每个平台
# 都必须显式声明，且 <queries> 还要有 MAIN + LAUNCHER 兜底（手填的非 profiles 包名）。
if command -v python >/dev/null 2>&1; then
    python tools/verify_manifest_queries.py || fail=1
else
    say "  （没有 python，跳过）"
fi

say "== 83. 版本号单一真相（防 -25 降级安装）=="
# 2026-12-16 真机事故：本地 build 不注入版本，APK 恒为 code=100，
# 而 update.json 被手改成 211+。手机装上 211 后再装本地包 → 降级 -25。
# 判据守：version.json 是唯一真相、进位规则正确、build 真注入、update.json 同源。
if command -v python >/dev/null 2>&1; then
    python tools/verify_app_version.py || fail=1
else
    say "  （没有 python，跳过）"
fi

say "== 84. 地址发现：cpolar 随机域名再变时旧包能自己恢复 =="
# 2026-12-17：cpolar 免费随机域名重新分配后，旧包内置的 relayUrl 变成死域名，
# 心跳/更新全 404 只能逐台重装。加了 bootstrap 引导（GitHub 仓库固定地址）：
# 失败时拉新地址并缓存，模型/心跳/更新三处统一走 activeRelayUrl。
if command -v python >/dev/null 2>&1; then
    python tools/verify_address_discovery.py || fail=1
else
    say "  （没有 python，跳过）"
fi

say "== 86. 演示预检指路：缺哪一步直接说去哪点哪个开关 =="
# 2026-12-17 真机：插件页点「全开」后 58 报「没有一个平台能自动读会话（缺 message 选择器）」、
# BOSS 报「发送键定位不了：BOSS直聘 既没配 send…」—— 两项都是 actsForYou，「全开」故意不打开，
# 而两组没开时设置页连搜索关键词都不显示。预检改成逐平台说清缺的那一步（插件页整套开关 / 关键词空）。
if command -v python >/dev/null 2>&1; then
    python tools/verify_demo_preflight.py || fail=1
else
    say "  （没有 python，跳过）"
fi

say "== 87. 打招呼模式（他趣/觅友只出一句开场白，本地去重，不自动发送）=="
# 2026-12-18：读不到聊天记录的平台只做「打招呼」——面板换成「打招呼」按钮，
# 不等上下文、只出一条（不走多发、不点发送），GreetedStore 记去重（有昵称 3 天 / 无昵称 6 秒）。
if command -v python >/dev/null 2>&1; then
    python tools/verify_greet_only.py || fail=1
else
    say "  （没有 python，跳过）"
fi

say "== 88. 模拟打字：一句话分几段写进输入框，演示等打完再发 =="
# 2026-12-19：输入法 commit() 切成 1~3 字小段逐段 commitText（90~260ms 随机、
# 标点后多停），Feature.TYPING_SIM 默认开；读不到树的平台断句段不再拼出换行。
if command -v python >/dev/null 2>&1; then
    python tools/verify_typing_sim.py || fail=1
else
    say "  （没有 python，跳过）"
fi

say "== 89. 剪贴板兜底去垃圾（觅友/他趣读不到树：包名/应用名/代码串不进上下文）=="
# 2026-12-19：觅友 dump 仍只有 1 个空 View（消息气泡自绘），剪贴板里的
# com.jiaoliuqu.fengyue 被当成对方原话 → 模型回「这啥，应用名啊？」。
if command -v python >/dev/null 2>&1; then
    python tools/verify_clipboard_junk.py || fail=1
else
    say "  （没有 python，跳过）"
fi

say "== 90. Soul 空会话主动打招呼 + 回列表/下一位（半自动盲点会话行、不发送）=="
# 2026-12-19：Soul 消息列表行是空壳（无昵称/红点不可读），只能手动进会话。
# 空会话页 proactiveGreet → 面板「打招呼」；chatBack+convList + ListHopper →
# 面板「回列表 / 下一位」，一次一键、不自动轮转、不挑未读、不发送。
if command -v python >/dev/null 2>&1; then
    python tools/verify_soul_hop.py || fail=1
else
    say "  （没有 python，跳过）"
fi

say "== 91. BOSS / 58 每日 50 个招呼硬上限（9:00 刷新）+ 两个包名都填自动互切 =="
# 2026-12-19：无论怎么设置，BOSS「立即沟通」/58「申请职位」当天满 50 → 禁止再跑
# 全自动/半自动；隔天 9:00 刷新；目标应用同时填两个包名 → 跑完一个自动切另一个。
if command -v python >/dev/null 2>&1; then
    python tools/verify_greet_quota.py || fail=1
else
    say "  （没有 python，跳过）"
fi

say "== 92. Soul 主页点「私聊」进聊天 + 自动填打招呼草稿（不盲点广场/不发送）=="
# 2026-12-19：广场页推荐流 dump 无可读节点，不自动挑人；对方主页点 App 的「私聊」，
# 等聊天页出现后按 greetOnly 填一句打招呼草稿（人点发送）。
if command -v python >/dev/null 2>&1; then
    python tools/verify_soul_profile.py || fail=1
else
    say "  （没有 python，跳过）"
fi

say "== 93. Soul 主页无障碍浮签「私聊打招呼」（无输入框时也能点）=="
# 2026-12-19：主页没有输入框，输入法面板不出现 → 用不抢焦点的无障碍浮签；
# 只在配了 profileChat + 前台 + 非聊天页 + 主页有「私聊」按钮时显示，点一次只填草稿不发。
if command -v python >/dev/null 2>&1; then
    python tools/verify_soul_bubble.py || fail=1
else
    say "  （没有 python，跳过）"
fi

say "== 94. Soul 分段输入防重复（占位文案当空框 / 并发守卫 / 幂等 / 树兜底回读）=="
# 2026-12-19：占位文案、连点并发、自绘框读不到字导致清不掉+回读空误重放；
# 逐条锁住 fillOnly/boxState、generateBusy、commit/replaceAll/flushPending/startTyping、clearOwnDraft/readBackWritten。
if command -v python >/dev/null 2>&1; then
    python tools/verify_typing_dedup.py || fail=1
else
    say "  （没有 python，跳过）"
fi

say "== 95. 内置平台自动检测 + 单个/多个运行选择（不用手填包名）=="
# 2026-12-19：profiles.json 已内置全部适配平台，但「目标应用」还要一个个手填包名。
# 现在自动检测本机已装的内置平台（排除沙盒假平台）：设置页勾一个=只跑一个、勾多个=一起跑；
# 首页「打开目标应用」没选时自动检测，只装一个自动选中打开、装了多个弹窗选「运行一个/多个」；
# isTarget 有目标清单时只认清单里的（原来 || configured 让单/多选择失效）。
if command -v python >/dev/null 2>&1; then
    python tools/verify_platform_catalog.py || fail=1
else
    say "  （没有 python，跳过）"
fi

say "== 96. 风控四件套：拟人手势 / 演示节奏与冷却 / 单日硬上限与夜间静默 / 标签中性化 =="
# 2026-12-19 欢友封号复盘后收口：
# ① TextWriter 坐标与时长随机化 + 曲线上滑；② 演示跨会话 35~90s + 长尾停顿 + 接入 PacerGuard 冷却/小时上限 + 欢友字数等待兜底；
# ③ ChatRiskGuard 交友/聊赚单日硬上限（欢友/同城 40，其余 60）+ 00:30-07:30 夜间静默 + 扩充风控告警；
# ④ strings.xml 去除 AutoReply 明牌标签（保留 applicationId 兼容覆盖升级）。
if command -v python >/dev/null 2>&1; then
    python tools/verify_risk_guards.py || fail=1
else
    say "  （没有 python，跳过）"
fi

say "== 97. 陌陌登记进内置平台目录（设置页能勾选 / 清单可见 / 风控档位）=="
# 2026-12-20：用户装了陌陌但「目标应用」列表没有它 —— 之前只归档了 3 份 dump，没写进 profiles.json。
# 现在只登记 dump 核实过的字段（输入框 #message_ed_msgeditor + 占位文案），普通文字气泡未拍到 → readFallback 暂不猜 message；
# 列表行混官方行 → 不配 listItem/nextUnread；加进 ChatRiskGuard.SOCIAL_PKGS（单日 60+夜间静默）；清单 queries 显式声明。
if command -v python >/dev/null 2>&1; then
    python tools/verify_momo_profile.py || fail=1
else
    say "  （没有 python，跳过）"
fi

say "== 98. 真实语料 → 风格指纹（句长/分段/标点/口癖/表情 + 人设样板漂移 + 候选打分）=="
# 2026-12-21：模仿度卡点 —— 用真实聊天记录（素材/ 的 `我：/对方：` 与 App 导出 log）当尺子。
# tools/style_fingerprint.py 抽确定性指纹（六维复用 voice_profile），对照人设 few_shot/dialogues 找漂移；
# 指纹只留统计量与 ≤4 字片段（不留整句），产物在 corpus/fingerprints/（/corpus/ 已 gitignore）。
# 本机没有真实语料时第 5 节自动跳过，前 4 节用合成语料自证解析/统计/打分/重排/隐私。
if command -v python >/dev/null 2>&1; then
    python tools/verify_style_fingerprint.py || fail=1
else
    say "  （没有 python，跳过）"
fi

say "== 99. 真实语料评测集（对方上文→本人真回复 固定题集 + 草稿打分 + 未见/见过拆分）=="
# 2026-12-21：改人设/换模型/加候选重排之前先有固定题集：style_eval.py 从素材切 93 题
# （小陈 49 / 小张 44），题集在 corpus/eval/sets/（含真实原句，/corpus/ 已 gitignore）。
# 题 id 稳定唯一，reply 原句在样板里出现过的标 overlap 单独一组；草稿文件未知/重复 id 直接报错。
# 本机没有真实语料时第 5 节自动跳过，前 4 节用合成语料自证切题/打分/读取/CLI。
if command -v python >/dev/null 2>&1; then
    python tools/verify_style_eval.py || fail=1
else
    say "  （没有 python，跳过）"
fi

say "== 100. 模拟器离线评测夹具（debug 专用入口 + 驱动脚本，不碰 release）=="
# 2026-12-21：93 题要在模拟器上用 App 真 ReplyEngine 跑草稿（不是 Python 复刻提示词）。
# EvalActivity 只在 app/src/debug（release 不编、清单不注册）；评测覆盖放 src/eval/assets，
# 只在 EVAL_BUILD=1 时并入 debug（默认 debug/发布包必须用 main 的内置地址）；驱动脚本不打印/不落盘 Key。
if command -v python >/dev/null 2>&1; then
    python tools/verify_style_eval_emu.py || fail=1
else
    say "  （没有 python，跳过）"
fi

say "== 101. 回复节奏按真实语料收口（人设 rhythm 只能收紧 / 句中句号 / 超长重写 / 口癖密度 / 默认值）=="
# 2026-12-21：首轮 93 题草稿 18.6 字 vs 真实 7.5（达标 20%）、小陈带语气词 62% vs 29%、
# 句中句号、问句偏多 —— 人设新增 rhythm（max_chars/burst_pct/note），生效值 = min(设置页, 人设)；
# adaptiveMaxChars 只收紧不放宽；超长走重写；stripPeriods 去句中句号；样板口癖降回真实密度；
# burstChance 默认 55、askChance 默认 25。真实指纹不在时那几条打印跳过，其余永远会跑。
if command -v python >/dev/null 2>&1; then
    python tools/verify_reply_rhythm.py || fail=1
else
    say "  （没有 python，跳过）"
fi

say "== 102. BOSS 回复检查收口（只点带红点的会话 / 真实手势点开 / 列表翻屏 / 截断职位名）=="
# 2026-12-22 真机截图：「点开后没进到聊天页」→ 直接查完收工，一个回复都没处理。
# ① 旧代码 tapNode(row.node) 走 ACTION_CLICK，BOSS 列表行返回已派发但页面不跳
#    → 改真实手势 clickListRow（行右侧 62%）；还停在列表页时补点一次。
# ② 旧代码把本场打过招呼的所有会话都点开（含对方还没回的）
#    → 只点 row.unread（带红点，对方已回复）且岗位对得上的；没回复的先搁置。
#    BOSS #badge_view 每行恒在、已读是空容器/整行 hidden → 只认可见的非空角标。
# ③ 旧代码只扫当前一屏 → 一屏没红点就往下翻（最多 6 屏，同一屏指纹=到底）。
# ④ 职位名被截成「...」→ 匹配前去掉截断符。
if command -v python >/dev/null 2>&1; then
    python tools/verify_boss_reply.py || fail=1
else
    say "  （没有 python，跳过）"
fi

say "== 103. 说话风格与场景模式（TalkStyle / SceneMode：表 / 配置 / 引擎尾巴 / 面板 / 设置页）=="
# 两个都放 user 末尾（保护 system 前缀缓存）；默认项 hint 为空 = 老行为不变。
# 场景模式（2026-12-22 新增）和说话风格同一套契约：改一处没改另一处在这里红。
if command -v python >/dev/null 2>&1; then
    python tools/verify_talk_style.py || fail=1
else
    say "  （没有 python，跳过）"
fi

say "== 104. BOSS 演示续跑（卡住后重开演示：从上一场进度接着查回复，不重来一轮 30 个招呼）=="
# 2026-12-22 用户需求：卡住后重开演示会重新打一轮 30 个招呼、不回查已打过招呼的消息。
# 落盘账本 BossDemoStore + startDemo 接续恢复 + 关键节点落盘 + 回复匹配认账本 + 已打满放行。
if command -v python >/dev/null 2>&1; then
    python tools/verify_boss_resume.py || fail=1
else
    say "  （没有 python，跳过）"
fi

say "== 105. 输入法顶栏显示运行问题（展开面板左边那格）=="
# 2026-12-22 用户需求：卡住后要在输入法顶栏就能看到原因，不用切回 App 看日志。
if command -v python >/dev/null 2>&1; then
    python tools/verify_ime_problem.py || fail=1
else
    say "  （没有 python，跳过）"
fi

say "== 106. 场景模式 D1（独立页签 / 设置页常驻区 / 页号范围 / 引擎尾巴）=="
# 2026-12-22 D1：场景从「风格」页第 2 行拆成独立页签（回复/场景/风格/话题），
# 设置页提到常驻区，导航加「场景模式」。这份判据盯的就是这次改动的结构接缝。
if command -v python >/dev/null 2>&1; then
    python tools/verify_scene_mode.py || fail=1
else
    say "  （没有 python，跳过）"
fi

say "== 107. 方案稿 P0 安全线（Keystore 加密 / allowBackup / 拒绝启动）=="
# 2026-12-24 拍板后落地的 4 条静态面；行为面在 relay/selftest.js【P0-安全线】。
# 守住：聊天记录必须 Keystore AES-GCM 落盘、allowBackup=false、
# HOST 默认 127.0.0.1 + 非回环且未设 AUTH_MODE/ADMIN_TOKEN 拒绝启动、启动脚本显式 HOST=0.0.0.0。
if command -v python >/dev/null 2>&1; then
    python tools/verify_p0_security_lines.py || fail=1
else
    say "  （没有 python，跳过）"
fi

say "== 108. 方案稿 4.1 读屏适配层 UiSurface（空实现可脱离 Android 跑单测）=="
# 2026-12-25 P1 结构性建议第一项：NodeQuery.kt 一行不动（43 个脚本锚定它的成员名），
# 上面包一层 UiSurface / TreeSurface（原样委托）/ EmptySurface；ReplyRunner 读消息改走 surface.messages。
if command -v python >/dev/null 2>&1; then
    python tools/verify_ui_surface.py || fail=1
else
    say "  （没有 python，跳过）"
fi

say "== 111. 方案稿 4.3 版本指纹 + 安全模式（审稿 P1 #3）=="
# 2026-12-25 审稿 P1 #3 的 4.3：ProfileFingerprint（纯逻辑：配置指纹/运行时指纹/三态闸）
# + ProfileFingerprintStore（Android：PackageManager 版本 + SP 基线）+ ReplyRunner 写侧闸；
# 非 WRITE 时 Fill/Hold 都不写（只生成草稿并说清「只读模式」），WRITE 路径不变。
if command -v python >/dev/null 2>&1; then
    python tools/verify_profile_fingerprint.py || fail=1
else
    say "  （没有 python，跳过）"
fi

say "== 85. 签名指纹唯一（防 CI/本机两把密钥混着发）=="
# 2026-12-17：本机用 D:/android-local/autoreply.p12，CI 用 Secret 里另一把密钥，
# 中转/下载页发本机包，装过 CI 包再覆盖就报「签名不一致/应用未安装」。
# signing.json 钉唯一指纹：local-dev、publish、CI 三处校验，错签直接拒绝。
if command -v python >/dev/null 2>&1; then
    python tools/verify_signing.py || fail=1
else
    say "  （没有 python，跳过）"
fi

echo
echo
if [ $fail -ne 0 ]; then
    say "自检未通过 —— 修掉再 push，否则 CI 会白跑一轮。"
    exit 1
fi
say "自检全部通过。注意：只覆盖「必现失败」「漏 import」「缺构造函数」「重复声明」「记忆接缝」「事实抽取」「平台类 import」「心遇抽取」「selectionArgs 类型」「棘轮词表」「插件注册表」「声音指纹」「风格指纹」「Kotlin 语法陷阱」「网页判据同步」「声音基线」「工坊接线」「凭据与路径」「开场白续发」「素材落位」「引用完整性」「预设档案柜」「工坊字段归属」「提炼 JSON 修复」「助手接线」「引用气泡取正文」「演示闭环」「沙盒接缝」「本机联调脚本」「dump 转场景」「平台代发招呼」「边界词否定语境」「演示三道闸门」「发送落点」「语义接地」「长会话记忆」「语料收割」「清空重放」「演示冷却」「卡死自恢复」「等手动粘贴」「平台配置完整性」「演示前台」「设备心跳闭环」「面板三色」「现场包」「框里有没有字」「列表页兜底进去」「日志落盘与窗口轨迹」「健康度按机型」「前台轮询与事件流体检」「按 code 看影响几台」「每日汇总与邮件预留」「开场白五格」「爱聊系统灰框」「发送键按文案点」「心跳间隔与日志导出」「平台话不进对话」「同一会话不连发」「灰框后翻页找对方的话」「静默计时不被日志清零」「发送落点被自家键盘挡住」「面板展开把消息区压成一条」「分条交出去之后没人接手」「应用内更新」「本机启动中转」「上报令牌形状与一键面板」「分发版内置与一键开局」「末条是我方要到底才算数」「固定回复库」「BOSS 搜索并打招呼」「BOSS 限制模型调用 / 全开保留已开项」「Android 11+ 包可见性」「出包后拉 APK（API 限流兜底）」「版本号单一真相」「地址发现（防随机域名）」「签名指纹唯一」「演示预检指路」「BOSS 查回复只点红点」「说话风格与场景模式」「BOSS 演示续跑」「输入法顶栏运行问题」，其余类型错误仍只能靠 CI。"
