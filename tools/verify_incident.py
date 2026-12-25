# -*- coding: utf-8 -*-
"""现场包（incident）：面板凭什么能说出「这台到底坏在哪」。

## 这一片要解决的问题

M2 之后面板能回答「哪台不正常 / 多久没动」，但它回答不了**第二句**：
「它到底出了什么事」。心跳只能证明进程活着，说不出坏在哪。

所以加了第二条通道：`POST /v1/incident`，**只在出错时**上传一次现场
（错误码 / 一句话原因 / 栈 / 日志尾 / 可选界面树），面板上每一行多一列
「当前问题」，点开看历史与全文。

## 五个极易被改成"看起来更合理"的地方

1. **`curInc` 必须认显式 null。** 它是「现在还有没有毛病」，修好了要能被清掉。
   像别的数字字段那样"只写有值的那次"，一次 `SEND_NO_EFFECT` 会让那台永远红着，
   而人很快就会学会"反正它一直红" —— 那比不显示更坏。
2. **`lastInc`（历史）和 `curInc`（当前）是两件事。** 混成一个的话，
   一条早就修好的旧错会在面板上永远红着；只有 `lastInc` 的话，
   正在坏的那台看起来跟"刚修好"一模一样。
3. **去重必须存在，而且被去重也要回 200。** 同一个错每 60 秒报一次，
   一天 1440 条，说的却是同一件事。回 4xx/5xx 会逼设备重试，反而更糟。
4. **落盘要排在"先写包、再写索引"，App 侧要排在"先落盘、再上传"。**
   顺序反了就是"为了汇报错误而丢掉错误现场" —— 崩溃尤甚：进程下一秒就没了。
5. **崩溃处理器不许吞异常，也不许用 `applicationContext`。**
   吞掉 → 进程"活着但假死"，比崩了难查十倍；`applicationContext` 在
   `Application.onCreate` 里可能还是 null，拿到 null 之后 AppConfig 会 NPE，
   被 catch 吞掉 → 表现是"崩了，盘里什么都没有，一点痕迹不留"（实测踩过）。

## 判据（静态；行为侧在 relay/selftest.js【15】【16】【17】）

## 反向验证（逐条改坏、实测变红后再恢复）

    R1 去掉 24h 去重（INC_SAME_24H 判定）           → 判据 4 红 + selftest【17】红
    R2 `curInc` 改成 `if (b.inc && b.inc.code)`     → 判据 6 红 + selftest【16】红
    R3 崩溃处理器去掉 `prev.uncaughtException`      → 判据 10 红
    R4 `fail` 里把上传挪到落盘之前                  → 判据 11 红
    R5 心跳不带 `inc`                               → 判据 14 红 + selftest【16】红
    R6 面板详情用 `innerHTML` 拼现场                → 判据 9 红
    R7 `installCrashHandler` 改回 `ctx.applicationContext` → 判据 12 红
    R8 `noteSentOk` 不调 `clearCurInc`              → 判据 17 红
"""

import io
import re
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RELAY = os.path.join(ROOT, 'relay', 'relay.js')
DIAG = os.path.join(ROOT, 'app', 'src', 'main', 'java', 'com', 'autoreply', 'app',
                    'core', 'diag', 'Diag.kt')
CAP = os.path.join(ROOT, 'app', 'src', 'main', 'java', 'com', 'autoreply', 'app',
                   'capture', 'CaptureService.kt')
APPCFG = os.path.join(ROOT, 'app', 'src', 'main', 'java', 'com', 'autoreply', 'app',
                      'core', 'AppConfig.kt')
APP = os.path.join(ROOT, 'app', 'src', 'main', 'java', 'com', 'autoreply', 'app', 'App.kt')
MANIFEST = os.path.join(ROOT, 'app', 'src', 'main', 'AndroidManifest.xml')

fails = []


def need(cond, msg):
    if cond:
        print('  \u2713 ' + msg)
    else:
        print('  \u2717 ' + msg)
        fails.append(msg)


def read(p):
    if not os.path.exists(p):
        return ''
    return io.open(p, encoding='utf-8').read()


def strip_comments(text):
    """去掉 // 与 /* */ 注释：本脚本的文件名/说明里就写着这些关键词，
    不剥的话判据会查到自己（这个坑已经踩过一次）。"""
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


def body_of_fn(s, sig):
    """从签名起按大括号配对取函数体。

    **不能用"第一个 { 到下一个 }"**：默认参数里的 lambda（`= {}`）会让花括号
    立刻归零，返回空串 —— 判据于是永远为真（这个坑也踩过）。
    """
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


relay = strip_comments(read(RELAY))
diag = strip_comments(read(DIAG))
cap = strip_comments(read(CAP))
appcfg = strip_comments(read(APPCFG))
app = strip_comments(read(APP))
manifest = read(MANIFEST)

print('\n[1] relay 有一条独立的现场包入口，且必须鉴权')
need("p === '/v1/incident'" in relay, '/v1/incident 路由存在')
inc = body_of_fn(relay, "if (p === '/v1/incident' && req.method === 'POST')")
need(bool(inc), '取到 /v1/incident 的处理体')
need('deviceFromToken(bearer(req))' in inc,
     '现场包按设备令牌鉴权（不然谁都能往你磁盘里写文件）')
need('401' in inc, '令牌无效回 401')

print('\n[2] 现场包：gzip 解压 → 解析 → 落盘')
need("req.headers['content-encoding']" in inc and ".includes('gzip')" in inc
     and 'gunzipSync' not in inc and 'zlib.gunzip(rawBuf,' in inc,
     '按 Content-Encoding 异步解压 gzip，不阻塞其他请求')
need(bool(re.search(r'incidentDecodes >= 4\) return json\(res, 503,.*?incidentDecodes\+\+;\s*'
                    r'zlib\.gunzip\(rawBuf, \{ maxOutputLength: 2 \* 1024 \* 1024 \}, '
                    r'\(err, buf\) => \{\s*incidentDecodes--;', inc, re.S)),
     '最多同时解压四份、输出上限 2 MiB，回调先归还名额再处理断连和错误')
need('saveIncident(' in inc, '交给 saveIncident 落盘（路由里不自己拼路径）')

save = body_of_fn(relay, 'function saveIncident(')
need(bool(save), 'saveIncident 存在')
need('INC_MAX_BYTES' in save or 'INC_MAX_BYTES' in relay, '有单包体积上限')
# 顺序：先写包，再写索引。索引挂了不该让包没了（包才是排查要用的东西）。
i_pack = save.find('writeFileSync')
i_index = save.find('appendFileSync')
need(i_pack > 0 and i_index > i_pack,
     '先写现场包、再写索引（索引写失败不能连包一起丢）')

print('\n[3] 规模控制：不许被一台循环报错的设备刷爆')
need('INC_KEEP_PER_DEV' in relay, '每台设备有包数上限')
need('readdirSync' in save and 'unlinkSync' in save, '超上限时删最旧的包')
need('INC_PER_DAY' in relay, '每台每天有条数上限')

print('\n[4] 去重：同 code 同 msg 24h 只留几条，且被去重也回 200')
need('INC_SAME_24H' in save, '有「同 code 同 msg」判重')
need("x.code === code && x.msg === msg" in save,
     '判重键是 code + msg（只按 code 判会把"同一个错误不同细节"也吞掉）')
need('suppressed: true' in save, '被去重时明确告诉设备（但它不该重试）')
need('return json(res, 200, { ok: true, id: got.id' in inc,
     '被去重也回 200：回 4xx/5xx 会逼设备重试，越重试越糟')

print('\n[5] 设备接口下发「当前问题」与「上一次」')
dapi = body_of_fn(relay, "if (p === '/admin/api/devices' && req.method === 'GET')")
need(bool(dapi), '取到 /admin/api/devices')
need('curInc:' in dapi and 'lastInc:' in dapi,
     '两个字段都下发（当前 vs 历史，缺一个就分不清"正坏着"和"刚修好"）')
need('incLabel(' in dapi, '随接口下发人话标签（面板那一列不能只显示英文码）')
need('incCount' in dapi and 'incDropped' in dapi,
     '下发累计条数与去重条数（次数对不上时人才能想到是去重）')

print('\n[6] 「当前问题」认显式 null，不许像数字字段那样只写有值的那次')
need("hasOwnProperty.call(b, 'inc')" in relay,
     'inc 字段用 hasOwnProperty 判断（显式 null 也要处理）')
beat = body_of_fn(relay, "if (p === '/v1/beat' && req.method === 'POST')")
need('d.curInc =' in beat and ': null' in beat,
     '心跳里 inc 为 null 时把账本清成 null')

print('\n[7] 面板：多一列「当前问题」，整行可点')
page = ''
i = relay.find('function adminPage() {')
if i >= 0:
    j = relay.find('\nfunction quotaHeaders(', i)
    page = relay[i:j if j > 0 else len(relay)]
need(bool(page), '取到 adminPage 函数体')
need('当前问题' in page, '有「当前问题」列')
need("tr.onclick=function(){openDetail(x);}" in page, '整行可点（不是只有短号能点）')
need("fetch('/admin/api/incidents?dev='" in page, '点开拉这台的历史列表')
need('curInc' in page and 'lastInc' in page,
     '页面同时处理"正坏着"和"上次坏过"两种情况')

print('\n[8] 现场列表与单包接口只读、必须鉴权')
need("p === '/admin/api/incidents'" in relay, '/admin/api/incidents 存在')
need("p === '/admin/api/incident'" in relay, '/admin/api/incident 存在')
one = body_of_fn(relay, "if (p === '/admin/api/incident' && req.method === 'GET')")
need('safeId(' in one, 'id 过 safeId（它要拼进文件路径，必须挡住 ../）')
need('adminAllowed(req)' in one, '单包接口也要口令')

print('\n[9] 页面渲染只用 textContent（备注/错误信息都是外部输入）')
need('innerHTML' not in page, '面板里不许出现 innerHTML')
need('pre.textContent=JSON.stringify(r.pack' in page, '现场 JSON 用 textContent 写进 <pre>')

print('\n[10] App：崩溃处理器不吞异常')
crash = body_of_fn(diag, 'fun installCrashHandler(')
need(bool(crash), 'installCrashHandler 存在')
need('prev.uncaughtException(t, e)' in crash,
     '处理完必须交还给原来的 handler（吞掉 = 进程假死，比崩了难查）')
# 只查"出现过"会假绿：把它塞进 `if (false)` 里，字符串照样在（R3 第一次就是这么绿的）。
# 必须查**它挂在 prev 非空的那个分支下**。
_i_prev = crash.find('if (prev != null)')
_i_call = crash.find('prev.uncaughtException', _i_prev) if _i_prev >= 0 else -1
need(_i_prev > 0 and _i_call > _i_prev,
     '交还异常的那一句在「prev 非空」分支里（不是被别的条件挡在外面）')
need('killProcess' in crash, '没有原 handler 时也要杀进程（绝不假装没事）')

print('\n[11] App 崩溃路径只用传入的 Context（applicationContext 早期为 null）')
need('val app = ctx' in crash,
     '崩溃处理器用传入的 Context —— applicationContext 在 onCreate 里可能还是 null，'
     '拿到 null 之后 AppConfig 会 NPE，被 catch 吞掉，现场静默丢失')
need('applicationContext' not in crash,
     '崩溃处理器里不许再出现 applicationContext')

print('\n[12] App：先落盘，再上传')
fail = body_of_fn(diag, 'fun fail(')
need(bool(fail), 'Diag.fail 存在')
i_write = fail.find('writePending')
i_send = fail.find('sendIncident')
need(i_write > 0 and i_send > i_write,
     'writePending 在 sendIncident 之前（顺序反了 = 为了汇报错误丢掉现场）')
need('urgent' in fail and 'if (urgent' in fail,
     '崩溃路径（urgent）只落盘不等待网络：进程马上死，等也白等')
need('UP_DROP' in diag and '400..499' in diag,
     '4xx 丢掉、5xx 保留：令牌配错的设备不该把队列永远攒着')

print('\n[13] App：启动时补传上一轮没送出去的包')
need('Diag.flushPending' in app, 'App.onCreate 调 flushPending（崩溃路径唯一的出口）')
need('Diag.installCrashHandler' in app, 'App.onCreate 装崩溃兜底（越晚挂越漏"一启动就崩"）')
need('android:name=".App"' in manifest, 'manifest 真的用了这个 Application 类')

print('\n[14] App：心跳带「当前问题」与积压数')
need('put("inc", curInc ?: JSONObject.NULL)' in diag,
     '心跳显式带 inc（null 也要发，否则修好了也清不掉）')
need('put("qlen", pendingCount(ctx))' in diag, '心跳带积压数（面板「积压」才有真值）')
need('fun clearCurInc()' in diag, '有 clearCurInc（修好要能自己清）')

print('\n[15] App：上报前脱敏，正文不出手机')
scrub = body_of_fn(diag, 'fun scrub(')
need(bool(scrub), 'scrub 存在')
need('[文本]' in scrub, '引号里的内容换成 [文本]')
need('\\\\d{11,}' in scrub or '\\d{11,}' in scrub, '11 位以上数字（手机号）换掉')
need('scrub(' in body_of_fn(diag, 'private fun buildPack('),
     'buildPack 里日志与栈都过一遍 scrub')

print('\n[16] App：现场包地址从心跳地址推，不多维护一份配置')
need('endsWith("/v1/beat")' in appcfg, 'incidentUrl 由 reportUrl 推导')
need('removeSuffix("beat")' in appcfg, '推导方式明确（不是字符串截断猜）')

print('\n[17] 「修好了」要有明确信号，否则红色永不消失')
sent = body_of_fn(cap, 'private fun noteSentOk()')
need('Diag.clearCurInc()' in sent,
     '确认发出成功时清掉当前问题（唯一能证明它好了的证据）')
need('SEND_NO_EFFECT' in cap, '「点了发送没上屏」这个 code 真的接了')
sendfail = cap[cap.find('diagFail++'):] if 'diagFail++' in cap else ''
need('Diag.fail(' in sendfail[:1200],
     '抓现场就在 diagFail++ 同一处收口（唯一"点了没用"的出口）')

print('')
if fails:
    print('未通过 %d 项' % len(fails))
    sys.exit(1)
print('全部通过')
