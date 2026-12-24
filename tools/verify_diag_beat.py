#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""M0 最小闭环：手机 → `/v1/beat` → 落盘 → 面板看到一行。

## 为什么先只做这一条

后台整件事（心跳 / 现场包 / 树摘要 / 批次 / 告警）一次写完的话，出问题时
根本分不清是哪一段：是手机没发出去、relay 没收到、没落盘，还是面板读错了目录。
这条链只有四个环节，每一环都能用一条命令验：

    curl 打一次          → 服务端 + 落盘
    手机点「测试上报」    → 网络 + 令牌 + 编码
    浏览器开 /admin      → 读取路径 + 渲染

## 判据（每条都是"改坏了就红"的那种，不是"名字还在"）

1. `/v1/beat` 必须用 `deviceFromToken` 校验 —— 心跳口是唯一能被公网扫到的写入口，
   少了这一步等于谁都能往账本里塞设备。
2. **短号在建档的唯一入口发**（`deviceEntry` 里调 `ensureNo`）。只放在 `/v1/beat`
   里的话，只调模型、还没升级到带心跳那版的旧包会显示成 `#00` —— 那看起来像个
   号码，其实不是，而且和"新设备"分不开。
3. `ensureNo` 必须"有号就直接返回"。每次都重新发的话，同一台设备的号每天变一次，
   「#07 上周是老王」这种事就发生了。
4. 心跳字段只在**这次真的带了值**时更新。无条件覆盖的话，一条精简心跳
   （M3 的安装回执只带 v）会把这台的机型和版本抹成空 —— 面板上变成"未知机型"，
   而它刚刚报过。
5. `saveStore` 必须先建目录。不然写账本 ENOENT（只打一行日志就过去了），
   `nextNo` 不落盘，**重启后短号从 #1 重新发**，"永不复用"当场失效。
6. `stateOf` 要有 `stuck` 那一档：心跳新鲜 + `idleSec` 超阈值 = 活着但不干活。
   只看心跳的话，卡在等输入框的进程每分钟都报，面板全绿。
7. 面板用 `textContent` 写字段，不许 `innerHTML` —— 备注是人填的，别给自己留 XSS。
8. app 侧上报要有 `reportOn` 闸门、请求在子线程、回调回主线程。
9. `Diag` 里**不许出现 `logAuto`**：上报自身的失败写进用户日志的话，断网时
   日志被自己刷爆，真正的原因（用户唯一能看到的那四行）被顶掉。
10. 开发版不许拿 `llmApiKey` 当令牌 —— 那是真的上游 Key，发给自建上报口
    等于把它写进对方日志。
11. `Net.open` 是唯一开连接入口：`LlmClient.openConnection` 必须委托给它。
    两份各写一遍的话，代理配了模型能通、上报不通，两边报错长得一模一样。

## 反向验证（做完才算写完）

    R1 把 `ensureNo(d)` 从 `deviceEntry` 里删掉     → 判据 2 红
    R2 把 `str('model', 40)` 改回 `d.model = String(b.model || '')` → 判据 4 红
    R3 删掉 `ensureNo` 里的"有号就返回"            → 判据 3 红
    R4 删掉 `saveStore` 里的 `ensureDir`           → 判据 5 红
    R5 把 `Thread {` 改成直接调用 `send(...)`       → 判据 8 红

（R1–R5 都实测过，逐条变红；恢复后 53 项全绿。）
"""
import io
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RELAY = os.path.join(ROOT, 'relay', 'relay.js')
DIAG = os.path.join(ROOT, 'app/src/main/java/com/autoreply/app/core/diag/Diag.kt')
CAP = os.path.join(ROOT, 'app/src/main/java/com/autoreply/app/capture/CaptureService.kt')
NET = os.path.join(ROOT, 'app/src/main/java/com/autoreply/app/core/net/Net.kt')
LLM = os.path.join(ROOT, 'app/src/main/java/com/autoreply/app/core/llm/LlmClient.kt')

bad = 0


def ok(msg):
    print('  ✓ ' + msg)


def fail(msg):
    global bad
    bad += 1
    print('  ✗ ' + msg)


def need(cond, msg):
    ok(msg) if cond else fail(msg)


def read(path):
    try:
        return io.open(path, encoding='utf-8').read()
    except Exception as e:
        fail('读不到 %s：%s' % (os.path.basename(path), e))
        return ''


def strip_comments(src):
    """先剥注释/文档字符串，否则"判据读到了注释里的示例代码"会假绿。"""
    src = re.sub(r'/\*.*?\*/', '', src, flags=re.S)
    src = re.sub(r'//[^\n]*', '', src)
    src = re.sub(r'"""[\s\S]*?"""', '', src)
    return src


def body_of(src, signature):
    """取一个函数/方法的函数体（大括号配对），找不到返回空串。"""
    i = src.find(signature)
    if i < 0:
        return ''
    j = src.find('{', i)
    if j < 0:
        return ''
    depth = 0
    for k in range(j, len(src)):
        c = src[k]
        if c == '{':
            depth += 1
        elif c == '}':
            depth -= 1
            if depth == 0:
                return src[j + 1:k]
    return ''


def body_of_fn(src, signature):
    """取函数体，但**跳过签名行里的前几个大括号**。

    为什么不能用 body_of：Kotlin 签名里能出现 `= {}`（默认参数）和 `= { e -> }`
    （lambda 参数）。body_of 从签名后第一个 `{` 开始配对，正好撞上那个空的 `{}`，
    depth 立刻归零 → 返回空字符串 → 判据永远查不到东西，而且**看起来是"没实现"**
    而不是"判据写错了"。取签名所在行的最后一个 `{` 才对。
    """
    i = src.find(signature)
    if i < 0:
        return ''
    eol = src.find('\n', i)
    if eol < 0:
        eol = len(src)
    j = src.rfind('{', i, eol)
    if j < 0:
        return ''
    depth = 0
    for k in range(j, len(src)):
        c = src[k]
        if c == '{':
            depth += 1
        elif c == '}':
            depth -= 1
            if depth == 0:
                return src[j + 1:k]
    return ''


def main():
    relay = strip_comments(read(RELAY))
    diag = strip_comments(read(DIAG))
    net = strip_comments(read(NET))
    llm = strip_comments(read(LLM))
    cap = strip_comments(read(CAP))

    print('\n[1] relay：心跳口本身')
    need("'/v1/beat'" in relay, '/v1/beat 路由存在')
    need("const id = deviceFromToken(bearer(req))" in relay,
         '心跳口用 deviceFromToken 校验（否则公网谁都能往账本塞设备）')

    print('\n[2] relay：短号在建档入口发、且只发一次')
    entry = body_of(relay, 'function deviceEntry(deviceId)')
    need('ensureNo(d)' in entry,
         'deviceEntry 里调 ensureNo（只放在 /v1/beat 里 → 旧包显示 #00）')
    nofn = body_of(relay, 'function ensureNo(d)')
    need(re.search(r'if\s*\(\s*typeof d\.no === \'number\'\s*&&\s*d\.no > 0\s*\)\s*return d\.no', nofn) is not None,
         'ensureNo 有号就直接返回（否则同一台每天换号）')
    need('store.nextNo' in nofn and 'd.no = n' in nofn,
         'ensureNo 从 store.nextNo 递增分配（不复用）')

    print('\n[3] relay：心跳不许抹掉上一轮的字段')
    beat = body_of(relay, "if (p === '/v1/beat'")
    need("str('model', 40)" in beat,
         'model 走"带了才写"的通道')
    need('String(b.model' not in beat,
         '没有 `d.model = String(b.model || \'\')` 这种无条件覆盖')

    print('\n[4] relay：账本必须能落盘')
    # 2026-12-23：saveStore 加了 50ms 节流合并，真正落盘的是 flushStore（先写 .tmp 再
    # rename 原子换）。「先建目录」这条断言改在 flushStore 上查，并顺带要求原子写。
    save = body_of(relay, 'function flushStore()')
    need('ensureDir(path.dirname(DATA))' in save,
         'flushStore 先建目录（否则 nextNo 不落盘 → 重启后短号重发）')
    need("renameSync" in save and ".tmp" in save,
         'flushStore 先写 .tmp 再 rename 原子换（不留半截 JSON）')
    need("saveTimer" in body_of(relay, 'function saveStore('),
         'saveStore 保留节流入口（心跳高频写不每次都整份重写）')

    # 新建档的运行态字段要有初值。没有初值时 `[beat]` 会打出
    # `demo=undefined idle=undefineds` —— 那行字看起来像"设备没把这些传上来"，
    # 实际只是这个键还没被写过。日志是调不通时唯一能看的东西，不能让它说谎。
    ent = body_of(relay, 'function deviceEntry(deviceId)')
    need("typeof d.demo !== 'boolean'" in ent,
         'deviceEntry 给 demo 兜布尔初值（否则日志打出 undefined）')
    need('for (const k of [' in ent and 'sent' in ent,
         'deviceEntry 给计数类字段兜数字初值（sent/fail/upFail/qlen）')
    # idleSec 相反：**它不许兜 0**。0 会被读成「刚刚发过」，而这台可能从没发出过。
    need('d.idleSec = null' in ent,
         'idleSec 没值时为 null（兜 0 会被面板读成「0 秒前刚动过」）')
    need('idleSec' not in ent.split('for (const k of')[1].split(']')[0],
         'idleSec 不在那个数字兜底循环里 —— 否则上面那条形同虚设')

    print('\n[5] relay：五种状态，含"活着但没动"')
    st = body_of(relay, 'function stateOf(d, now)')
    need("return 'never'" in st, "stateOf 有 never（装了没启用）")
    need("return 'lost'" in st and "return 'silent'" in st, 'stateOf 有 lost / silent')
    need("return 'stuck'" in st and 'idleSec' in st,
         "stateOf 有 stuck，且用 idleSec 判（只看心跳会全绿）")

    print('\n[6] relay：面板')
    need('function adminPage()' in relay, 'adminPage 存在')
    need('textContent' in relay and 'innerHTML' not in relay,
         '面板用 textContent 写字段（备注是人填的，innerHTML 等于 XSS）')
    api = body_of(relay, "if (p === '/admin/api/devices'")
    need('adminAllowed(req)' in api, '设备列表要口令')

    print('\n[7] app：Diag 这个类')
    need('fun beatOnce(' in diag, 'beatOnce 存在')
    # 闸门在 beat() 里 —— beatOnce 现在只是转调（设置页按钮和自循环共用同一条链，
    # 各写一遍闸门必然出现「按钮有拦截、心跳没有」）
    bo = body_of_fn(diag, 'fun beat(')
    need('if (!cfg.reportOn)' in bo and 'return' in bo,
         'reportOn 是闸门（关着就直接 return）')
    need('beat(ctx, cfg, null, onDone)' in diag,
         'beatOnce 转调 beat（闸门只写一遍 —— 按钮和心跳共用同一条链）')
    need('Thread {' in diag and 'main.post' in diag,
         '请求在子线程、回调回主线程')
    need('logAuto' not in diag,
         'Diag 里不出现 logAuto（上报失败不许污染用户日志）')
    # 2026-12-13 改判据（意图没变，落点变了）：开发版手填的 Key 本来就是中转令牌
    # （`phone720.<SHARED_KEY>`），一律发裸 deviceId 会让 pinned 模式全 401 ——
    # 现场表现是"地址填对了、编号一直「还没上报成功过」"。现在改成按形状认，
    # 但**真上游 Key 仍然绝不出门**：形状不对（`sk-...`、8787 那套的 key）就回退裸 deviceId。
    need('looksLikeRelayToken' in diag and 'reportToken(cfg)' in diag,
         '开发版只在 Key 是 `<id>.<secret>` 形状时当令牌（真 Key 不外发）')
    need(': cfg.deviceId' in diag.replace('  ', ' ') or 'else cfg.deviceId' in diag,
         '回退项是裸 deviceId（不是 llmApiKey）')

    print('\n[8] app：开连接只有一份')
    need('object Net' in net and 'fun open(url: URL, proxyUrl: String)' in net,
         'Net.open 存在')
    need('Net.open(url, proxyUrl)' in llm,
         'LlmClient.openConnection 委托给 Net.open（否则代理规则两份）')
    need('openConnection(Proxy(' not in llm,
         'LlmClient 里没留第二份代理实现')

    print('\n[9] app：心跳是服务自己的循环（挂面板定时器会在 onStop 后全变灰）')
    need('DIAG_BEAT_MS' in cap and 'DIAG_BEAT_FIRST_MS' in cap,
         '心跳间隔与首次延迟有常量')
    svc = body_of(cap, 'override fun onServiceConnected()')
    attach = body_of(cap, 'private fun attachAsConnected()')
    # 接线 2026-12-10 拆进了 attachAsConnected（onRebind 也要用同一份），
    # onServiceConnected 自己不再直接写 startDiagBeat —— 判据得追一层，
    # 否则"行为没变、结构一变就红"。
    # 这里只管"连上这条路上有没有心跳"；正常路径（非"已接过"守卫分支）的位置
    # 由 verify_service_rebind.py 第 4 条盯。
    need('startDiagBeat()' in svc or ('attachAsConnected()' in svc and 'startDiagBeat()' in attach),
         '服务连上就起心跳（不在这里起 → 要等某次重连才开始报）')
    beat = body_of(cap, 'private fun startDiagBeat()')
    need('mainHandler.postDelayed(this, DIAG_BEAT_MS)' in beat,
         '自己接力排下一次（只排一次的话报完第一条就没了）')
    need('notesTick' not in beat and 'btn_demo' not in beat,
         '心跳不许挂面板的刷新定时器：那一路在 onStop 里 removeCallbacks，'
         '挂上去就是「前台绿、锁屏全灰」，而那正是最该看状态的时段')
    need('stopDiagBeat()' in body_of(cap, 'override fun onDestroy()'),
         'onDestroy 要撤掉心跳（不撤，服务销毁后还会每分钟醒一次）')
    need('lastSendOkAt' in beat and 'SystemClock.elapsedRealtime() - lastSendOkAt' in beat,
         'idleSec 从「最后一次确认发出」算')
    need('lastLogAt' not in beat and 'lastAutoNote' not in beat,
         'idleSec 不许拿日志时间顶替 —— 卡住时日志也在滚，'
         '会把「20 分钟没动」报成「30 秒前刚动过」，面板全绿')
    need('Diag.beat(' in beat,
         '自循环真的发 Diag.beat（否则只是个空转的定时器）')

    conf = body_of_fn(cap, 'if (sentConfirmed) {')
    need('noteSentOk()' in conf,
         '界面回调那一支要记（通知 / 自动回复链靠它）')
    dc = body_of_fn(cap, 'private fun demoConfirmSent(')
    need('noteSentOk()' in dc,
         '演示确认那一支也要记 —— 实测只接前者时：演示发了 2 条，心跳报的 sent 还是 0，'
         '因为演示根本走不到那段界面回调')
    note = body_of_fn(cap, 'private fun noteSentOk()')
    need('diagSent++' in note and 'lastSendOkAt = now' in note,
         '收口函数里推进 sent 与 idleSec')
    need('1_000L' in note,
         '有去重窗口 —— 两条链会对同一条消息各报一次，不去重面板上「已发」翻倍')
    need(cap.count('diagSent++') == 1,
         'diagSent 只在一处 ++（写两处比不写更糟：同一条计两次，对账时看不出真假）')
    # 同一个出口里现在多了"抓现场"（Diag.fail），窗口要放得下它 ——
    # 但两件事都必须在这一段里：数字 +1 与现场落盘是同一瞬间的事。
    i = cap.find('diagFail++')
    seg = cap[i:i + 1600] if i >= 0 else ''
    need('Diag.fail(' in seg and 'stopDemo(' in seg,
         'fail 记在「三次都没上屏」那一支（紧接 stopDemo），并且同一处抓现场')

    need(all(k in diag for k in ['val pkg', 'val demo', 'val sent', 'val fail', 'val idleSec']),
         'Diag.Snap 五个业务字段')
    # 语义是「显式发 null」，不是「省略这个键」：省略的话 relay 会保留上次的值，
    # 手机重启后「多久没动」就永远停在重启前那个数（实测：面板一直显示 34 分钟前）。
    # 也别发 0 —— 0 会被读成「刚刚发过」。
    need('put("idleSec", snap.idleSec ?: JSONObject.NULL)' in diag,
         'idleSec 为 null 时**显式发 null** —— 省掉键会让 relay 留着旧值，'
         '重启后永远显示同一个数；发 0 又会被读成「刚刚发过」')
    need('idleSec?.let' not in diag,
         'idleSec 不许用 ?.let 跳过 null（那就是省键的老写法）')
    # **每条上报通道各一处**：心跳（beat 的 onFailure）+ 现场包（sendIncident 失败）。
    # 同一通道里写两处 = 一次失败记两个数，面板的「失败 N」就对不上账了。
    need(diag.count('upFail.incrementAndGet()') == 2,
         'upFail 只有两处 +1（心跳 / 现场包各一处；多写会让失败数翻倍）')
    need('upFail.incrementAndGet()' in body_of(diag, 'onFailure = { e ->'),
         'upFail 只在「真的试了但没成」时 +1 —— 地址没配、开关关着都不算，'
         '那不是报不上来，是压根没打算报')
    # 2026-12-16：upFail 原来只在 >0 时才带键，relay「带了才写」会一直留着旧值 ——
    # 设备早就恢复了，后台检测页那台还挂着「失败 N」。现在 0 也显式带，成功一次就清零。
    need('put("upFail", upFail.get())' in diag,
         '心跳总是显式带 upFail（包括 0）：省略 0 的话 relay 会永久留着旧值，恢复后还挂「失败 N」')
    need('upFail.set(0)' in body_of_fn(diag, 'fun beat('),
         '心跳发送成功就清零 upFail（下一拍显式带 0 把面板旧值清掉）')

    # ---- 「多久没动」要跨重启也算得对
    # 只在内存里记的话，进程一被回收，心跳就不再带这个字段，而 relay 账本里
    # 还留着上次的数值 —— 面板上那台永远显示「34 分钟前」，十小时后还是 34 分钟。
    # 那不是"没动"，是"我读不到"，两者的处置完全相反。
    cfg = read('app/src/main/java/com/autoreply/app/core/AppConfig.kt')
    need('reportLastSentAt' in cfg, 'AppConfig 有 reportLastSentAt（落盘的发出时刻）')
    need('KEY_REPORT_LAST_SENT' in cfg, '有独立键名（别复用 report_no，那是短号）')
    note = body_of(cap, 'private fun noteSentOk()')
    need('reportLastSentAt = System.currentTimeMillis()' in note,
         '确认发出一句就落盘（用墙上时间：elapsedRealtime 开机归零、不跨重启）')
    need('reportLastSentAt' in cap, '心跳读得到这个值')
    need('lastSendOkAt > 0L' in cap,
         '本进程发过就用单调时钟（不受用户改系统时间影响），没发过才回落落盘值')
    ago = body_of(cap, 'private fun lastSentAgoSec(')
    need(bool(ago), '有 lastSentAgoSec 把落盘值换成秒')
    need('return null' in ago and 'diff < 0' in ago,
         '算不出来宁可 null（时钟被拨回 / 从没发过），不许兜 0 —— 0 会被读成「刚刚动过」')

    print()
    if bad:
        print('未通过 %d 项。' % bad)
        return 1
    print('全部通过。')
    return 0


if __name__ == '__main__':
    sys.exit(main())
