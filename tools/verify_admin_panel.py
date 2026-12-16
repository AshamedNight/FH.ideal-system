# -*- coding: utf-8 -*-
"""总后台面板（M2）：三色状态与「多久没动」为什么不能各写一份判据。

## 这一片要解决的问题

推送之后，唯一能知道「下游到底怎么了」的东西就是这一页。它必须做到两件事：

1. **没心跳的设备还是列表里的一行，只是变黄变红。** 从列表里消失的话，你会以为
   「它没装」；它其实装了、只是挂了 —— 这两种情况的处置完全相反（一个要重新引导
   安装，一个要去看现场）。
2. **「多久没动」只对演示中的设备判黄。** 非演示设备一上午没新消息就是没动过，
   按 idleSec 判故障会把所有安静的机器都染黄，于是真正坏的那台被淹没。

这两条都不是"写对一次就行"的：它们各自有一个**看起来更合理**的写法，
迟早有人改成那一版（`stateOf` 里去掉 `d.demo &&`、页面里直接按秒数染色、
或者把时窗数字在页面里再抄一份）。

## 判据（静态；行为侧在 relay/selftest.js【11】【12】【13】）

1. 时窗只有一个源头 `STATE_WINDOWS`，`stateOf` 读它。
2. 页面里的 `T` 由服务端内联（`JSON.stringify(stateWindows())`），页面**不含**
   180 / 1800 / 600 这些字面量 —— 抄一份的话，改了常量面板还按老数染黄。
3. `stateOf` 的 stuck 分支必须带 `d.demo`。
4. 页面染黄的条件必须带 `x.demo`，非演示只能是 `faint`。
5. `/admin/api/devices` 用 `Object.keys(store.devices).map(...)`，**不许 filter 掉任何状态**。
6. 接口带 `thresholds`，且 `idleSec` 为 null 原样传出去（不兜 0：0 会被读成"刚动过"）。
7. 页面有五色类名，且 `idleSec === null` 显示「还没发过」。
8. 页面一律用 `textContent`，不许出现 `innerHTML`（备注是手填的，别给自己留 XSS）。
9. 面板要显示「最后心跳」「多久没动」「已发」「上报」四列 —— 少了任何一列，
   出问题时就得靠猜。

## 反向验证（实测变红后再恢复）

    R1 API 末尾加 `.filter(x => x.state !== 'lost')`        → selftest【11】红 3 项
    R2 stateOf 的 stuck 分支去掉 `d.demo &&`                 → selftest【12】红
    R3 页面把 `var T=` 换成写死的 180/1800/600               → selftest【11】+ 本脚本判据 2 红
    R4 页面染色去掉 `x.demo?`                                → 本脚本判据 4 红
    R5 API 把 idleSec 的 null 兜成 0                         → 本脚本判据 6 红
    R6 页面里用 innerHTML 拼一行                             → 本脚本判据 8 红
"""

import io
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RELAY = os.path.join(ROOT, 'relay', 'relay.js')

fails = []


def need(cond, msg):
    if cond:
        print('  \u2713 ' + msg)
    else:
        print('  \u2717 ' + msg)
        fails.append(msg)


def read(p):
    return io.open(p, encoding='utf-8').read()


def strip_comments(text):
    """去掉 // 行注释与 /* 块注释 */，判据只看代码本身，不看说明文字。"""
    out = []
    i = 0
    n = len(text)
    while i < n:
        c = text[i]
        if c == '/' and i + 1 < n and text[i + 1] == '/':
            j = text.find('\n', i)
            i = n if j < 0 else j
        elif c == '/' and i + 1 < n and text[i + 1] == '*':
            j = text.find('*/', i + 2)
            i = n if j < 0 else j + 2
        else:
            out.append(c)
            i += 1
    return ''.join(out)


def slice_between(s, start, end):
    i = s.find(start)
    if i < 0:
        return ''
    j = s.find(end, i + len(start))
    return s[i:j if j > 0 else len(s)]


def body_of_fn(s, sig):
    """从函数签名起，按大括号配对取函数体（跳过行注释里的括号）。"""
    i = s.find(sig)
    if i < 0:
        return ''
    k = s.find('{', i)
    if k < 0:
        return ''
    depth = 0
    for n in range(k, len(s)):
        c = s[n]
        if c == '{':
            depth += 1
        elif c == '}':
            depth -= 1
            if depth == 0:
                return s[k:n + 1]
    return ''


src = read(RELAY)

print('\n[1] 时窗只有一个源头')
need('const STATE_WINDOWS = {' in src, 'STATE_WINDOWS 常量存在')
need('function stateWindows()' in src, 'stateWindows() 把那份拷贝发给面板')
sw = body_of_fn(src, 'function stateWindows()')
need(sw.count('STATE_WINDOWS.') >= 3, 'stateWindows 从 STATE_WINDOWS 取值（不是另写一份数字）')
so = body_of_fn(src, 'function stateOf(')
need('STATE_WINDOWS' in so, 'stateOf 用同一份时窗')
need('ONLINE_MS' not in src and 'SILENT_MS' not in src and 'STUCK_IDLE_MS' not in src,
     '没有第二组 *_MS 常量（两套并存必然漂移）')

print('\n[2] 页面时窗由服务端内联，不许自己抄数字')
page = slice_between(src, 'function adminPage() {', '\nfunction quotaHeaders(')
need(bool(page), '取到 adminPage 函数体')
need('JSON.stringify(stateWindows())' in page, '页面里 var T= 来自 stateWindows()')
# 先剥注释：本文件名里就写着「600」，不剥的话判据查的是自己的说明文字（这个坑踩过一次）
for lit in ('180', '1800', '600'):
    need(not re.search(r'\b' + lit + r'\b', strip_comments(page)),
         '页面里没有写死的 %s（秒）' % lit)

print('\n[3] 「卡住」只对演示判')
need('function stateOf(' in src, '找到 stateOf')
stuck_line = [ln for ln in so.split('\n') if "'stuck'" in ln]
need(bool(stuck_line) and all('d.demo' in ln for ln in stuck_line),
     "stateOf 的 stuck 分支带 d.demo（去掉 → 所有安静的机器都变黄）")

print('\n[4] 页面染色也必须带 demo')
need('x.demo?(x.idleSec>T.stuckSec' in page, "「多久没动」按 x.demo 判色")
need("'faint'" in page, '非演示用 faint（只作参考）')

print('\n[5] 失联设备不许从列表里消失')
# 终点必须卡在**下一个** /admin/api/ 路由之前：后面那两个（incidents / incident）
# 里确实有 .filter()，切片带进来就会把"不许按状态过滤"判成红的。
# 2026-12-11 又加了 /admin/api/codes，它夹在 health 与 incidents 之间 ——
# 切片终点一旦放宽，这一节和 [9] 都会因为"别的分支里也有这几行"而假绿。
api = slice_between(src, "if (p === '/admin/api/devices'", "if (p === '/admin/api/health'")
need(bool(api), '取到 /admin/api/devices 分支')
need('Object.keys(store.devices).map' in api, '全部设备都进列表')
need('.filter(' not in api and 'state !==' not in api,
     '没有按状态过滤（失联也要显示出来，只是变红）')
need('state: stateOf(d, now)' in api, '每台都现算状态')

print('\n[6] 接口字段')
need('thresholds: stateWindows()' in api, '接口下发 thresholds')
need('idleSec: d.idleSec === null ? null' in api, 'idleSec 为 null 原样传（不兜 0）')
need('ageSec: d.lastSeen ?' in api, '没有心跳时 ageSec = -1（"从没报过"要靠它区分）')
need('firstSeen' in api, '带建档时间')

print('\n[7] 五色与文案')
lbl = slice_between(page, 'var LBL={', '};')
for k, name in (('ok', '在线'), ('stuck', '卡住'), ('silent', '静默'), ('lost', '失联'), ('never', '未启用')):
    need(k in lbl and name in lbl, '有 %s=%s' % (k, name))
need('还没发过' in page, 'idleSec 为 null 显示「还没发过」')
for col in ('最后心跳', '多久没动', '已发', '上报'):
    need(col in page, '有「%s」列' % col)
need('双机' in page, '同号双机在面板上标出来')

print('\n[7b] 2026-12-16 三处状态口径修正')
# 1) 演示中 idleSec=null（还没发出过）也判 stuck，且刚开演示有 demoSince 宽限
need("d.demo && d.idleSec === null && (!d.demoSince || now - d.demoSince > W.stuckSec)) return 'stuck'" in so,
     "stateOf：演示中 idleSec=null 也判 stuck（原来一直显示在线）")
need('d.demoSince = now' in src and 'd.demoSince = 0' in src,
     '心跳记录/清除 demoSince，给刚打开演示宽限')
need("'还没发过',x.demo?'warn':'faint'" in page,
     '「还没发过」在演示中染黄，和 stuck 状态一致')
# 2) 版本过旧提示：接口带 latest + 每台 vc
api2 = slice_between(src, "if (p === '/admin/api/devices'", "if (p === '/admin/api/health'")
need('latest:' in api2 and 'buildUpdateInfo()' in api2, '设备接口下发最新发布 code/name')
need('vc: Number(d.vc) || 0' in api2 and "num('vc')" in src, '每台带 versionCode（老包退回解析版本名）')
need('vcOf(x)' in page and '有新版 ' in page and "badge(c4,'有新版 '+d.latest.code,'old'" in page,
     '版本列给旧包标「有新版 N」')
# 3) 机型列显示当前 pkg；upFail 注释改成「成功一次归零」
need('pk.textContent=x.pkg' in page and 'pk.className=\'pkg\'' in page,
     '机型/屏列下方显示当前应用包名 pkg')
need('上次成功上报以来的连续失败次数' in page,
     '上报失败说明改成「成功一次就归零」（设备端已改成成功清零）')

print('\n[8] 不用 innerHTML')
need('innerHTML' not in page, '页面没有 innerHTML（备注是手填的）')
need('textContent' in page, '用 textContent 写文本')

print('\n[9] 健康度：按机型分组，且不许把「今天发了多少」算成最后一条')
health = slice_between(src, "if (p === '/admin/api/health'", "if (p === '/admin/api/codes'")
need('adminAllowed(req)' in health, '健康度接口要鉴权（同一个中转上有别人的设备）')
need("'/admin/api/health'" in health, '有 /admin/api/health 路由')
bg = body_of_fn(src, 'function healthGroups(')
need("String(d.model || '').trim() || '未知机型'" in bg, '按机型分组（空机型归「未知机型」）')
need('g.rate = tries > 0 ? g.fail / tries : null;' in bg,
     '一次没尝试过 → rate 是 null，不是 0（0% 读起来像「零失败，很健康」）')
tc = body_of_fn(src, 'function todayCounters(')
need('beatStep(b.sent, prevSent)' in tc, '今日已发 = 心跳增量累加（不是取最后一条）')
need('if (at < since) {' in tc, '零点之前的心跳只当基准，不算今日增量')
need("if (typeof prev !== 'number' || !isFinite(prev) || cur < prev) return cur;" in src,
     '计数变小判新进程（低端机一天被回收几次，直接取最后一条会少算）')
need('健康度' in page and 'hrows' in page, '面板有健康度区块')
need('没动过' in page, '面板把 rate=null 画成「没动过」，不画 0%')
need('30' in page and 'setInterval(tickHealth' in page, '健康度单独拉（读盘比设备表慢，不许连累它）')

print('\n[10] 整页 HTML 是模板字符串：一个多余的字符就能让页面空白')
ap = body_of_fn(src, 'function adminPage(')
need(ap.count('`') == 2,
     '模板字符串里没有多余的反引号（中间多一个就提前截断，node --check 报 Unknown identifier）')
# 模板里的 JS 转义要写 \\n：写 '\n' 会被模板先解析成真换行，
# 整个 <script> 语法错误、表格永远空白、而且页面不报错（2026-12-11 实测）。
single_n = ap.count('\\n') - ap.count('\\\\n')
need(single_n <= 0, '模板里没有单个反斜杠+n（会被解析成真换行，整段 JS 报废）')

print('\n[11] 按 code 看影响几台：「台」和「次」必须是两个数')
# 这一节只守一个错法：**把现场包条数当成设备数**。
# 一台机器凌晨坏了、重试两次，索引里就是 3 条 —— 直接数条数会说「3 台都坏了」，
# 人会照着这个数去找一台根本不存在的机器，而真正该看的信号（同一台反复报）被抹掉。
codes = slice_between(src, "if (p === '/admin/api/codes'", "if (p === '/admin/api/incidents'")
need(bool(codes), '取到 /admin/api/codes 分支')
need("'/admin/api/codes'" in src, '有 /admin/api/codes 路由')
need('adminAllowed(req)' in codes, '按 code 汇总也要鉴权（同一个中转上还有别人的设备）')
need('incLabel(code)' in codes, 'code 翻成人话（半夜被叫起来不用回头查表）')
need('c.devs[row.dev]' in codes, '按设备号建桶（一台一个桶，不是一条一个桶）')
need('devices: devs.length' in codes, '「影响几台」= 去重后的设备数')
need('devices: c.count' not in codes, '不许把条数当台数（一台连报 3 次会被读成 3 台）')
need('!row.dev' in codes, '没有设备号的行要跳过（否则多出一台叫 undefined 的机器）')
need('count: c.count' in codes, '条数单独给（「同一台反复报」靠它看出来）')
dc = body_of_fn(src, 'function drawCodes(')
need(bool(dc), '页面有 drawCodes')
need("x.devices+' 台'" in dc, '面板「影响」写的是台')
need("x.count+' 次'" in dc, '面板「次数」写的是次')
need("x.count+' 台'" not in dc, '面板不许把条数写成台数')
need('openDetail(' in dc, '点短号能打开那台的现场列表（否则只知道有几台、打不开）')
# 点进去必须带上 code：不带的话，点 CRASH 的 #01 会把这台所有错一起列出来
# （CRASH 三条里混着 TARGET_LOST 一条），用户还得自己一行行挑。
need('code:x.code' in dc, '点短号要带上这一行的 code（否则点 CRASH 会看见别的错混在里面）')
od = slice_between(src, 'function openDetail(x)', 'function drawIncList(')
need("x.code||''" in od, 'openDetail 要取 x.code（否则 chip 传了也用不上）')
need('&code=' in od, '按 code 点进去 → 拉现场时要真的带 code 参数')
cd = slice_between(src, 'function closeDetail()', 'function openDetail(x)')
need("CURCODE=''" in cd, '收起时要清 CURCODE（只清设备号的话，同一个短号换个 code 点还是「收起」）')
need('id="crows"' in page, '面板有问题分类区块')
need('setInterval(tickCodes' in page, '按 code 汇总单独拉（要读现场索引，比设备表慢）')
# 时窗得真接上：页面写着「最近 7 天」但请求里还是 days=1 的话，
# 点下去表格纹丝不动，人会以为「7 天内没别的问题」。
tc = slice_between(src, 'function tickCodes(){', 'setInterval(tickCodes,30000)')
need('codeDays' in tc and 'days=1' not in tc,
     'tickCodes 要用 codeDays 拼时窗（写死 days=1 → 点「最近 7 天」表格不动）')
need("data-d=\\\"7\\\"" in page or 'data-d="7"' in page, '页面上要有「最近 7 天」这个入口')
need('tickCodes();' in slice_between(page, "querySelectorAll('.rng a')", '</script>'),
     '切换时窗后要重新拉一次（只改高亮不拉数 = 看着切换了实际没变）')

print('\n[12] 每日汇总：只算昨天的，且邮件通道「预留」不许写成「已开通」')
# 这一节守两个都会让用户白等的错：
#   ① 汇总窗口算错（把今天算成昨天 / 跨天没对齐本地零点）→ 早上一看数字对不上；
#   ② 留了邮箱却什么都不发，页面上还写「已开通」→ 用户填完等一宿，以为坏了。
dg = slice_between(src, 'function digestOf(', 'function stateOf(')
need(bool(dg), '有 digestOf()（汇总不许在页面里现拼：要读每台心跳文件）')
need('setHours(0, 0, 0, 0)' in dg, '窗口按本地零点对齐（用 UTC 会差 8 小时，早上看是空的）')
need('dayEnd - 24 * 3600 * 1000' in dg, '是**昨天**一整天：起点 = 今天零点减 24 小时')
need('at < dayStart || at >= dayEnd' in dg, '现场包按 [起点, 终点) 两端夹（只判起点会把今天的算进昨天）')
need('byDev[row.dev]' in dg, '「几台有错」要按设备去重（一台连报 3 次不是 3 台）')
need('badDevices: Object.keys(byDev).length' in dg, 'badDevices = 去重后的设备数')
need('!row.dev' in dg, '没有设备号的行要跳过')
need('connected: false' in dg, '邮件通道必须如实返回 connected:false（还没接 SMTP）')
rt = slice_between(src, "if (p === '/admin/api/digest'", "if (p === '/admin/devices'")
need("'/admin/api/digest'" in src, '有 /admin/api/digest 路由')
need('adminAllowed(req)' in rt, '汇总也要鉴权（含全队发送量）')
need("'/admin/api/mailcfg'" in rt, '有 /admin/api/mailcfg（否则邮箱填了没处存）')
need('adminAllowed(req)' in slice_between(rt, "'/admin/api/mailcfg'", 'readBody(req'),
     '保存邮箱也要鉴权（否则谁都能改你的收件人）')
need('[^\\s@]+@[^\\s@]+' in rt, '邮箱要校验格式')
need('saveStore()' in rt, '邮箱要落盘（只在内存里，重启就没了）')
dd = body_of_fn(src, 'function drawDigest(')
need(bool(dd), '页面有 drawDigest')
need('d.badDevices' in dd, '横幅用的是 badDevices（台数），不是 inc（条数）')
need('connected' not in dd or '未接通' in page, '页面必须写明「预留 · 未接通」')
need('不会发信' in page, '页面必须写明「不会发信」—— 填了不发比没有这个入口更糟')
need('id="dig"' in page, '面板有汇总横幅')
need('id="demail"' in page, '面板有收件邮箱输入框')
need('setInterval(tickDigest,300000)' in page, '汇总 5 分钟一次就够（「昨天」不会秒变）')
need("document.activeElement!==em" in dd or "document.activeElement!=em" in dd,
     '回填邮箱要避开正在输入的那一格（30 秒轮询会把打了一半的地址顶掉）')

print()
if fails:
    print('面板判据未通过 %d 项' % len(fails))
    sys.exit(1)
print('面板判据通过')
