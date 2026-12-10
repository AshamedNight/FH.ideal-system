#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""读屏服务「已授权，未连接」：本来会自己回来吗，改坏哪一行就回不来。

## 症状（2026-12-10 真机截图）

首页胶囊显示「读屏服务：已授权，未连接（点这里）」，而系统设置里那项开关
明明是**开着**的。点胶囊跳过去，看到开关是 on，于是用户完全无从下手 ——
只能自己想到"关一次再打开"。

## 实测（模拟器，2026-12-10）

覆盖安装后确实有一段 stale，**几十秒后系统自己 bind 回来**，界面变「已连接」。
所以"等一下就好"是一种；真正卡死的是下面两种，都跟 unbind 之后的接法有关：

1. 系统重新绑上来**只调 `onRebind`，不再调 `onServiceConnected`**。不接管这条
   回调的话，服务对象活着、开关也开着，但通知监听 / 剪贴板 / 心跳全没接回去 ——
   从外面看就是"开了但什么都没发生"，日志一行都不报。
2. `onServiceConnected` 里 `instance = this` 排在配置加载**后面**。配置那一步
   抛出（SharedPreferences 建不了、assets 坏了），服务其实还能读界面，但
   `instance` 永远是 null → 首页恒显示「已授权，未连接」，重开多少次都一样。
   这是"永久"和"等一下就好"的分界：系统不会再替你重试一次崩掉的绑定。

（`onUnbind` 的返回值不影响能不能恢复：true 走 onRebind，false 走
onServiceConnected，两条路只要都接线就能回来。要求 true 是因为语义更准 ——
这是常驻读取者，不存在"这次用完别再绑"。）

## 判据

1. `onUnbind` 里 `return true`，并撤掉三样接线（不撤的话回调打到 null 实例上空转）。
2. `onRebind` 存在，且把接线接回去（调 `attachAsConnected`）。
3. `onServiceConnected` 也调同一个 `attachAsConnected` —— 两处各写一份接线的话，
   迟早漏在一条路上（症状：能生成但不自动，日志不红）。
4. `attachAsConnected` 四件套齐全，且心跳在**正常路径**上（守卫分支里也有一句
   `startDiagBeat()`，只查"出现过"会被它蒙住）。
5. 接线守卫用独立标记 `attached`，**不许用 `instance === this`**：`onServiceConnected`
   为了兜异常会先给 instance 赋值，拿它当标记会让接线被守卫提前截断 ——
   服务显示"已连接"，却收不到通知、不报心跳。
6. `onServiceConnected` 里 `instance = this` 必须在配置加载之前，且配置加载自己
   兜住异常（runCatching），不许让一步失败把整个服务变成"未连接"。
7. 首页 stale 分支要 1.5 秒后补看一眼（"刚开完开关就切回来"系统还没 bind 完）。
8. 那个补看必须**只在真连上时**重画，否则自己喂自己，1.5 秒一次永远刷。
9. 胶囊点击要走 `openAccessibilitySettings()`（带 component 的详情页），
   不是裸跳列表页；详情页不存在时必须回落列表页。

## 反向验证（逐条改坏、实测变红后再恢复）

    R1 `return true` → `return super.onUnbind(intent)`      → 判据 1 红
    R2 删掉 `onRebind` 整个函数                              → 判据 2 红
    R3 把四件套复制回 `onServiceConnected`（不走 attach）    → 判据 3 红
    R4 删掉 `attachAsConnected` 正常路径的 `startDiagBeat()`  → 判据 4 红
    R5 删掉 `onUnbind` 里的 `unregisterClipListener()`        → 判据 1 红
    R6 删掉 refresh 里的 `postDelayed(staleRecheck, 1_500)`   → 判据 7 红
    R7 去掉 `staleRecheck` 的 instance 守卫                   → 判据 8 红
    R8 把守护卫的 `attached` 换回 `instance === this`          → 判据 5 红
    R9 把 `instance = this` 挪到 `Profiles.load` 之后          → 判据 6 红
"""
import io
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CAP = os.path.join(ROOT, 'app/src/main/java/com/autoreply/app/capture/CaptureService.kt')
MAIN = os.path.join(ROOT, 'app/src/main/java/com/autoreply/app/ui/MainActivity.kt')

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
    """先剥注释，否则会读到注释里写着的"不许 return super"这种字样而假绿。"""
    src = re.sub(r'/\*.*?\*/', '', src, flags=re.S)
    src = re.sub(r'//[^\n]*', '', src)
    src = re.sub(r'"""[\s\S]*?"""', '', src)
    return src


def body_of_fn(src, signature):
    """取函数体（大括号配对），从签名所在行的**最后**一个 `{` 开始。

    签名行里可能有默认参数 lambda（`= {}`），从第一个 `{` 配对会立刻归零、
    返回空串 —— 那样判据永远绿，而且看起来像"没实现"。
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


print('== 读屏服务重新绑定（「已授权，未连接」能不能自己回来）==')

cap = strip_comments(read(CAP))
main = strip_comments(read(MAIN))

unbind = body_of_fn(cap, 'override fun onUnbind')
rebind = body_of_fn(cap, 'override fun onRebind')
connected = body_of_fn(cap, 'override fun onServiceConnected')
attach = body_of_fn(cap, 'private fun attachAsConnected')

# 1
need('return true' in unbind, 'onUnbind 返回 true（接受系统重新绑定）')
need('return super.onUnbind' not in unbind,
     'onUnbind 不 return super（默认 false：语义是"这次用完别再绑"）')
for piece, name in (
    ('removeListener', '通知监听'),
    ('unregisterClipListener()', '剪贴板监听'),
    ('stopDiagBeat()', '心跳'),
):
    need(piece in unbind, 'onUnbind 里撤掉 %s' % name)

# 2
need(bool(rebind), '有 onRebind —— 系统重连只走这条路，不走 onServiceConnected')
need('attachAsConnected()' in rebind, 'onRebind 里把接线接回去')

# 3
need('attachAsConnected()' in connected,
     'onServiceConnected 也走 attachAsConnected（接线只有一份）')
need('addListener' not in connected,
     'onServiceConnected 里没有第二份 addListener')

# 4
need(bool(attach), 'attachAsConnected 存在')
for piece, name in (
    ('instance = this', 'instance 赋值'),
    ('MessageNotificationListener.addListener', '通知监听'),
    ('registerClipListener()', '剪贴板监听'),
):
    need(piece in attach, 'attachAsConnected 里有 %s' % name)

# 心跳要查**位置**，不能只查"出现过"：守卫分支里也有一句 `startDiagBeat()`，
# 正常路径那一句被删掉之后，"存在"照样为真 —— R4 第一次就是这么假绿的。
_pos_clip = attach.find('registerClipListener()')
_pos_beat = attach.find('startDiagBeat()', _pos_clip + 1) if _pos_clip >= 0 else -1
need(_pos_beat > 0, 'attachAsConnected 的正常路径里有心跳（在 registerClipListener 之后）')

# 5
need('if (attached)' in attach, '接线守卫用独立的 attached 标记')
need('instance === this' not in attach,
     '不许拿 instance 当"已接过"的标记（onServiceConnected 会先赋值，守卫会截断接线）')

# 6
i_inst = connected.find('instance = this')
i_load = connected.find('Profiles.load')
need(i_inst >= 0 and (i_load < 0 or i_inst < i_load),
     'onServiceConnected 里 instance 赋值在配置加载之前（一步失败不许让服务变"未连接"）')
need('runCatching' in connected,
     'onServiceConnected 的配置加载兜住异常（runCatching）')

# 7
refresh = body_of_fn(main, 'private fun refresh()')
need(bool(refresh), '找到 refresh()')
need('postDelayed(staleRecheck' in refresh,
     'stale 时挂补看循环（覆盖安装后系统要 20~45 秒才 bind 回来）')
need('STALE_MAX_TRIES' in refresh or 'STALE_MAX_TRIES' in main,
     '补看有次数上限（无限轮询等于自己喂自己）')

# 8
recheck = body_of_fn(main, 'private val staleRecheck')
need('CaptureService.instance != null' in recheck,
     '补看只在真连上时重画（不然自己喂自己）')
need('staleWatching' in recheck, '补看用 staleWatching 防重复排（refresh 会被反复调用）')

# 9
need('openAccessibilitySettings()' in body_of_fn(main, 'override fun onCreate'),
     '状态胶囊点击走 openAccessibilitySettings')
openfn = body_of_fn(main, 'private fun openAccessibilitySettings()')
need('ACTION_ACCESSIBILITY_SETTINGS' in openfn, '跳系统无障碍列表页')
need('stale' in openfn, '只在 stale 时提示（已连接的用户不用被教做事）')
need('关掉' in openfn and '再' in openfn,
     '提示里说清动作是"关掉再打开"（只说"去开启"没用：开关本来就是开的）')
need('DETAILS_SETTINGS' not in openfn,
     '不再试详情页 —— 实测要 OPEN_ACCESSIBILITY_DETAILS_SETTINGS 系统权限，必抛')

# 10
need('warn' in body_of_fn(main, 'private fun styleChip'),
     'stale 用警示色（灰字看起来像"还没开，等下再说"）')

print()
if bad:
    print('  %d 项不通过 —— 「已授权，未连接」会重新变成不可自愈的状态。' % bad)
    sys.exit(1)
print('  全部通过：unbind→rebind 能自己回来，stale 会自己重看，胶囊知道该跳哪。')
