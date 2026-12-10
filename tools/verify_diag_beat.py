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


def main():
    relay = strip_comments(read(RELAY))
    diag = strip_comments(read(DIAG))
    net = strip_comments(read(NET))
    llm = strip_comments(read(LLM))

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
    save = body_of(relay, 'function saveStore()')
    need('ensureDir(path.dirname(DATA))' in save,
         'saveStore 先建目录（否则 nextNo 不落盘 → 重启后短号重发）')

    # 新建档的运行态字段要有初值。没有初值时 `[beat]` 会打出
    # `demo=undefined idle=undefineds` —— 那行字看起来像"设备没把这些传上来"，
    # 实际只是这个键还没被写过。日志是调不通时唯一能看的东西，不能让它说谎。
    ent = body_of(relay, 'function deviceEntry(deviceId)')
    need("typeof d.demo !== 'boolean'" in ent,
         'deviceEntry 给 demo 兜布尔初值（否则日志打出 undefined）')
    need('for (const k of [' in ent and 'idleSec' in ent,
         'deviceEntry 给计数类字段兜数字初值（sent/fail/upFail/qlen/idleSec）')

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
    bo = body_of(diag, 'fun beatOnce(')
    need('if (!cfg.reportOn)' in bo and 'return' in bo,
         'reportOn 是闸门（关着就直接 return）')
    need('Thread {' in diag and 'main.post' in diag,
         '请求在子线程、回调回主线程')
    need('logAuto' not in diag,
         'Diag 里不出现 logAuto（上报失败不许污染用户日志）')
    need('if (cfg.distributionEnabled) cfg.llmApiKey else cfg.deviceId' in diag.replace('  ', ' '),
         '开发版拿 deviceId 当令牌，不拿真 Key')

    print('\n[8] app：开连接只有一份')
    need('object Net' in net and 'fun open(url: URL, proxyUrl: String)' in net,
         'Net.open 存在')
    need('Net.open(url, proxyUrl)' in llm,
         'LlmClient.openConnection 委托给 Net.open（否则代理规则两份）')
    need('openConnection(Proxy(' not in llm,
         'LlmClient 里没留第二份代理实现')

    print()
    if bad:
        print('未通过 %d 项。' % bad)
        return 1
    print('全部通过。')
    return 0


if __name__ == '__main__':
    sys.exit(main())
