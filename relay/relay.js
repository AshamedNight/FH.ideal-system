#!/usr/bin/env node
/**
 * relay.js —— 分发用的模型中转。一个文件、零依赖、跑在哪都行。
 *
 * 存在的理由只有一条：**让真实 API Key 不出现在分发出去的手机里。**
 *
 * 客户端（App）里配的不是 key，而是"设备令牌"：
 *   真正发请求的是这个中转，它拿着 key 换成上游的 Authorization。
 * 所以成员设备解包、抓包、翻 SharedPreferences —— 都只能看到令牌，
 * 令牌只能换来"这台设备今天的额度"，换不来你的 key。
 *
 * 额度账本也在这里。成员设备改不了它：不在同一台机器上。
 *
 * 跑法（Termux / VPS / 电脑都一样）：
 *   UPSTREAM_KEY=sk-xxx node relay.js
 *
 * 常用环境变量：
 *   PORT          监听端口，默认 8021（对齐 Termux 上那套 0.0.0.0:8021 穿透）
 *   UPSTREAM      上游地址，默认 https://api.deepseek.com/v1
 *   UPSTREAM_KEY  上游真实 Key（**只有这里会出现**）
 *   SECRET        签发设备令牌的密钥，换一个等于让所有旧令牌失效
 *   DAILY_LIMIT   每台设备每日条数，默认 30
 *   AUTH_MODE     open   = 设备自己生成 id 即可用（本机自测）
 *                 pinned = 认一个内置在所有分发包里的「固定假 key」（分发省事）
 *                 signed = 必须由 `node relay.js issue <id>` 签发（能挡住改包刷设备）
 *   SHARED_KEY    pinned 模式的那个固定假 key。换一个 = 一键吊销所有已发出的包
 *   ADMIN_TOKEN   管理接口口令。**端口会被公网穿透映射出去时必须设**，见下方说明
 *   DATA          账本文件，默认 ./relay-data.json
 *
 * 公网入口只有门户那一个（端口 8787，隧道指向它），它按路径分流：
 *   /v1/beat /v1/incident /v1/update(/apk) /v1/quota  → 转给我（本文件）
 *   其它 /v1/*（含 /v1/chat/completions）            → 模型网关 7863
 * 也就是说：**分发版在公网聊天时，本文件的 chat 实现不参与**（它只在局域网 /
 * 本机直连 8021 时生效）。要改公网聊天行为，去改门户那一侧；改这里只影响直连场景。
 *
 * ⚠️ 穿透场景下「管理接口只认 127.0.0.1」是不够的：
 *   frp / natapp / cloudflared 这类隧道客户端就跑在本机，它转发进来的请求
 *   remoteAddress 看起来也是 127.0.0.1 —— 成员设备照样能调 /admin/quota 给自己提额。
 *   所以只要设了 ADMIN_TOKEN，管理接口改为「只认 X-Admin-Token」，不再看来源 IP。
 */
'use strict';

const http = require('http');
const https = require('https');
const crypto = require('crypto');
const fs = require('fs');
const path = require('path');
// 现场包里的树 + 日志尾很容易过 100KB，设备端用 GZIPOutputStream 压一遍再发。
// Node 的 http 不会自动解 Content-Encoding，必须自己 gunzip。
const zlib = require('zlib');

// 8021 而不是 8787：用户 Termux 上现成的穿透就是映射这个端口，别再让他改一遍配置。
const PORT = Number(process.env.PORT || 8021);
// 默认只听本机回环：之前默认 0.0.0.0 会让「什么都没设」的机器直接暴露在局域网/公网，
// 而 open 模式 + 无 ADMIN_TOKEN 在那种绑定下就是一台敞开的提额器。
// 要对外监听回到老行为，显式设 HOST=0.0.0.0（并设好 AUTH_MODE / ADMIN_TOKEN，否则下面拒绝启动）。
const HOST = process.env.HOST || '127.0.0.1';
const UPSTREAM = (process.env.UPSTREAM || 'https://api.deepseek.com/v1').replace(/\/+$/, '');
const UPSTREAM_KEY = process.env.UPSTREAM_KEY || '';
const SECRET = process.env.SECRET || '';
const SHARED_KEY = process.env.SHARED_KEY || '';
const ADMIN_TOKEN = process.env.ADMIN_TOKEN || '';
const DAILY_LIMIT = Number(process.env.DAILY_LIMIT || 30);
const AUTH_MODE = (process.env.AUTH_MODE || 'open').toLowerCase();

/**
 * 防「换 deviceId 刷号」的全局闸门（pinned / open 模式都生效；signed 模式另加签）。
 *
 * 为什么要有：pinned 模式下发的是**同一个固定假 key**，APK 一拆就能看到。
 * 拿到它的人随手编一个 deviceId 就是一台「新设备」，自动建档、白拿 30 条/天 ——
 * 没有全局上限的话，上游 Key 会被刷空、账本也会被撑爆。
 * 全局额度 429，新增设备限频及容量闸 403，改 env 可调：
 *   GLOBAL_DAILY_MAX        全体设备每天合计成功的请求数上限，0 = 不限
 *   NEW_DEV_PER_IP_HOUR     按「/24」子网每小时新增设备数上限，0 = 关闭
 *   MAX_DEVICES             账本里最多留多少台设备（优先淘汰空闲且无运营配置的旧档案），0 = 不限
 */
const GLOBAL_DAILY_MAX = Number(process.env.GLOBAL_DAILY_MAX ?? 3000);
const NEW_DEV_PER_IP_HOUR = Number(process.env.NEW_DEV_PER_IP_HOUR || 10);
const MAX_DEVICES = Number(process.env.MAX_DEVICES || 500);

/**
 * 「一台设备最多能占多少条/天」有一个硬顶：管理接口手动提额也不许超过它。
 * 不然提错一位就变成单机 10000 条/天，等于把全局闸门开个洞。
 * 真的需要更高，改 env DAILY_LIMIT 并重启（那是操作者**自觉**的行为，不是手滑）。
 */
const HARD_LIMIT = Math.max(DAILY_LIMIT * 10, 1000);
const DATA = process.env.DATA || path.join(__dirname, 'relay-data.json');
/** 心跳落盘目录。跟账本分开放：账本是整份重写，心跳是追加。 */
const REPORTS = process.env.REPORTS || path.join(__dirname, 'data');

/**
 * 应用内更新（2026-12-13）：放 APK 的目录。
 *
 * App 不直连 GitHub —— 手机能不能连 GitHub 是不确定的（国内网络、没挂代理），
 * 而中转本来就天天在连。所以「能生成回复」和「能拿到新版本」合成同一个前提，
 * 少一个变量。这台机器（Termux / 电脑）连一次就够，或者你手动把 APK 丢进来。
 */
const APK_DIR = process.env.APK_DIR || path.join(__dirname, 'apk');

/**
 * GitHub 仓库（`owner/name`）。配了它，中转会自己定时去 Releases 拉最新包。
 *
 * 不配也能用：把 `app-<versionCode>.apk` 和（可选）`update.json` 手动放进
 * [APK_DIR] 即可。这条自动通道只是省掉"人再下一次"。
 */
const GH_REPO = (process.env.GH_REPO || '').trim();

/** 多久去 GitHub 看一次（分钟）。默认 60：出包本来就不快，没必要查得勤。 */
const UPDATE_SYNC_MIN = Number(process.env.UPDATE_SYNC_MIN || 60);

/** 账本里只留最近几天，避免文件无限长。 */
const KEEP_DAYS = 3;

// 状态的三个时窗。判「活着」和判「在干活」是两件事，必须分开：
// 卡在等输入框的进程照样每分钟发心跳。
//
// **只此一份。** 单位是秒：`stateOf` 用它判，`/admin/api/devices` 原样发给面板，
// 面板照它画图例、照它决定什么时候把「多久没动」染黄。页面里再抄一份数字的话，
// 改了这里面板还按老值染黄 —— 而且是"看起来正常"的那种错，没人会发现。
const STATE_WINDOWS = { onlineSec: 3 * 60, silentSec: 30 * 60, stuckSec: 10 * 60 };

/** 发给面板的那一份（拷贝，别让页面改到常量）。 */
function stateWindows() {
  return {
    onlineSec: STATE_WINDOWS.onlineSec,
    silentSec: STATE_WINDOWS.silentSec,
    stuckSec: STATE_WINDOWS.stuckSec,
  };
}
// 单设备心跳文件：超过 256KB 才裁一次，留最近 2000 行
const BEAT_TRIM_BYTES = 256 * 1024;
const BEAT_KEEP_LINES = 2000;

// ------------------------------------------------------------------ 账本

/** @type {{devices: Record<string, {note?: string, limit?: number, days: Record<string, number>}>, day?: string, dayCount?: Record<string, number>}} */
let store = { devices: {} };

function loadStore() {
  try {
    store = JSON.parse(fs.readFileSync(DATA, 'utf8'));
    if (!store || !store.devices || typeof store.devices !== 'object' || Array.isArray(store.devices)
        || Object.values(store.devices).some(d => !d || !d.days || typeof d.days !== 'object' || Array.isArray(d.days))) {
      throw new Error('账本结构无效');
    }
    store.devices = Object.assign(Object.create(null), store.devices);
  } catch (e) {
    if (e.code !== 'ENOENT') throw new Error('账本读取失败，拒绝用空账本启动：' + e.message);
    store = { devices: Object.create(null) };
  }
}

function loadStoreOrExit() {
  try { loadStore(); } catch (e) {
    console.error('[relay] ' + e.message);
    process.exit(1);
  }
}

/**
 * 写账本：**先写 .tmp 再 rename 原子换**。
 *
 * 原来直接 writeFileSync(DATA, …)：写到一半断电 / 被 OOM 杀 / 进程被杀，
 * 文件就是半截 JSON —— 下次 loadStore 解析失败，「直接重置为空账本」，
 * 所有设备档案、短号计数、当天额度一起没了。rename 在同一文件系统上是原子的：
 * 要么还是旧账本、要么已是新账本，不会有「半个账本」这种状态。
 *
 * 心跳是高频小写入（每台每分钟一条），所以这里再加一层节流合并：
 * 50ms 内连续多次 saveStore，只落一次盘（store 本身已经是内存里的最新值，
 * 落盘早 50ms 晚 50ms 不影响语义；真怕进程猝死就自己调 flushStore 强制落）。
 */
let saveTimer = null;
const SAVE_COALESCE_MS = 50;
const SAVE_RETRY_MS = 5000;

function flushStore() {
  try {
    // 目录不存在时**必须先建**：否则 writeFileSync 抛 ENOENT，
    // 而 saveStore 是"失败了只打一行日志"的写法 —— 于是 nextNo 不会落盘，
    // 重启后短号从 #1 重新发，两台设备拿到同一个号，"永不复用"当场失效。
    ensureDir(path.dirname(DATA));
    const tmp = DATA + '.tmp';
    fs.writeFileSync(tmp, JSON.stringify(store, null, 2));
    fs.renameSync(tmp, DATA);
    return true;
  } catch (e) {
    console.error('[relay] 写账本失败：' + e.message);
    return false;
  }
}

function saveStore(delay = SAVE_COALESCE_MS) {
  if (saveTimer) return;
  saveTimer = setTimeout(() => {
    saveTimer = null;
    if (!flushStore()) saveStore(SAVE_RETRY_MS);
  }, delay);
  // 进程退出前把没落的那一份写完（SIGTERM/SIGINT 时）
  if (!process.__relayFlushHooked) {
    process.__relayFlushHooked = true;
    for (const sig of ['SIGINT', 'SIGTERM']) {
      process.on(sig, () => {
        if (saveTimer) clearTimeout(saveTimer);
        process.exit(flushStore() ? 0 : 1);
      });
    }
  }
}

/** 本地日期的 YYYY-MM-DD。用本地时区而不是 UTC —— 用户理解的"今天"是本地零点。 */
function dayKey(d) {
  const t = d || new Date();
  const p = (n) => String(n).padStart(2, '0');
  return `${t.getFullYear()}-${p(t.getMonth() + 1)}-${p(t.getDate())}`;
}

function trimDays(entry) {
  const keys = Object.keys(entry.days).sort();
  while (keys.length > KEEP_DAYS) delete entry.days[keys.shift()];
}

// Only admitted devices count. Each entry expires and rejected requests don't allocate entries.
const newDevByNet = new Map();
const NEW_DEV_WINDOW_MS = 3600 * 1000;
let lastNetSweep = 0;
function newDevNetKey(remoteIp) {
  const ip = String(remoteIp || '').replace(/^::ffff:/, '');
  return ip.includes(':') ? ip : ip.split('.').slice(0, 3).join('.');
}
function liveNewDevices(net, now) {
  const recent = (newDevByNet.get(net) || []).filter(at => now - at < NEW_DEV_WINDOW_MS);
  if (recent.length) newDevByNet.set(net, recent);
  else newDevByNet.delete(net);
  return recent;
}
function deviceActivity(d) { return Math.max(d.lastSeen || 0, d.lastChatAt || 0, d.admittedAt || 0); }
function ensureDeviceCapacity(id) {
  if (MAX_DEVICES <= 0 || store.devices[id]) return true;
  const ids = Object.keys(store.devices);
  const excess = ids.length + 1 - MAX_DEVICES;
  if (excess <= 0) return true;
  // Keep active reservations, today's usage and operator-owned entries intact.
  const victims = ids.filter(key => !inflightOf(key) && !usedToday(key) &&
      !store.devices[key].note && store.devices[key].limit === DAILY_LIMIT)
    .sort((a, b) => deviceActivity(store.devices[a]) - deviceActivity(store.devices[b]));
  if (victims.length < excess) return false;
  for (const key of victims.slice(0, excess)) delete store.devices[key];
  return true;
}
function admitDevice(id, remoteIp) {
  if (store.devices[id]) return deviceEntry(id);
  const now = Date.now();
  const net = remoteIp == null || NEW_DEV_PER_IP_HOUR <= 0 ? null : newDevNetKey(remoteIp);
  if (net !== null && now - lastNetSweep >= NEW_DEV_WINDOW_MS) {
    for (const key of newDevByNet.keys()) liveNewDevices(key, now);
    lastNetSweep = now;
  }
  const recent = net === null ? [] : liveNewDevices(net, now);
  if (net !== null && recent.length >= NEW_DEV_PER_IP_HOUR) return null;
  if (!ensureDeviceCapacity(id)) return null;
  const d = deviceEntry(id);
  if (net !== null) newDevByNet.set(net, [...recent, now]);
  return d;
}
function denyDevice(res) {
  return json(res, 403, { error: { type: 'device_rate_limited', message: '新增设备过于频繁或设备账本已满' } });
}

function deviceEntry(deviceId) {
  let d = store.devices[deviceId];
  const fresh = !d;
  if (fresh) {
    d = { note: '', limit: DAILY_LIMIT, days: {}, admittedAt: Date.now() };
    store.devices[deviceId] = d;
  }
  if (typeof d.limit !== 'number' || d.limit <= 0) d.limit = DAILY_LIMIT;
  if (!d.days) d.days = {};

  // 运行态字段统一兜底。没有初值时心跳日志会打出 `demo=undefined idle=undefineds`,
  // 那句话看起来像"设备没把这些字段传上来",实际只是这个键还没被写过 ——
  // 而日志是调不通时唯一能看的东西,不能让它说谎。
  if (typeof d.demo !== 'boolean') d.demo = false;
  if (typeof d.v !== 'string') d.v = '';
  if (typeof d.model !== 'string') d.model = '';
  if (typeof d.pkg !== 'string') d.pkg = '';
  for (const k of ['sent', 'fail', 'upFail', 'qlen', 'w', 'h', 'sdk', 'vc']) {
    if (typeof d[k] !== 'number') d[k] = 0;
  }
  // idleSec 是唯一**不兜 0** 的字段。它表示「距离最后一次成功发出多久」，
  // 一台还没发出过任何一条的设备，"没有值"才是真话；兜 0 会被读成
  // 「刚刚发过」—— 面板和日志都看不出「这台还没动过」。
  if (d.idleSec === undefined) d.idleSec = null;

  // 短号在**建档的唯一入口**发，而不是只在 /v1/beat 里发。
  // 否则「只调模型、还没升级到带心跳那版」的旧包会在面板上显示成 #00 ——
  // 那看起来像一个号码，其实不是，而且它和"新设备"分不开。
  const needNo = !(typeof d.no === 'number' && d.no > 0);
  ensureNo(d);
  // 新建设备/刚发号是**低频但必须立刻落盘**的事：短号「永不复用」全靠它。
  // 走 50ms 节流的话，刚发完号进程就被杀会丢掉 nextNo —— 下次从 #1 重新发。
  // 所以这里 flushStore 立即写（原子 rename），不节流。
  if ((fresh || needNo) && !flushStore()) saveStore();
  return d;
}

function usedToday(deviceId) {
  const d = store.devices[deviceId];
  return d ? Number(d.days[dayKey()] || 0) : 0;
}

/** 全局当日已成功调用数（所有设备合计），跨天自动归零。 */
function globalUsedToday() {
  const k = dayKey();
  if (!store.dayCount || store.dayCount.day !== k) return 0;
  return Number(store.dayCount.n || 0);
}
function bumpGlobalToday(delta) {
  const k = dayKey();
  if (!store.dayCount || store.dayCount.day !== k) store.dayCount = { day: k, n: 0 };
  store.dayCount.n = Math.max(0, Number(store.dayCount.n || 0) + delta);
}

/** 在途预占表：deviceId -> 尚未回来的请求数。用来堵「先查后加」的并发窗口。 */
const inflight = new Map();
/** 全局在途数（GLOBAL_DAILY_MAX 用；与 inflight 同步增减）。 */
let globalInflight = 0;
function inflightOf(deviceId) {
  return inflight.get(deviceId) || 0;
}
function addInflight(deviceId, delta) {
  const n = Math.max(0, inflightOf(deviceId) + delta);
  if (n === 0) inflight.delete(deviceId); else inflight.set(deviceId, n);
  return n;
}

function limitOf(deviceId) {
  const d = store.devices[deviceId];
  return d && typeof d.limit === 'number' && d.limit > 0 ? d.limit : DAILY_LIMIT;
}

// ------------------------------------------------------------ 设备档案 / 心跳

function ensureDir(p) {
  try {
    fs.mkdirSync(p, { recursive: true });
  } catch (_) {}
}

// ---------------------------------------------------------- 现场包（incident）

/**
 * 出错才走这条路。**正常运行的设备一辈子不往这个目录写东西。**
 *
 * 为什么必须「失败那一瞬间抓」而不是「把日志传上来再找」：
 * 树会被下一次渲染改掉、输入框会被平台清空、气泡会滚出去 —— 事后拼不回来。
 * 心跳能回答「它还活着吗」，只有现场包能回答「它到底坏在哪」。
 *
 * 规模控制（不做的话一台设备循环报错就能把磁盘写满、把面板刷爆）：
 *  - 同 code + 同 msg 24 小时内最多 3 条 → 超出只计数（incDropped），不落盘
 *  - 单设备每天最多 50 条
 *  - 单设备最多留 200 个包，超了删最旧的
 */
const INCIDENTS = path.join(REPORTS, 'incidents');
const INC_INDEX = path.join(INCIDENTS, 'index.jsonl');
const INC_MAX_BYTES = 256 * 1024;
const INC_KEEP_PER_DEV = 200;
const INC_SAME_24H = 3;
const INC_PER_DAY = 50;

/**
 * code → 一句人话。
 *
 * 面板上「当前问题」那一列必须能直接看懂 —— 只给 `SEND_NO_EFFECT` 的话，
 * 排查时还得回头查表，而人只有在半夜被叫起来时才发现这一点。
 * 码本身仍然要显示：它是跨版本稳定的，人话会改。
 */
const INC_LABEL = {
  CRASH: '进程崩溃了',
  SEND_NO_EFFECT: '点了发送没上屏',
  FILL_TIMEOUT: '填不进输入框',
  READ_EMPTY: '读不到消息',
  NO_ACCESSIBILITY: '读屏服务掉了',
  LLM_ERROR: '模型报错',
  DEMO_STOP: '演示停了',
  TARGET_LOST: '切不回目标应用',
};

function incLabel(code) {
  return INC_LABEL[code] || (code ? String(code) : '未知问题');
}

/** devId 会来自请求体/查询串并且要拼进路径，必须挡住 `../`。 */
function safeId(s) {
  return String(s || '').replace(/[^A-Za-z0-9_.-]/g, '').slice(0, 64) || 'unknown';
}

function incidentDir(devId) {
  return path.join(INCIDENTS, safeId(devId));
}

/** 读整条索引。索引只留摘要（几百字节一行），几千行也就是几十 KB。 */
function readIncidentIndex() {
  try {
    return fs
      .readFileSync(INC_INDEX, 'utf8')
      .split('\n')
      .filter(Boolean)
      .map((l) => {
        try {
          return JSON.parse(l);
        } catch (_) {
          return null;
        }
      })
      .filter(Boolean);
  } catch (_) {
    return []; // 还没有任何现场包：空目录不是错误
  }
}

/** 时间戳给人看：20261211-111530。排序和肉眼对照都靠它。 */
function stamp(d) {
  const p = (n) => String(n).padStart(2, '0');
  return (
    `${d.getFullYear()}${p(d.getMonth() + 1)}${p(d.getDate())}-` +
    `${p(d.getHours())}${p(d.getMinutes())}${p(d.getSeconds())}`
  );
}

/**
 * 收一条现场包。
 *
 * @returns {{ok: boolean, id?: string, suppressed?: boolean, reason?: string}}
 *   suppressed 也是 200：设备端不该因为"服务端嫌它重复"而重试，
 *   但它必须知道自己这条没被存下来。
 */
function saveIncident(devId, d, body) {
  const now = Date.now();
  const code = String(body.code || '').slice(0, 40) || 'UNKNOWN';
  const msg = String(body.msg || '').slice(0, 300);

  const mine = readIncidentIndex().filter((x) => x.dev === devId);
  const today = dayKey(new Date(now));
  if (mine.filter((x) => dayKey(new Date(x.at)) === today).length >= INC_PER_DAY) {
    d.incDropped = (Number(d.incDropped) || 0) + 1;
    return { ok: true, suppressed: true, reason: '这台今天已经报满 ' + INC_PER_DAY + ' 条' };
  }
  // 同 code 同 msg 的重复：同一个故障每 60 秒报一次，一天就是 1440 条，
  // 而它们说的是同一件事。只留前 3 条，其余计数。
  const same = mine.filter(
    (x) => x.code === code && x.msg === msg && now - x.at < 24 * 3600 * 1000,
  ).length;
  if (same >= INC_SAME_24H) {
    d.incDropped = (Number(d.incDropped) || 0) + 1;
    return { ok: true, suppressed: true, reason: '同样的错误 24 小时内已报 ' + same + ' 次' };
  }

  const id = `${stamp(new Date(now))}-${Math.random().toString(36).slice(2, 6)}`;
  // 现场包再大也不许无上限写盘：树 + 日志尾很容易过 100KB。
  // 超了先砍最长的那个字段（通常是 tree），保留 code/msg/stack 这些判因要用的。
  let pack = body;
  let raw = JSON.stringify(pack);
  if (Buffer.byteLength(raw, 'utf8') > INC_MAX_BYTES) {
    pack = Object.assign({}, body);
    pack.tree = String(pack.tree || '').slice(0, 20000);
    pack.log = (Array.isArray(pack.log) ? pack.log : []).slice(-50);
    raw = JSON.stringify(pack);
    if (Buffer.byteLength(raw, 'utf8') > INC_MAX_BYTES) {
      pack.tree = '';
      pack.log = (pack.log || []).slice(-20);
      raw = JSON.stringify(pack);
    }
  }

  const dir = incidentDir(devId);
  ensureDir(dir);
  try {
    // 先删最旧的，再写新的：反过来的话，写成功但删失败会让目录慢慢胀满。
    const files = fs.readdirSync(dir).filter((f) => f.endsWith('.json')).sort();
    while (files.length >= INC_KEEP_PER_DEV) {
      const old = files.shift();
      try {
        fs.unlinkSync(path.join(dir, old));
      } catch (_) {}
    }
    fs.writeFileSync(path.join(dir, `${id}.json`), raw);
  } catch (e) {
    console.error('[incident] 写包失败 id=' + devId + '：' + e.message);
    return { ok: false, reason: '服务端写盘失败' };
  }

  const entry = {
    id,
    dev: devId,
    no: Number(d.no) || 0,
    code,
    msg,
    at: now,
    v: String(body.v || d.version || '').slice(0, 24),
    model: String(body.model || d.model || '').slice(0, 40),
    demo: !!body.demo,
  };
  try {
    ensureDir(INCIDENTS);
    fs.appendFileSync(INC_INDEX, JSON.stringify(entry) + '\n');
  } catch (e) {
    // 索引写失败不影响包本身：详情还能按 id 打开，只是列表里少一条。
    console.error('[incident] 写索引失败：' + e.message);
  }

  d.lastInc = { id, code, msg: msg.slice(0, 120), at: now };
  d.incCount = (Number(d.incCount) || 0) + 1;
  saveStore();
  return { ok: true, id };
}

/**
 * 设备短号：**服务端发**，第一次见到就发，永不复用。
 *
 * 为什么不能由客户端自报：pinned 模式下令牌是 `<deviceId>.<SHARED_KEY>`，
 * deviceId 是客户端生成的、能被复制。两台机都自称 #03，历史、额度、报错就缠在一起。
 * 为什么退役不退号：否则会出现「#07 上周是老王、这周是小李」，历史对不上人。
 */
function ensureNo(d) {
  if (typeof d.no === 'number' && d.no > 0) return d.no;
  const n = Number(store.nextNo || 1);
  d.no = n;
  store.nextNo = n + 1;
  return n;
}

function beatFile(deviceId) {
  return path.join(REPORTS, 'devices', deviceId, 'beat.jsonl');
}

/**
 * 一条心跳 = 一行 JSON。
 *
 * 追加而不是整份重写：心跳是高频小写入，塞进账本会让每次 saveStore 都重写整份 JSON，
 * 几十台设备时写放大到不可接受，而且一次写坏就丢全部额度账。
 */
function appendBeat(deviceId, obj) {
  const f = beatFile(deviceId);
  ensureDir(path.dirname(f));
  try {
    fs.appendFileSync(f, JSON.stringify(obj) + '\n');
    if (fs.statSync(f).size > BEAT_TRIM_BYTES) {
      const lines = fs.readFileSync(f, 'utf8').split('\n').filter(Boolean);
      fs.writeFileSync(f, lines.slice(-BEAT_KEEP_LINES).join('\n') + '\n');
    }
  } catch (e) {
    console.error('[relay] 写心跳失败：' + e.message);
  }
}

/** 本地零点。用户理解的「今天」是本地零点，不是 UTC —— 差 8 小时会让"今日"多算或少算半天。 */
function startOfToday(now) {
  const t = new Date(now || Date.now());
  t.setHours(0, 0, 0, 0);
  return t.getTime();
}

/**
 * 一次计数增量。`cur < prev` 只可能一个原因：**新进程**（计数器从头开始）。
 *
 * 这一格是整个健康度的地基：`sent/fail` 是**本进程启动以来**的累计，
 * 低端机一天被回收几次就归零几次。直接取最后一条，面板会出现
 * 「今天发了 3 条」而实际发了 400 条 —— 而且它看起来完全正常。
 */
function beatStep(cur, prev) {
  if (typeof cur !== 'number' || !isFinite(cur)) return 0;
  if (typeof prev !== 'number' || !isFinite(prev) || cur < prev) return cur;
  return cur - prev;
}

/**
 * 今日「发了多少 / 失败多少」= 心跳里 sent/fail 的**增量累加**。
 *
 * 为什么要读 beat.jsonl 而不是取设备最后一条心跳：见 beatStep 的注释。
 * 今日零点之前的心跳只用来定基准（不算增量），否则今天第一条会把昨天的也算进来。
 *
 * 已知取舍：文件被裁到 2000 行之后，更早的基准会丢 —— 那时今天第一条会按
 * 「新进程」累加整段，数字**偏大**。1440 条/天 × 200B ≈ 288KB 才触发裁切，
 * 且裁切只保留最后 2000 行，正常一天到不了。宁可偶尔偏大，也不要偏小：
 * 偏大只是难看，偏小会让人以为「今天没出活」。
 */
function todayCounters(deviceId, since, until) {
  let lines;
  try {
    lines = fs.readFileSync(beatFile(deviceId), 'utf8').split('\n');
  } catch (_) {
    return { sent: 0, fail: 0, beats: 0, lastAt: 0 };
  }
  const end = Number.isFinite(until) ? until : Infinity;
  let sent = 0, fail = 0, beats = 0, lastAt = 0;
  let prevSent, prevFail;
  for (const ln of lines) {
    if (!ln) continue;
    let b;
    try { b = JSON.parse(ln); } catch (_) { continue; }
    const at = Number(b.at) || 0;
    if (at >= end) continue; // 不 break：宁可多读几行，也不要因为一条乱序心跳把整段漏掉
    if (at < since) {
      // 只当基准，不计增量
      if (typeof b.sent === 'number') prevSent = b.sent;
      if (typeof b.fail === 'number') prevFail = b.fail;
      continue;
    }
    beats++;
    if (at > lastAt) lastAt = at;
    sent += beatStep(b.sent, prevSent);
    fail += beatStep(b.fail, prevFail);
    if (typeof b.sent === 'number') prevSent = b.sent;
    if (typeof b.fail === 'number') prevFail = b.fail;
  }
  return { sent, fail, beats, lastAt };
}

/**
 * 健康度：**按机型分组**。
 *
 * 为什么必须按机型：同一条代码在 1080 那台上一条不失败、在 720 那台上天天失败。
 * 混在一起看总数只会得出「成功率 97%，还行」，而那一台其实是 0%。
 * 分组之后，第一行就是答案：这台机型失败率最高、最差的那台是 #07。
 *
 * `worst` 按「失败次数」排，不按失败率 —— 只试了 1 次失败 1 次（100%）的机器
 * 不如试了 200 次失败 30 次的机器值得看。两者都在行里，不二选一。
 */
function healthGroups(now) {
  const since = startOfToday(now);
  const incByDev = {};
  for (const row of readIncidentIndex()) {
    const at = Number(row.at) || 0;
    if (at >= since && row.dev) incByDev[row.dev] = (incByDev[row.dev] || 0) + 1;
  }
  const byModel = {};
  for (const id of Object.keys(store.devices)) {
    const d = store.devices[id];
    const c = todayCounters(id, since);
    const model = String(d.model || '').trim() || '未知机型';
    const g = byModel[model] || (byModel[model] = {
      model, devices: 0, sent: 0, fail: 0, inc: 0, items: [],
    });
    const row = {
      no: Number(d.no) || 0,
      note: d.note || '',
      id,
      sent: c.sent,
      fail: c.fail,
      inc: incByDev[id] || 0,
      lastAt: c.lastAt,
    };
    g.devices++;
    g.sent += row.sent;
    g.fail += row.fail;
    g.inc += row.inc;
    g.items.push(row);
  }
  const groups = Object.keys(byModel).map((k) => {
    const g = byModel[k];
    const tries = g.sent + g.fail;
    g.tries = tries;
    // 一次都没试过时 rate 是 null 不是 0：0 会被读成「零失败，很健康」，
    // 而真值是「今天它还没干过活」——这两件事处置完全不同。
    g.rate = tries > 0 ? g.fail / tries : null;
    g.items.sort((a, b) => (b.fail - a.fail) || (b.inc - a.inc) || (a.no - b.no));
    g.worst = g.items[0] || null;
    delete g.items;
    return g;
  });
  groups.sort((a, b) => (b.rate === null ? -1 : b.rate) - (a.rate === null ? -1 : a.rate)
    || b.devices - a.devices);
  const totals = { devices: 0, sent: 0, fail: 0, inc: 0, tries: 0 };
  for (const g of groups) {
    totals.devices += g.devices;
    totals.sent += g.sent;
    totals.fail += g.fail;
    totals.inc += g.inc;
    totals.tries += g.tries;
  }
  totals.rate = totals.tries > 0 ? totals.fail / totals.tries : null;
  return { since, groups, totals };
}

/**
 * 每日汇总（**只算昨天那一整天**，本地面零点对齐）。
 *
 * 为什么单独一个接口，而不是让页面拿 /admin/api/devices 自己算：
 * 「昨天发了多少」必须读每台的心跳文件并按时窗截断 —— 那是服务端才有的东西。
 * 让页面自己拼，就得把 100 台的 beat 全塞进浏览器。
 *
 * 取舍：不发邮件，只在面板顶部显示一条。邮件通道留了位置（store.mail），
 * 真要接的时候只需要一个 SMTP，不用改这一页。
 */
function digestOf(now) {
  const t = new Date(now || Date.now());
  t.setHours(0, 0, 0, 0);
  const dayEnd = t.getTime();
  const dayStart = dayEnd - 24 * 3600 * 1000;
  const day = dayKey(new Date(dayStart));

  let sent = 0, fail = 0;
  let active = 0;
  for (const id of Object.keys(store.devices)) {
    const c = todayCounters(id, dayStart, dayEnd);
    sent += c.sent;
    fail += c.fail;
    if (c.beats > 0) active++;
  }

  const byDev = {};
  const byCode = {};
  let inc = 0;
  for (const row of readIncidentIndex()) {
    const at = Number(row.at) || 0;
    if (at < dayStart || at >= dayEnd || !row.dev) continue;
    inc++;
    byDev[row.dev] = (byDev[row.dev] || 0) + 1;
    const code = row.code || 'UNKNOWN';
    const c = byCode[code] || (byCode[code] = { code, label: incLabel(code), count: 0 });
    c.count++;
  }
  const codes = Object.keys(byCode).map((k) => byCode[k])
    .sort((a, b) => b.count - a.count);

  const mail = store.mail || {};
  return {
    now: Date.now(),
    day,
    window: { start: dayStart, end: dayEnd },
    devices: Object.keys(store.devices).length,
    active,
    sent,
    fail,
    inc,
   // 「几台有错」是去重后的设备数：一台连报 3 次不是 3 台。
    badDevices: Object.keys(byDev).length,
    codes,
    // 邮件只**存**不发：做到哪一步要让人一眼看见，不能让人以为填了就会收到信。
    mail: {
      email: typeof mail.email === 'string' ? mail.email : '',
      savedAt: Number(mail.at) || 0,
      connected: false,
    },
  };
}

/**
 * 五种状态，没有一种是空白 —— 「看不到」本身必须是一种状态，否则会被当成正常。
 *
 * never  有档案、从没心跳过  → 装了没启用（M3 的 firstRun 回执会把它点亮）
 * ok     心跳 3 分钟内
 * stuck  心跳新鲜但 idleSec 超阈值 —— 活着，不干活。这条最容易被漏掉：
 *        APP 卡在等输入框时照样每分钟发心跳，只看心跳会全绿。
 */
function stateOf(d, now) {
  if (!d || !d.lastSeen) return 'never';
  const ageSec = (now - d.lastSeen) / 1000;
  const W = STATE_WINDOWS;
  if (ageSec > W.silentSec) return 'lost';
  if (ageSec > W.onlineSec) return 'silent';
  // 「卡住」只判演示中的设备。非演示时 idleSec 大是**正常**的 ——
  // 一上午没有新消息，它就是没动过，那时我们分不清"闲着"和"卡住"，
  // 硬判会把所有安静的设备染黄。演示是明确"应该一直在动"的场景，才判得准。
  //
  // idleSec=null（这台/这进程还没成功发出过一条）同样算卡住：
  // 原来 null 直接放行，开着演示却一条都发不出去的设备会一直显示「在线」。
  // 刚打开演示的头 stuckSec 秒（demoSince）留宽限，避免刚点开始就变黄。
  if (d.demo && d.idleSec === null && (!d.demoSince || now - d.demoSince > W.stuckSec)) return 'stuck';
  if (d.demo && d.idleSec !== null && Number(d.idleSec) > W.stuckSec) return 'stuck';
  return 'ok';
}

// ------------------------------------------------------------------ 令牌

/**
 * 设备令牌 = `<deviceId>.<凭证>`。凭证随 AUTH_MODE 变：
 *
 *   open   —— 无凭证，裸 deviceId。本机自测用，任何人知道地址就能刷。
 *   pinned —— 凭证就是 SHARED_KEY，一个编译进所有分发包的「固定假 key」。
 *             App 里 deviceId 首次启动自动生成、隐藏、不可改，用户只看到「已授权」。
 *             好处是分发出去不用逐台签发；换 SHARED_KEY 等于一键吊销全部旧包。
 *   signed —— 凭证是 HMAC(SECRET, deviceId)。改包刷不出新设备，最严，但要逐台签发。
 *
 * 三种模式**都按 deviceId 分账**，所以「单独给某台设备调额」始终成立。
 */
function sign(deviceId) {
  return crypto.createHmac('sha256', SECRET).update(deviceId).digest('hex').slice(0, 32);
}

function issueToken(deviceId) {
  return `${deviceId}.${AUTH_MODE === 'pinned' ? SHARED_KEY : sign(deviceId)}`;
}

function bearer(req) {
  const h = req.headers['authorization'] || '';
  const m = /^Bearer\s+(.+)$/i.exec(h.trim());
  return m ? m[1].trim() : '';
}

/** 常量时间比较，长度不等也要走一遍，别用 === 提前返回。 */
function safeEqual(a, b) {
  const ba = Buffer.from(String(a));
  const bb = Buffer.from(String(b));
  if (ba.length !== bb.length) return false;
  return crypto.timingSafeEqual(ba, bb);
}

/** @returns {string|null} 通过校验的设备 id，或 null */
function deviceFromToken(token) {
  if (!token) return null;
  const i = token.indexOf('.');
  const id = i < 0 ? token : token.slice(0, i);
  const sig = i < 0 ? '' : token.slice(i + 1);

  // 设备 id 由 App 生成，限定成短的安全字符，避免拼进日志/文件名出问题
  if (!/^[A-Za-z0-9_-]{6,32}$/.test(id)) return null;

  if (AUTH_MODE === 'open') return id;
  if (AUTH_MODE === 'pinned') {
    // 固定假 key 只挡「地址传出去被路人捡到」，不挡拿到 APK 的人反编译 ——
    // 那属于 signed 模式的职责，README 里说清楚，别让人误以为这是加密。
    if (!SHARED_KEY || !sig) return null;
    return safeEqual(sig, SHARED_KEY) ? id : null;
  }
  if (!SECRET || !sig) return null;
  const want = sign(id);
  return safeEqual(sig, want) ? id : null;
}

// ------------------------------------------------------------------ 转发

function forward(payload, cb) {
  let u;
  try {
    u = new URL(UPSTREAM + '/chat/completions');
  } catch (e) {
    return cb(new Error('UPSTREAM 地址不合法：' + UPSTREAM));
  }
  const lib = u.protocol === 'https:' ? https : http;
  const body = Buffer.from(JSON.stringify(payload));

  const req = lib.request(
    {
      hostname: u.hostname,
      port: u.port || (u.protocol === 'https:' ? 443 : 80),
      path: u.pathname + u.search,
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        'Content-Length': body.length,
        // 真实 Key 只在这一行出现，而且不出这台机器
        Authorization: `Bearer ${UPSTREAM_KEY}`,
      },
      timeout: 60000,
    },
    (res) => {
      const chunks = [];
      res.on('data', (c) => chunks.push(c));
      res.on('end', () => cb(null, res.statusCode || 502, Buffer.concat(chunks)));
      res.on('error', cb);
      res.on('close', () => { if (!res.complete) cb(new Error('上游回复中断')); });
    }
  );
  req.on('timeout', () => req.destroy(new Error('上游超时')));
  req.on('error', (e) => cb(e));
  req.write(body);
  req.end();
}

// ------------------------------------------------------------------ HTTP

function json(res, code, obj, extraHeaders) {
  const s = Buffer.from(JSON.stringify(obj));
  res.writeHead(code, Object.assign(
    { 'Content-Type': 'application/json; charset=utf-8', 'Content-Length': s.length },
    extraHeaders || {}
  ));
  res.end(s);
}

// ------------------------------------------------------------------ 应用内更新
//
// 一个目录 + 一个接口，就够把所有设备从旧版拉到新版。设计要点：
//   · **中转给完整信息**（code / name / size / sha256），设备端只负责比较和校验。
//     反过来（设备自己去 GitHub 查）等于把"能不能连 GitHub"这个变量
//     摊到每一台手机上 —— 那正是这套东西要消掉的东西；
//   · 文件从本地磁盘流式吐出。设备**永远不直连 GitHub**；
//   · `update.json` 可选：没有就从文件名 `app-<code>.apk` 里取版本号。
//     少一个必须维护的文件，就少一处「改了 APK 忘了改 json」。

/** 本地 APK 信息缓存（按 文件+大小+修改时间 失效）。sha256 每次算要读 1.7MB。 */
let apkCache = { key: '', info: null };

/** 目录里所有 .apk，按「文件名里的版本号」倒序（没有编号的排在最后、按修改时间）。 */
function apkFileList() {
  let names = [];
  try {
    names = fs.readdirSync(APK_DIR);
  } catch (_) {
    return [];
  }
  const out = [];
  names.forEach((f) => {
    if (!/\.apk$/i.test(f)) return;
    const full = path.join(APK_DIR, f);
    let st;
    try {
      st = fs.statSync(full);
    } catch (_) {
      return;
    }
    if (!st.isFile() || st.size <= 0) return;
    const m = /(\d+)\.apk$/i.exec(f);
    out.push({ file: full, name: f, size: st.size, mtime: st.mtimeMs || st.mtime.getTime(), code: m ? Number(m[1]) : 0 });
  });
  out.sort((a, b) => (b.code - a.code) || (b.mtime - a.mtime));
  return out;
}

function readUpdateJson() {
  try {
    const raw = fs.readFileSync(path.join(APK_DIR, 'update.json'), 'utf8');
    const o = JSON.parse(raw);
    return o && typeof o === 'object' && !Array.isArray(o) ? o : {};
  } catch (_) {
    return {};
  }
}

function sha256File(file) {
  try {
    return crypto.createHash('sha256').update(fs.readFileSync(file)).digest('hex');
  } catch (_) {
    return '';
  }
}

/**
 * update.json 的「戳」（大小+修改时间）。空串 = 没有这个文件。
 *
 * 必须进缓存键：只按 APK 判失效的话，改完 update.json（改的是说明文字，
 * 包没换）会一直拿到旧的 name/notes —— 现场表现是"我明明改了说明，
 * 设备上还是旧的"，而重启中转才恢复，最难联想到缓存。
 */
function apkJsonStamp() {
  try {
    const st = fs.statSync(path.join(APK_DIR, 'update.json'));
    return st.size + '@' + Math.round(st.mtimeMs || st.mtime.getTime());
  } catch (_) {
    return 'none';
  }
}

/**
 * 当前该发的那个包。
 *
 * 版本号以**文件名**为准（`app-<code>.apk`）：CI 生成的文件名和 update.json
 * 里的 code 是同一次构建出来的，但只有文件名是"这个包本身"的属性 ——
 * json 可能还留着上一次的内容（尤其手改的时候）。
 */
function buildUpdateInfo() {
  const list = apkFileList();
  if (!list.length) return null;
  const local = list[0];
  const key = local.file + '|' + local.size + '|' + Math.round(local.mtime) + '|' + apkJsonStamp();
  if (apkCache.key === key && apkCache.info) return apkCache.info;

  const meta = readUpdateJson();
  const code = local.code > 0 ? local.code : (Number(meta.code) || 0);
  // meta 里的 sha256 只在**它说的就是当前这个文件**时才信；
  // 否则自己算 —— 手放进去的包旁边可能还躺着上次的 json。
  const metaHash = String(meta.sha256 || '').trim().toLowerCase();
  const metaFile = String(meta.file || '').trim();
  const hash = (metaFile && metaFile === local.name && /^[0-9a-f]{64}$/.test(metaHash))
    ? metaHash
    : sha256File(local.file);

  const info = {
    code,
    name: String(meta.name || '').trim() || ('code ' + code),
    size: local.size,
    sha256: hash,
    // 相对路径：同一个 update.json 在穿透域名 / 局域网 IP / 127.0.0.1
    // 三种访问方式下都对。设备端会把它拼到自己的更新地址上。
    url: '/v1/update/apk',
    notes: String(meta.notes || '').trim(),
    publishedAt: Number(meta.publishedAt) || Math.round(local.mtime),
  };
  apkCache = { key, info };
  console.log('[update] 当前分发 code=' + code + ' ' + local.name + ' ' + local.size + 'B');
  return info;
}

/** 把 APK 流式发出去。 */
function serveApk(req, res) {
  const list = apkFileList();
  if (!list.length) {
    return json(res, 404, { error: { message: '中转上还没有 APK（把 app-<versionCode>.apk 放进 ' + APK_DIR + '）' } });
  }
  const local = list[0];
  let st;
  try {
    st = fs.statSync(local.file);
  } catch (e) {
    return json(res, 404, { error: { message: 'APK 读不到：' + e.message } });
  }
  // 2026-12-22：下载页点「下载最新版」弹出的是「打开」已装旧版，不是下载新包。
  // 浏览器直接打开 /v1/update/apk 时没有 Content-Disposition 会被当成可展示内容；
  // 文件名也没有 .apk 后缀。显式按附件下发，名字用当前包名（app-<code>.apk）。
  const dlName = String(local.name || ('app-' + (local.code || 'latest') + '.apk'))
    .replace(/[^A-Za-z0-9._-]/g, '_');
  res.writeHead(200, {
    'Content-Type': 'application/vnd.android.package-archive',
    'Content-Length': st.size,
    'Content-Disposition': `attachment; filename="${dlName}"`,
    // 不缓存：同一个 versionCode 可能被重出包覆盖（改完 assets 再打一次）
    'Cache-Control': 'no-store',
    'X-Apk-Code': String(local.code || 0),
  });
  const rs = fs.createReadStream(local.file);
  rs.on('error', () => {
    try {
      res.destroy();
    } catch (_) {}
  });
  rs.pipe(res);
  console.log('[update] 下发 APK ' + local.name + ' ' + st.size + 'B');
}

/**
 * 从 GitHub Release 拉一个文件到本地（跟随 302）。
 *
 * GitHub 的 `.../releases/latest/download/<asset>` 会跳两次才到真正的
 * objects.githubusercontent.com —— 不跟跳转就只能拿到 302 的空白 body。
 */
function ghDownload(url, dest, cb) {
  const go = (u, hops) => {
    if (hops > 5) return cb(new Error('跳转太多次'));
    https.get(u, { headers: { 'User-Agent': 'autoreply-relay' } }, (r) => {
      if (r.statusCode >= 300 && r.statusCode < 400 && r.headers.location) {
        r.resume();
        return go(r.headers.location, hops + 1);
      }
      if (r.statusCode !== 200) {
        r.resume();
        return cb(new Error('HTTP ' + r.statusCode));
      }
      const tmp = dest + '.part';
      const ws = fs.createWriteStream(tmp);
      let got = 0;
      r.on('data', (b) => {
        got += b.length;
      });
      r.pipe(ws);
      ws.on('finish', () => {
        try {
          fs.renameSync(tmp, dest);
        } catch (e) {
          return cb(e);
        }
        cb(null, got);
      });
      ws.on('error', (e) => {
        try {
          fs.unlinkSync(tmp);
        } catch (_) {}
        cb(e);
      });
    }).on('error', cb);
  };
  go(url, 0);
}

/**
 * 去 GitHub 看一眼有没有新的正式包，有就拉下来。
 *
 * 失败**绝不影响转发**：这条链路是锦上添花，连不上 GitHub 只是"这次没同步"，
 * 本地已有的包照样能发。所以所有错误都只打一行日志。
 */
function syncFromGitHub() {
  if (!GH_REPO) return;
  try {
    fs.mkdirSync(APK_DIR, { recursive: true });
  } catch (_) {}
  const metaTmp = path.join(APK_DIR, 'update.json.part');
  ghDownload('https://github.com/' + GH_REPO + '/releases/latest/download/update.json', metaTmp, (err) => {
    if (err) {
      console.log('[update] 拉 update.json 失败：' + err.message + '（本地已有的包不受影响）');
      return;
    }
    let meta;
    try {
      meta = JSON.parse(fs.readFileSync(metaTmp, 'utf8'));
    } catch (e) {
      try {
        fs.unlinkSync(metaTmp);
      } catch (_) {}
      console.log('[update] update.json 不是合法 JSON：' + e.message);
      return;
    }
    const code = Number(meta.code) || 0;
    const list = apkFileList();
    const localCode = list.length ? list[0].code : 0;
    if (code <= 0) {
      try {
        fs.unlinkSync(metaTmp);
      } catch (_) {}
      console.log('[update] update.json 没有 code 字段，跳过');
      return;
    }
    if (localCode >= code) {
      try {
        fs.unlinkSync(metaTmp);
      } catch (_) {}
      console.log('[update] 已是最新（本地 ' + localCode + ' / 远端 ' + code + '）');
      return;
    }
    const asset = String(meta.asset || 'app-release.apk').trim() || 'app-release.apk';
    const dest = path.join(APK_DIR, 'app-' + code + '.apk');
    ghDownload('https://github.com/' + GH_REPO + '/releases/latest/download/' + asset, dest, (e2, got) => {
      if (e2) {
        console.log('[update] 拉 APK 失败：' + e2.message);
        return;
      }
      // APK 到位之后才写 json：反过来的话，那一小段时间里
      // buildUpdateInfo 会拿 code 去指一个还没下完的文件。
      meta.code = code;
      meta.asset = asset;
      meta.file = 'app-' + code + '.apk';
      try {
        fs.writeFileSync(path.join(APK_DIR, 'update.json'), JSON.stringify(meta, null, 2));
      } catch (e) {
        console.log('[update] 写 update.json 失败：' + e.message);
      }
      apkCache = { key: '', info: null };
      console.log('[update] 已同步 code=' + code + ' ' + got + 'B → ' + dest);
    });
  });
}

/** 只允许本机调用：管理接口不该暴露给成员设备。 */
function isLocal(req) {
  const a = req.socket.remoteAddress || '';
  return a === '127.0.0.1' || a === '::1' || a === '::ffff:127.0.0.1';
}

/**
 * 管理接口鉴权。
 *
 * 没设 ADMIN_TOKEN 时保持老行为（只认 127.0.0.1），本机自测不用改命令。
 * 一旦设了，就**只认口令、完全不看 IP** —— 因为穿透客户端转发进来的请求
 * remoteAddress 也是 127.0.0.1，光看 IP 等于没锁。
 */
function adminAllowed(req) {
  if (!ADMIN_TOKEN) return isLocal(req);
  return safeEqual(req.headers['x-admin-token'] || '', ADMIN_TOKEN);
}

/** 管理接口统一拒绝文案，不给探测者提示「到底差在哪」。 */
function denyAdmin(res) {
  return json(res, 403, { error: '管理接口未授权' });
}

function readBody(req, res, cb) {
  const chunks = [];
  let size = 0;
  let finished = false;
  req.on('data', c => {
    if (finished) return;
    size += c.length;
    if (size > 512 * 1024) {
      finished = true;
      chunks.length = 0;
      res.setHeader('Connection', 'close');
      return json(res, 413, { error: '请求体太大' });
    }
    chunks.push(c);
  });
  req.on('end', () => {
    if (finished || !req.complete || res.destroyed) return;
    finished = true;
    cb(Buffer.concat(chunks));
  });
  req.on('error', () => { finished = true; chunks.length = 0; });
  req.on('aborted', () => { finished = true; chunks.length = 0; });
}

/**
 * 总后台那一页。
 *
 * 为什么页面本身不做鉴权：它不含任何数据，数据全在 /admin/api/*。
 * 反过来做的话，从别的机器打开会先吃一个 403，连"在这儿填口令"的机会都没有。
 *
 * 不用任何框架、不引 CDN：这页只有自己看，一个文件就够，也不会因为外网挂了打不开。
 * 所有设备字段都用 textContent 写，不用 innerHTML —— 备注是人填的，别给自己留 XSS。
 */
function adminPage() {
  return `<!doctype html>
<html lang="zh-CN"><head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>AutoReply · 设备运行状况</title>
<style>
  :root{--ink:#1b1b1b;--faint:#8a8a8a;--line:#e2e0db;--bg:#faf9f6;--card:#fff;
        --ok:#1a7f4b;--warn:#a56a00;--bad:#b3261e}
  *{box-sizing:border-box}
  body{margin:0;background:var(--bg);color:var(--ink);
       font:13px/1.6 -apple-system,"Segoe UI","Microsoft YaHei",sans-serif}
  /* 1240 = 表格的 min-width(1220) + 左右 padding：1280 的笔记本上不用横滑就能看到
     最后一列「上报」。原来 1120 时那一列永远在图外，而它恰恰是"报得上来吗"的唯一证据。 */
  .wrap{max-width:1240px;margin:0 auto;padding:28px 20px 60px}
  h1{font-size:15px;font-weight:500;letter-spacing:.08em;margin:0 0 4px}
  .sub{color:var(--faint);font-size:12px;margin-bottom:14px}
  .sum{display:flex;gap:8px;flex-wrap:wrap;align-items:center;margin:0 0 12px}
  .cnt{color:var(--faint);font-size:12px;margin-right:2px}
  .pill{font-size:12px;padding:1px 8px;border-radius:99px;border:1px solid var(--line);
        background:var(--card);cursor:default}
  .pill.ok{color:var(--ok);border-color:#c3e2d0}
  .pill.stuck,.pill.silent{color:var(--warn);border-color:#e9d6ae}
  .pill.lost{color:var(--bad);border-color:#eec4c0}
  .pill.never{color:var(--faint)}
  /* 窄一点时让它横滚，而不是把每格挤成两行 —— 中文一折行，「早已看不出
     哪列对哪列」，比横滚难读得多。 */
  .tscroll{overflow-x:auto;border-radius:12px}
  table{width:100%;min-width:1220px;border-collapse:collapse;background:var(--card);
        border:1px solid var(--line);border-radius:12px;overflow:hidden}
  th,td{text-align:left;padding:10px 12px;border-bottom:1px solid var(--line);
        white-space:nowrap}
  th{font-weight:500;font-size:11px;letter-spacing:.1em;color:var(--faint);background:#f5f3ef}
  tr:last-child td{border-bottom:none}
  tr.sel{background:#f8f4ea}
  .no{font-family:ui-monospace,Consolas,monospace}
  .st{font-weight:500}
  .ok{color:var(--ok)}.stuck{color:var(--warn)}.silent{color:var(--warn)}
  .lost{color:var(--bad)}.never{color:var(--faint)}.faint{color:var(--faint)}
  .dot{display:inline-block;width:7px;height:7px;border-radius:50%;margin-right:6px;
       vertical-align:1px;background:var(--faint)}
  .dot.ok{background:var(--ok)}.dot.stuck,.dot.silent{background:var(--warn)}
  .dot.lost{background:var(--bad)}
  .badge{display:inline-block;margin-left:6px;font-size:10px;line-height:1.7;padding:0 5px;
         border-radius:4px;background:#eef3f0;color:var(--ok);vertical-align:1px}
  .badge.demo{background:#fbf1e0;color:var(--warn)}
  .badge.old{background:#fdf3f1;color:var(--bad)}
  .pkg{display:block;color:var(--faint);font-size:11px;line-height:1.5;
       font-family:ui-monospace,Consolas,monospace}
  .legend{margin-top:12px;color:var(--faint);font-size:11px;overflow-wrap:anywhere}
  /* 健康度：按机型分组。设备表回答"这台现在怎样"，这里回答"这类机器今天怎样"——
     720 那台上天天失败、1080 那条一次不失败，混在一起看总数只会得出"成功率 97%，还行"。
     这张表的 min-width 必须归 0：继承上面那张表的 1220px 会让它右边空一大片。 */
  .h2{font-size:12px;font-weight:500;letter-spacing:.08em;color:var(--faint);
      margin:26px 0 8px;display:flex;gap:10px;align-items:baseline;flex-wrap:wrap}
  .h2 .cap{letter-spacing:0;font-weight:400;color:var(--ink)}
  .ht{min-width:0}
  .rate{font-family:ui-monospace,Consolas,monospace}
  /* 手机竖屏：表格挤成竖排文字、右边几列直接看不见。改成一行一张卡，
     每格前面带列名 —— 在外面用手机看哪台挂了，这个比横滑好读得多。 */
  @media (max-width:760px){
    table,thead,tbody,tr,td{display:block}
    thead{display:none}
    table{min-width:0;border-radius:12px}
    td{white-space:normal}
    .tscroll{overflow:visible}
    tr{padding:8px 0;border-bottom:1px solid var(--line)}
    tr:last-child{border-bottom:none}
    /* 用 block + inline-block 的列名，不用 flex / grid：
       flex 的匿名文本项 min-width:auto 不收缩（长机型串把页面撑到屏幕外）；
       grid 会把 td 里的**每个**子元素各占一格（状态格的圆点和文字被拆成两行）。
       block 才是「一段流 + 前面一个固定宽度的标签」最稳的写法。 */
    td{border:none;padding:2px 12px;display:block;
       word-break:break-word;overflow-wrap:anywhere}
    td::before{content:attr(data-l);display:inline-block;min-width:76px;
               color:var(--faint);font-size:11px}
    td.empty{display:block}
    td.empty::before{display:none}
    .sum{gap:6px}
  }
  /* 点一行 → 这一块展开。不做浮层：手机竖屏上浮层会盖住表格，
     想对照"哪台/什么时候"还得先关掉。 */
  .detail{margin-top:16px;border:1px solid var(--line);border-radius:12px;
          background:var(--card);padding:14px 16px}
  .dhead{display:flex;justify-content:space-between;align-items:baseline;
         gap:12px;margin-bottom:10px;font-size:13px}
  .dhead .who{font-weight:500}
  .dhead .x{cursor:pointer;color:var(--faint);font-size:12px;border:1px solid var(--line);
            border-radius:99px;padding:0 8px}
  .inc{border-top:1px solid var(--line);padding:8px 0}
  .inc:first-of-type{border-top:none}
  .inc summary{cursor:pointer;list-style:none;display:flex;gap:8px;align-items:baseline}
  .inc summary::-webkit-details-marker{display:none}
  .inc .t{color:var(--faint);font-size:11px;flex:0 0 84px}
  .inc .c{font-family:ui-monospace,Consolas,monospace;font-size:11px;color:var(--bad)}
  .inc .m{color:var(--faint);font-size:12px;overflow:hidden;text-overflow:ellipsis;
          white-space:nowrap;flex:1}
  .inc pre{margin:8px 0 0;padding:10px;background:#f5f3ef;border-radius:8px;
           font-size:11px;line-height:1.5;white-space:pre-wrap;word-break:break-all;
           max-height:360px;overflow:auto}
  .inc .loading{color:var(--faint);font-size:11px;padding:6px 0}
  /* 「哪几台」里的短号：可点，点了直接展开那台的现场列表（复用设备表那套 openDetail）。
     写成小胶囊而不是纯文字，是因为它是这一页唯一"能点进去"的东西，
     长得像链接才有人点。 */
  .chip{display:inline-block;margin:0 6px 0 0;padding:0 6px;border-radius:99px;
        border:1px solid var(--line);background:#f7f5f1;cursor:pointer;
        font-family:ui-monospace,Consolas,monospace;font-size:11px}
  .chip:hover{border-color:#c9c4ba}
  .chip.more{cursor:default;color:var(--faint);font-family:inherit}
  /* 时窗切换：今天 / 最近 7 天。选中的那个要一眼看出来，否则点完不知道看的是哪段。 */
  .rng{margin-left:10px;font-size:11px;letter-spacing:0}
  .rng a{margin-left:8px;color:var(--faint);cursor:pointer;text-decoration:none;
         border-bottom:1px solid transparent;padding-bottom:1px}
  .rng a.on{color:var(--ink);border-bottom-color:var(--ink)}
  /* 每日汇总横幅：一件事——昨天怎么样。坏的那天要能一眼看见，好的那天别占太多地方。 */
  .dig{margin:10px 0 4px;padding:10px 14px;border-radius:10px;border:1px solid var(--line);
       background:#fbfaf7;font-size:13px;line-height:1.6}
  .dig.bad{border-color:var(--bad);background:#fdf3f1}
  .dig .t{font-family:ui-monospace,Consolas,monospace;color:var(--faint);margin-right:8px}
  .dig .k{font-weight:bold}
  .dig .sep{color:var(--faint);margin:0 8px}
  .dig .hint{color:var(--faint);font-size:12px}
  .dbox{margin-top:6px;padding:4px 14px 12px;border:1px solid var(--line);border-radius:10px;
        background:#fbfaf7;font-size:12.5px}
  .drow{display:flex;gap:10px;padding:7px 0;border-bottom:1px solid var(--line);align-items:baseline}
  .drow:last-of-type{border-bottom:none}
  .dk{flex:0 0 52px;color:var(--faint)}
  .dv{flex:1;min-width:0;overflow-wrap:anywhere}
  .dv input{margin-right:8px;padding:5px 8px;border:1px solid var(--line);border-radius:8px;
            background:var(--card,#fff);font:12px ui-monospace,Consolas,monospace;width:min(260px,60%)}
  .dv button{padding:5px 12px;border:1px solid var(--line);border-radius:8px;
             background:var(--card,#fff);font-size:12px;cursor:pointer}
  .dv button:hover{border-color:#c9c4ba}
  .err{margin-top:16px;color:var(--bad);font-size:12px}
  .empty{color:var(--faint);padding:22px 12px}
</style>
</head><body><div class="wrap">
<h1>AUTOREPLY · 设备运行状况</h1>
<div class="sub">正常只发心跳（每分钟一条），出错才上报现场 · 每 10 秒刷新</div>
<div class="sum" id="sum"></div>
<div class="dig" id="dig"></div>
<div class="tscroll"><table><thead><tr>
<th>短号</th><th>备注</th><th>状态</th><th>当前问题</th><th>版本</th><th>机型 / 屏</th>
<th>最后心跳</th><th>多久没动</th><th>本次已发</th><th>上报</th>
</tr></thead><tbody id="rows"></tbody></table></div>
<div class="legend" id="legend"></div>
<h2 class="h2">健康度 · 按机型<span class="cap" id="hcap"></span></h2>
<div class="tscroll"><table class="ht"><thead><tr>
<th>机型</th><th>设备</th><th>今日已发</th><th>失败</th><th>失败率</th><th>今日报错</th><th>最差那台</th>
</tr></thead><tbody id="hrows"></tbody></table></div>
<div class="err" id="herr"></div>
<h2 class="h2">问题 · 按 code<span class="cap" id="ccap"></span><span class="rng"><a data-d="1" class="on">今天</a><a data-d="7">最近 7 天</a></span></h2>
<div class="tscroll"><table class="ht"><thead><tr>
<th>问题</th><th>code</th><th>影响</th><th>次数</th><th>最近一次</th><th>哪几台</th>
</tr></thead><tbody id="crows"></tbody></table></div>
<div class="err" id="cerr"></div>
<h2 class="h2">每日汇总<span class="cap" id="dcap"></span></h2>
<div class="dbox">
<div class="drow"><span class="dk">节奏</span><span class="dv">
每天 <b>09:00</b> 汇出前一天 —— 现在只是「随时打开都能看到」，<u>不会主动推送</u>。
要变成早上叫醒你的那种，接的就是下面这个邮件通道。</span></div>
<div class="drow"><span class="dk">通道</span><span class="dv">
<b>页面横幅</b>（已开 · 每次打开这一页都能看到昨天）</span></div>
<div class="drow"><span class="dk">邮件</span><span class="dv">
<b>预留 · 未接通</b> —— 填了只会存在中转上，<u>不会发信</u>。
接的时候只要一个 SMTP，这一页不用改。</span></div>
<div class="drow"><span class="dk">收件人</span><span class="dv">
<input id="demail" type="email" inputmode="email" autocomplete="email"
 placeholder="you@163.com（网易 163/126 都可以）" spellcheck="false">
<button id="dsave" type="button">保存</button></span></div>
<div class="err" id="derr"></div>
</div>
<div class="detail" id="detail" hidden></div>
<div class="err" id="err"></div>
</div>
<script>
// 时窗只有一个源头（relay.js 的 STATE_WINDOWS），这里由服务端内联进来。
// 页面里再抄一份「600」的话，改了常量面板还按老数染黄，而且看不出是谁错。
var T=${JSON.stringify(stateWindows())};
// code → 一句人话的映射表。**必须内联到前端**：incLabel() 只在 Node 侧存在，
// 原来页面里直接调 incLabel(code) 是 ReferenceError（点「按 code」那行的设备胶囊就炸）。
// 服务端那份 INC_LABEL 是唯一的源，这里 JSON 内联一份，不手抄第二份。
var INC_LABEL=${JSON.stringify(INC_LABEL)};
function incLabel(code){
  return INC_LABEL[code]||(code?String(code):'未知问题');
}
var token=(new URLSearchParams(location.search)).get('token')||localStorage.getItem('adminToken')||'';
if(token)localStorage.setItem('adminToken',token);
// ?token=… 用完就从地址栏抹掉（history.replaceState 不刷新页面）。
// 不抹的话 token 会留在浏览器历史、截图、别人拍的屏幕里。
if(location.search.indexOf('token=')>=0){try{var u=new URL(location.href);u.searchParams.delete('token');history.replaceState(null,'',u.pathname+u.search+u.hash);}catch(_){}}
var LBL={ok:'在线',stuck:'卡住',silent:'静默',lost:'失联',never:'未启用'};
var HINT={
  ok:'有档案，心跳新鲜',
  stuck:'心跳还新鲜，但演示中很久没发出过一条',
  silent:'一段时间没有心跳了',
  lost:'很久没有心跳了',
  never:'有档案，但一次心跳都没收到'
};
function dur(s){
  if(s<0)return '—';
  if(s<60)return s+' 秒';
  if(s<3600)return Math.round(s/60)+' 分钟';
  return Math.round(s/3600)+' 小时';
}
function ago(s){return s<0?'从没报过':dur(s)+'前';}
function td(tr,l){var e=document.createElement('td');if(l)e.dataset.l=l;tr.appendChild(e);return e;}
function txt(e,t,cls,title){e.textContent=t;if(cls)e.className=cls;if(title)e.title=title;}
function badge(c,t,cls,title){
  var b=document.createElement('span');
  b.className='badge'+(cls?' '+cls:'');
  b.textContent=t;
  if(title)b.title=title;
  c.appendChild(b);
}
// 设备当前的版本号（数字）：优先用心跳带来的 versionCode，老包没带就取版本名末尾数字。
function vcOf(x){
  if(x.vc&&x.vc>0)return x.vc;
  var m=/(\d+)$/.exec(String(x.version||''));
  return m?Number(m[1]):0;
}
function drawLegend(){
  document.getElementById('legend').textContent=
    '在线 = '+dur(T.onlineSec)+'内有心跳 · 静默 = '+dur(T.onlineSec)+'~'+dur(T.silentSec)
    +' · 失联 = 超过 '+dur(T.silentSec)+' · 卡住 = 演示中且超过 '+dur(T.stuckSec)+' 没发出'
    +' · 未启用 = 有档案没心跳过'
    +' · 「多久没动」只在演示中判黄，非演示安静是正常的';
}
function draw(d){
  var list=d.devices||[];
  if(d.thresholds)T=d.thresholds;
  drawLegend();
  // 汇总先说"几台不正常"，不然十几行里找那一行红的，迟早看漏
  var order=['ok','stuck','silent','lost','never'];
  var cnt={};
  list.forEach(function(x){cnt[x.state]=(cnt[x.state]||0)+1;});
  var sum=document.getElementById('sum');
  sum.textContent='';
  var c0=document.createElement('span');
  c0.className='cnt';
  c0.textContent='共 '+list.length+' 台';
  sum.appendChild(c0);
  order.forEach(function(k){
    if(!cnt[k])return;
    var p=document.createElement('span');
    p.className='pill '+k;
    p.textContent=LBL[k]+' '+cnt[k];
    p.title=HINT[k]||'';
    sum.appendChild(p);
  });

  var tb=document.getElementById('rows');
  tb.textContent='';
  if(!list.length){
    var tr0=document.createElement('tr');
    var td0=document.createElement('td');
    td0.colSpan=10;td0.className='empty';
    td0.textContent='还没有任何设备上报过。装好 App 后打开一次就会出现。';
    tr0.appendChild(td0);tb.appendChild(tr0);
    return;
  }
  list.forEach(function(x){
    var tr=document.createElement('tr');
    // 短号
    var c1=td(tr,'短号');
    txt(c1,'#'+(x.no?String(x.no).padStart(2,'0'):'--'),'no');
    if(x.dual>0)badge(c1,'双机×'+x.dual,'',
      '同一 deviceId 出现过不同机器指纹。多数是克隆 / 换机恢复；'
      +'系统大版本升级、改过分辨率也会让它变，不一定是两台机');
    // 备注
    txt(td(tr,'备注'),x.note||'—');
    // 状态
    var c3=td(tr,'状态');
    var dot=document.createElement('span');
    dot.className='dot '+x.state;
    c3.appendChild(dot);
    var st=document.createElement('span');
    st.className='st '+x.state;
    st.textContent=LBL[x.state]||x.state;
    st.title=HINT[x.state]||'';
    c3.appendChild(st);
    // 当前问题：**这一列就是为了回答「它到底出了什么毛病」**。
    // 状态列只说"活不活"，看不出"坏在哪"；只有这里能给出 code 和一句话原因。
    var ci=td(tr,'当前问题');
    if(x.curInc){
      // 主文字给人看（人话 + 多久前坏的），title 里放 code 和原始 msg ——
      // 排查时要能对上行号和那句话，但一眼扫过去只需要中文。
      txt(ci,(x.curInc.label||x.curInc.code)+' · '+dur(Math.round((d.now-x.curInc.at)/1000))+'前',
        'bad',
        (x.curInc.code||'')+(x.curInc.msg?'：'+x.curInc.msg:'')+'（点这一行看现场）');
    }else if(x.lastInc){
      txt(ci,'上次 '+(x.lastInc.label||x.lastInc.code)+' · '+ago(Math.round((d.now-x.lastInc.at)/1000)),
        'faint','已经好了。这条是历史记录，点开能看当时抓到的现场');
    }else{
      txt(ci,'—','faint','没有任何报错记录（正常设备一辈子不会有）');
    }
    if(x.incDropped>0)badge(ci,'重复 '+x.incDropped+' 次未存','',
      '同样的错误 24 小时内最多存 3 条，其余只计数 —— 否则面板会被同一个错刷满');
    // 版本（演示中要标出来：那是唯一"应该一直在动"的机器）
    var c4=td(tr,'版本');
    txt(c4,x.version||'?');
    if(d.latest&&d.latest.code>0){
      var vc=vcOf(x);
      if(vc>0&&vc<d.latest.code)badge(c4,'有新版 '+d.latest.code,'old',
        '这台还是 code '+vc+'，最新发布 code '+d.latest.code
        +(d.latest.name?'（'+d.latest.name+'）':'')+'；在设备上点「检查并下载」升级');
    }
    if(x.demo)badge(c4,'演示中','demo','正在跑演示，多久没动才算卡住对它有效');
    // 机型 / 屏（下一行显示当前在跑哪个应用包名，多平台时一眼分清）
    var c5=td(tr,'机型 / 屏');
    txt(c5,(x.model||'?')+' · '+(x.w&&x.h?x.w+'×'+x.h:'—'));
    if(x.pkg){
      var pk=document.createElement('span');
      pk.className='pkg';
      pk.textContent=x.pkg;
      c5.appendChild(pk);
    }
    // 最后心跳
    txt(td(tr,'最后心跳'),ago(x.ageSec),x.ageSec<0?'faint':'');
    // 多久没动：**只显示不判红**。非演示设备一上午没消息就是没动过，
    // 把它染黄等于把所有安静的机器都报成故障。
    var c7=td(tr,'多久没动');
    if(x.idleSec===null||x.idleSec===undefined){
      txt(c7,'还没发过',x.demo?'warn':'faint',x.demo
        ?'演示中却还没成功发出过任何一条：超过 '+dur(T.stuckSec)+' 即「卡住」'
        :'这台设备还没成功发出过任何一条');
    }else{
      var cls=x.demo?(x.idleSec>T.stuckSec?'warn':'ok'):'faint';
      txt(c7,dur(x.idleSec)+'前',cls,x.demo
        ?'演示中：超过 '+dur(T.stuckSec)+'没发出即「卡住」'
        :'非演示：安静时这个数会很大，仅作参考，不据此判故障');
    }
    // 已发
    txt(td(tr,'本次已发'),String(x.sent),'','今日模型调用 '+x.used+'/'+x.limit);
    // 上报
    // 上报失败是「上次成功上报以来」的累计：成功送达一次设备就清零，
    // 所以在线时还显示失败只可能是刚恢复、下一拍心跳会带 0 清掉。
    txt(td(tr,'上报'),'失败 '+x.upFail+' · 积压 '+x.qlen,
      x.upFail?(x.state==='ok'?'faint':'warn'):'',
      '上次成功上报以来的连续失败次数；上报成功一次就归零');
    tr.style.cursor='pointer';
    if(CURDEV===x.id)tr.className='sel';
    tr.title='点这一行：看它报过的现场包';
    tr.onclick=function(){openDetail(x);};
    tb.appendChild(tr);
  });
}
/* ---------------------------------------------------------------- 详情
 * 表格里的每一行只是"哪台有事"，点开才是"到底出了什么事"。
 * 这里刻意不做弹层：手机竖屏上弹层会盖住表格，想对照"哪台 / 什么时候"
 * 还得先关掉 —— 表格下面直接展开，滚一下就能对照。
 */
var CURDEV=null;
// 当前展开的现场是按哪个 code 过滤的（空 = 这台的全部现场）。
// 「按 code 看影响几台」点进去要能看见**这一个错**在这台机器上的每一条，
// 否则点 CRASH 的 #01 会看到 TARGET_LOST 混在里面，还得自己挑。
var CURCODE='';
function mmdd(t){
  var d0=new Date(t);
  var p=function(n){return String(n).padStart(2,'0');};
  return p(d0.getMonth()+1)+'-'+p(d0.getDate())+' '+p(d0.getHours())+':'+p(d0.getMinutes());
}
function closeDetail(){
  CURDEV=null;
  CURCODE='';
  var box=document.getElementById('detail');
  box.hidden=true;box.textContent='';
}
function openDetail(x){
  var code=x.code||'';
  if(CURDEV===x.id&&CURCODE===code){closeDetail();return;}
  CURDEV=x.id;CURCODE=code;
  var box=document.getElementById('detail');
  box.hidden=false;box.textContent='';
  var head=document.createElement('div');head.className='dhead';
  var who=document.createElement('span');who.className='who';
  who.textContent='#'+(x.no?String(x.no).padStart(2,'0'):'--')
    +(x.note?' '+x.note:'')
    +(code?' · '+incLabel(code)+' 这一种':' · 最近上报');
  var xb=document.createElement('span');xb.className='x';xb.textContent='收起';
  xb.onclick=closeDetail;
  head.appendChild(who);head.appendChild(xb);
  box.appendChild(head);
  var wait=document.createElement('div');wait.className='loading';wait.textContent='读取中…';
  box.appendChild(wait);
  fetch('/admin/api/incidents?dev='+encodeURIComponent(x.id)
        +(code?'&code='+encodeURIComponent(code):'')+'&limit=20',
        {headers:token?{'X-Admin-Token':token}:{}})
    .then(function(r){
      if(r.status===403)throw new Error('未授权：地址后加 ?token=你的 ADMIN_TOKEN');
      if(!r.ok)throw new Error('HTTP '+r.status);
      return r.json();
    })
    .then(function(res){
      wait.remove();
      drawIncList(box,res,x);
    })
    .catch(function(e){
      wait.textContent='读不到：'+(e.message||e);
    });
}
function drawIncList(box,res,x){
  var list=res.incidents||[];
  if(!list.length){
    var none=document.createElement('div');none.className='sub';
    none.textContent='还没有上报过现场包。这台出问题的那一瞬间会把现场抓下来存在这里。';
    box.appendChild(none);
    return;
  }
  var tip=document.createElement('div');tip.className='sub';
  tip.textContent='共 '+res.total+' 条'+(res.total>list.length?'（只显示最近 '+list.length+' 条）':'')
    +' · 点一行展开现场';
  box.appendChild(tip);
  list.forEach(function(it){
    var d0=document.createElement('details');d0.className='inc';
    var sm=document.createElement('summary');
    var t=document.createElement('span');t.className='t';t.textContent=mmdd(it.at);
    var c=document.createElement('span');c.className='c';c.textContent=it.code||'?';
    var m=document.createElement('span');m.className='m';
    m.textContent=(it.label||'')+(it.msg?' · '+it.msg:'');
    m.title=m.textContent;
    sm.appendChild(t);sm.appendChild(c);sm.appendChild(m);
    d0.appendChild(sm);
    var loaded=false;
    d0.addEventListener('toggle',function(){
      if(!d0.open||loaded)return;
      loaded=true;
      var w=document.createElement('div');w.className='loading';w.textContent='读取现场包…';
      d0.appendChild(w);
      fetch('/admin/api/incident?dev='+encodeURIComponent(it.dev)+'&id='+encodeURIComponent(it.id),
            {headers:token?{'X-Admin-Token':token}:{}})
        .then(function(r){if(!r.ok)throw new Error('HTTP '+r.status);return r.json();})
        .then(function(r){
          w.remove();
          var pre=document.createElement('pre');
          pre.textContent=JSON.stringify(r.pack,null,2);
          d0.appendChild(pre);
        })
        .catch(function(e){
          w.textContent='读不到：'+(e.message||e)+'（现场包可能已被裁掉）';
        });
    });
    box.appendChild(d0);
  });
}
/* ---------------------------------------------------------------- 健康度
 * 「今天这台机器一共发出多少条、失败几次」不能取设备最后一条心跳 ——
 * 那个数是**本进程启动以来**的累计，低端机一天被回收几次就归零几次。
 * 服务端已经把心跳增量累加好了（todayCounters），这里只负责画。
 */
function pct(v){return (Math.round(v*1000)/10)+'%';}
function drawHealth(h){
  var box=document.getElementById('hrows');
  if(!box)return;
  document.getElementById('herr').textContent='';
  var tot=h.totals||{};
  var cap=document.getElementById('hcap');
  cap.textContent='今天发出 '+(tot.sent||0)+' 条 · 失败 '+(tot.fail||0)+' 次 · 报错 '+(tot.inc||0)+' 条'
    +(tot.rate===null||tot.rate===undefined?'':' · 失败率 '+pct(tot.rate));
  var gs=h.groups||[];
  box.textContent='';
  if(!gs.length){
    var tr0=document.createElement('tr'),td0=document.createElement('td');
    td0.colSpan=7;td0.className='empty';
    td0.textContent='还没有心跳，算不出今天的情况。';
    tr0.appendChild(td0);box.appendChild(tr0);return;
  }
  gs.forEach(function(g){
    var tr=document.createElement('tr');
    txt(td(tr,'机型'),g.model);
    txt(td(tr,'设备'),String(g.devices));
    txt(td(tr,'今日已发'),String(g.sent));
    // 失败次数是 0 时也给出来（不是留空）：留空会让人以为"没统计"，
    // 而"0 次失败"本身是好消息，值得写在脸上。
    txt(td(tr,'失败'),String(g.fail),g.fail?'warn':'ok',
      g.fail?'发送尝试失败，不是报错次数':'今天一次都没失败');
    // 一次都没试过 → 「没动过」，不显示 0%。0% 会被读成"零失败，很健康"，
    // 而真值是"今天还没干活"，处置完全不同（一个要修，一个要等它开工）。
    var rt=td(tr,'失败率');
    rt.className='rate';
    if(g.rate===null||g.rate===undefined){
      txt(rt,'没动过','faint','今天这台机型还没发出过任何一条，失败率无从谈起');
    }else{
      txt(rt,pct(g.rate),g.rate>0.05?'bad':(g.rate>0?'warn':'ok'),
        '失败 '+(g.fail||0)+' / 尝试 '+(g.tries||0));
    }
    txt(td(tr,'今日报错'),String(g.inc),g.inc?'bad':'faint',
      g.inc?'现场包条数（去重后）':'今天没有现场包');
    var w=g.worst;
    if(w&&(w.fail||w.inc)){
      txt(td(tr,'最差那台'),
        '#'+(w.no?String(w.no).padStart(2,'0'):'--')+(w.note?' '+w.note:'')
          +' · 失败 '+w.fail+' / 报错 '+w.inc,
        'bad','去上面设备表点那一行，看它报过的现场');
    }else{
      txt(td(tr,'最差那台'),'—','faint','这台机型今天没有失败也没有报错');
    }
    box.appendChild(tr);
  });
}
// 健康度要读心跳文件，比设备表慢。拉它失败**不能连带**把设备表也打成错误 ——
// 两张表各自容错，各自报错。
function tickHealth(){
  fetch('/admin/api/health',{headers:token?{'X-Admin-Token':token}:{}})
    .then(function(r){
      if(r.status===403)throw new Error('未授权');
      if(!r.ok)throw new Error('HTTP '+r.status);
      return r.json();
    })
    .then(drawHealth)
    .catch(function(e){
      var b=document.getElementById('herr');
      if(b)b.textContent='健康度读不到：'+(e.message||e);
    });
}
/* ---------------------------------------------------- 问题 · 按 code
 * 三张表看的是三个不同的东西，缺一张就有一个问题"看不出要不要修"：
 *   设备表 —— 这一台现在怎样；
 *   健康度 —— 这类机型今天怎样；
 *   这一张 —— **这个错一共影响几台**（同一个 code 可能横跨好几台、几种机型）。
 * 「影响」和「次数」必须分开写：一台连报 3 次填成「3 台」，人会去查一台不存在的机器。
 */
function drawCodes(c){
  var box=document.getElementById('crows');
  if(!box)return;
  document.getElementById('cerr').textContent='';
  var list=c.codes||[];
  document.getElementById('ccap').textContent=
    (c.days>1?'最近 '+c.days+' 天':'今天')+' 共 '+(c.total||0)+' 类问题';
  box.textContent='';
  if(!list.length){
    var tr0=document.createElement('tr'),td0=document.createElement('td');
    td0.colSpan=6;td0.className='empty';
    td0.textContent='今天还没有上报过现场包 —— 没有消息就是好消息。';
    tr0.appendChild(td0);box.appendChild(tr0);return;
  }
  list.forEach(function(x){
    var tr=document.createElement('tr');
    txt(td(tr,'问题'),x.label,'lost',x.code);
    txt(td(tr,'code'),x.code,'no faint');
    txt(td(tr,'影响'),x.devices+' 台',x.devices>1?'bad':'warn',
      '去重后的设备数：同一台报多次只算一台');
    txt(td(tr,'次数'),x.count+' 次','faint',
      '现场包条数 = 各台次数之和；比「影响」大很多 = 同一台在反复报');
    txt(td(tr,'最近一次'),mmdd(x.lastAt),'faint');
    var cell=td(tr,'哪几台');
    (x.devs||[]).slice(0,4).forEach(function(d){
      var a=document.createElement('span');
      a.className='chip';
      a.textContent='#'+(d.no?String(d.no).padStart(2,'0'):'--')+(d.count>1?'×'+d.count:'');
      a.title=(d.note?d.note+' · ':'')+'报错 '+d.count+' 次，最近 '+mmdd(d.lastAt);
      a.onclick=function(){openDetail({id:d.id,no:d.no,note:d.note,code:x.code});};
      cell.appendChild(a);
    });
    if(x.devices>4){
      var more=document.createElement('span');
      more.className='chip more';
      more.textContent='等 '+x.devices+' 台';
      cell.appendChild(more);
    }
    box.appendChild(tr);
  });
}
/* ---------------------------------------------------- 每日汇总
 * 一句话回答「昨天怎么样」。挂在页面顶部是因为它就是打开这一页的第一件事：
 * 先看昨天坏没坏，再往下看是哪台。
 *
 * **不发信**：邮件通道只留了位置（store.mail）。页面照 「connected」 字段写
 * 「预留 · 未接通」，绝不写成「已开通」—— 用户填完等一早上才发现没发，
 * 比没有这个入口更糟。
 */
function drawDigest(d){
  var box=document.getElementById('dig');
  if(!box)return;
  var n=d.badDevices||0;
  box.className='dig'+(n>0?' bad':'');
  box.textContent='';
  // 逐段建节点，不拼 HTML 字符串再灌进去：这条横幅里唯一来自服务端的东西是
  // code 的人话和邮箱地址 —— 都可能是别人填进来的（中转上有别的设备），一律当文本插。
  function piece(t,cls){
    var s=document.createElement('span');
    if(cls)s.className=cls;
    s.textContent=t;
    box.appendChild(s);
  }
  function sep(){piece('·','sep');}
  piece('昨天 '+(d.day||'').slice(5),'t');
  piece('全队发出 '+(d.sent||0)+' 条','k');
  if(d.fail>0){sep();piece('失败 '+d.fail+' 次');}
  if(d.inc>0){
    var top=(d.codes||[])[0];
    sep();piece(n+' 台有错','k');
    sep();piece('共 '+d.inc+' 条'+(top?'（最多：'+top.label+' '+top.count+' 条）':''));
  }else{
    sep();piece('没有一台报错');
  }
  if(!d.active){sep();piece('昨天没有任何设备发过心跳 —— 可能是都没在用','hint');}

  var cap=document.getElementById('dcap');
  if(cap)cap.textContent=d.mail&&d.mail.email?'· 邮件预留（已填 '+d.mail.email+'）':'· 邮件通道预留';
  var em=document.getElementById('demail');
  // 只在没人正在改的时候回填：轮询会把用户打了一半的地址顶掉。
  if(em&&document.activeElement!==em&&em.value!==(d.mail&&d.mail.email||'')){
    em.value=(d.mail&&d.mail.email)||'';
  }
}
function tickDigest(){
  fetch('/admin/api/digest',{headers:token?{'X-Admin-Token':token}:{}})
    .then(function(r){
      if(r.status===403)throw new Error('未授权');
      if(!r.ok)throw new Error('HTTP '+r.status);
      return r.json();
    })
    .then(drawDigest)
    .catch(function(e){
      var b=document.getElementById('derr');
      if(b)b.textContent='每日汇总读不到：'+(e.message||e);
    });
}
// 保存邮箱：只落盘不发信，所以按钮文案就是「保存」而不是「开始接收」。
(function(){
  var btn=document.getElementById('dsave');
  if(!btn)return;
  btn.onclick=function(){
    var em=document.getElementById('demail');
    var err=document.getElementById('derr');
    if(err)err.textContent='';
    fetch('/admin/api/mailcfg',{method:'POST',
      headers:{'Content-Type':'application/json',...(token?{'X-Admin-Token':token}:{})},
      body:JSON.stringify({email:(em&&em.value||'').trim()})})
      .then(function(r){return r.json().then(function(j){return {ok:r.ok,j:j};});})
      .then(function(res){
        if(!res.ok){
          if(err)err.textContent=res.j&&res.j.error?res.j.error:'保存失败';
          return;
        }
        if(err)err.textContent='已保存（通道未接通，不会发信）';
        tickDigest();
      })
      .catch(function(e){if(err)err.textContent='保存失败：'+(e.message||e);});
  };
})();
// 与健康度同频：都要读现场包索引，10 秒拉一次没有意义（"今天坏了几台"不会秒变）。
// 时窗放在这里而不是每次点击里：点「最近 7 天」只是换一个数，拉数的地方只有一个。
var codeDays=1;
function tickCodes(){
  fetch('/admin/api/codes?days='+codeDays,{headers:token?{'X-Admin-Token':token}:{}})
    .then(function(r){
      if(r.status===403)throw new Error('未授权');
      if(!r.ok)throw new Error('HTTP '+r.status);
      return r.json();
    })
    .then(drawCodes)
    .catch(function(e){
      var b=document.getElementById('cerr');
      if(b)b.textContent='问题分类读不到：'+(e.message||e);
    });
}
function tick(){
  fetch('/admin/api/devices',{headers:token?{'X-Admin-Token':token}:{}})
    .then(function(r){
      if(r.status===403)throw new Error('未授权：地址后加 ?token=你的 ADMIN_TOKEN');
      if(!r.ok)throw new Error('HTTP '+r.status);
      return r.json();
    })
    .then(function(d){document.getElementById('err').textContent='';draw(d);})
    .catch(function(e){document.getElementById('err').textContent=String(e.message||e);});
}
tick();
// 健康度 30 秒拉一次（3 个 tick）。它要读每台的心跳文件，跟设备表同频没有意义 ——
// 「今天发了多少条」这个数 10 秒内不会变。
tickHealth();
tickCodes();
tickDigest();
setInterval(tick,10000);
setInterval(tickHealth,30000);
setInterval(tickCodes,30000);
// 汇总 5 分钟一次就够：「昨天」这个数一天只变一次，跟着别的表刷是白读文件。
setInterval(tickDigest,300000);
// 时窗切换：改一个数再拉一次，不重排整页。
document.querySelectorAll('.rng a').forEach(function(a){
  a.onclick=function(){
    codeDays=Number(a.getAttribute('data-d'))||1;
    document.querySelectorAll('.rng a').forEach(function(b){
      b.className=(b===a?'on':'');
    });
    tickCodes();
  };
});
</script>
</body></html>`;
}

function quotaHeaders(deviceId) {
  return {
    'X-Quota-Used': String(usedToday(deviceId)),
    'X-Quota-Limit': String(limitOf(deviceId)),
    'X-Quota-Day': dayKey(),
  };
}

let incidentDecodes = 0;
const server = http.createServer((req, res) => {
  const url = new URL(req.url || '/', 'http://localhost');
  const p = url.pathname.replace(/\/+$/, '') || '/';
  const remoteIp = req.socket.remoteAddress || '';

  // 健康检查：让自己确认"中转活着"。
  // 只回 ok —— 这个接口会被公网扫到，不该告诉对方「我是 open 模式、有几台设备」。
  if (p === '/healthz') {
    return json(res, 200, { ok: true });
  }

  // 应用内更新：**等价于白名单方案**，不校验令牌（2026-12-24 拍板：留到最后）。
  //
  // 背景（保留原注释，别丢）：APK 本来就要人手一份，pinned 模式下所有设备共用同一个
  // SHARED_KEY（能伪造），令牌在这一口没有保护力；而一旦这里因为令牌
  // 过期/格式变化而 401，全网的设备就都升不了级 —— 代价和收益完全不成比例。
  //
  // 现状：不是"不想加"，是**顺序**问题 —— 先靠「中转默认只监听 127.0.0.1 +
  // 只有穿透/门户的域名能进来（白名单）」挡住公网扫描；令牌化（设备令牌 or
  // SHARED_KEY）留到最后，与 Android UpdateChecker 同步改。见交接归档 步骤 02 第 4 条。
  if (p === '/v1/update' && req.method === 'GET') {
    const info = buildUpdateInfo();
    if (!info) {
      return json(res, 404, {
        error: { type: 'no_apk', message: '中转上还没有 APK，把 app-<versionCode>.apk 放进 ' + APK_DIR },
      });
    }
    return json(res, 200, info);
  }

  if (p === '/v1/update/apk' && req.method === 'GET') {
    return serveApk(req, res);
  }

  // 客户端查额度（App 首页/面板显示"今日剩余 N 条"用）
  if (p === '/v1/quota' && req.method === 'GET') {
    const id = deviceFromToken(bearer(req));
    if (!id) return json(res, 401, { error: { type: 'unauthorized', message: '设备令牌无效' } });
    return json(res, 200, {
      used: usedToday(id),
      limit: limitOf(id),
      day: dayKey(),
    }, quotaHeaders(id));
  }

  // 真正的转发口
  if (p === '/v1/chat/completions' && req.method === 'POST') {
    const id = deviceFromToken(bearer(req));
    if (!id) {
      return json(res, 401, {
        error: { type: 'unauthorized', message: '设备令牌无效 —— 这台设备没有授权' },
      });
    }
    if (!UPSTREAM_KEY) {
      return json(res, 500, {
        error: { type: 'relay_misconfigured', message: '中转没配 UPSTREAM_KEY' },
      });
    }
    // Parse first: an interrupted upload or rejected body never holds a reservation.
    return readBody(req, res, (buf) => {
      let payload;
      try {
        payload = JSON.parse(buf.toString('utf8'));
        if (!payload || typeof payload !== 'object' || Array.isArray(payload)) throw new Error('JSON object required');
      } catch (_) {
        return json(res, 400, { error: { type: 'bad_request', message: '请求不是合法 JSON 对象' } });
      }
      const used = usedToday(id);
      const limit = limitOf(id);
      if (used + inflightOf(id) >= limit) {
        return json(res, 429, { error: { type: 'quota_exceeded',
          message: `今天的额度用完了（${used}/${limit}），明天零点恢复`,
          used, limit, day: dayKey(),
        } }, quotaHeaders(id));
      }
      if (GLOBAL_DAILY_MAX > 0 && globalUsedToday() + globalInflight >= GLOBAL_DAILY_MAX) {
        return json(res, 429, { error: { type: 'global_limit', message: '今天全体的总额度用完了，明天零点恢复' } }, quotaHeaders(id));
      }
      const d = admitDevice(id, remoteIp);
      if (!d) return denyDevice(res);
      d.lastChatAt = Date.now();
      if (process.env.MODEL) payload.model = process.env.MODEL;

      // Check + admit + reserve are one sync step. Once forwarded, even a disconnected
      // client may have incurred cost; let upstream settle rather than free the slot early.
      addInflight(id, 1);
      globalInflight += 1;
      let settled = false;
      const settle = (err, code, upstreamBody) => {
        if (settled) return;
        settled = true;
        addInflight(id, -1);
        globalInflight -= 1;
        if (!err && code >= 200 && code < 300) {
          const day = dayKey();
          d.days[day] = Number(d.days[day] || 0) + 1;
          trimDays(d);
          bumpGlobalToday(1);
          saveStore();
        }
        if (res.destroyed) return;
        if (err) return json(res, 502, { error: { type: 'upstream_error', message: '上游连不上：' + err.message } }, quotaHeaders(id));
        res.writeHead(code, Object.assign({ 'Content-Type': 'application/json; charset=utf-8' }, quotaHeaders(id)));
        res.end(upstreamBody);
      };
      try { forward(payload, settle); } catch (e) { settle(e); }
    });
  }

  // 心跳。每台设备 60 秒一条，几十字节；正常运行的设备**只发这个**，
  // 日志和现场一概不上传（出错才走 /v1/incident，那一口在 M4 才加）。
  if (p === '/v1/beat' && req.method === 'POST') {
    const id = deviceFromToken(bearer(req));
    if (!id) return json(res, 401, { error: { type: 'unauthorized', message: '设备令牌无效' } });
    return readBody(req, res, (buf) => {
      let b;
      try {
        b = JSON.parse(buf.toString('utf8'));
      } catch (_) {
        // 摘要日志就是为这一行存在的：调不通时先看是"没请求"还是"401"还是"400"
        console.log(`[beat] id=${id} 400 不是合法 JSON (${buf.length}B)`);
        return json(res, 400, { error: '请求不是合法 JSON' });
      }
      if (!b || typeof b !== 'object' || Array.isArray(b)) return json(res, 400, { error: '请求不是对象' });
      const d = admitDevice(id, remoteIp);
      if (!d) return denyDevice(res);
      const now = Date.now();
      const no = ensureNo(d);

      // 同号双机：手机克隆 / 恢复备份会把 deviceId 一起搬走。
      // 不自动改号（改号丢历史），只记下来让面板标出来，由人决定留哪台。
      const mh = String(b.machineHash || '').slice(0, 64);
      if (mh && d.machineHash && d.machineHash !== mh) {
        d.dual = (Number(d.dual) || 0) + 1;
        d.dualHash = mh;
      } else if (mh) {
        d.machineHash = mh;
      }

      d.firstSeen = d.firstSeen || now;
      d.lastSeen = now;
      // 只更新「这次真的带了」的字段。无条件覆盖的话，一条精简心跳
      // （比如 M3 的安装回执只带 v 和 first）会把机型和版本全抹成空 ——
      // 面板上那台就变成"未知机型"，而它其实刚刚报过。
      const str = (k, n, as) => {
        const v = b[k];
        if (typeof v === 'string' && v) d[as || k] = v.slice(0, n);
      };
      const num = (k) => {
        const v = b[k];
        if (typeof v === 'number' && isFinite(v)) d[k] = v;
      };
      str('v', 24, 'version');
      str('model', 40);
      str('pkg', 60);
      num('sdk');
      num('w');
      num('h');
      // idleSec 要认**显式 null**，不能跟别的数字字段一样"只写有值的那次"。
      // 它表示「本进程最后一次确认发出距今」，手机重启后就没有这个值了 ——
      // 不认 null 的话旧值会永远留在账本里：面板上那台一直显示「34 分钟前动过」，
      // 十小时后还是 34 分钟，把"我读不到"说成了"它没动"。
      if (Object.prototype.hasOwnProperty.call(b, 'idleSec')) {
        d.idleSec = (typeof b.idleSec === 'number' && isFinite(b.idleSec)) ? b.idleSec : null;
      }
      // 「当前还没恢复的问题」。和 idleSec 一样必须认**显式 null** ——
      // 它的语义是「这台现在还有没有毛病」，修好了就要能被清掉。
      // 只写有值的那次的话，一次 SEND_NO_EFFECT 会让这台永远挂着红色，
      // 而它可能两小时后就自己好了：面板从此不敢信。
      if (Object.prototype.hasOwnProperty.call(b, 'inc')) {
        const v = b.inc;
        d.curInc =
          v && typeof v === 'object' && v.code
            ? {
                code: String(v.code).slice(0, 40),
                msg: String(v.msg || '').slice(0, 200),
                at: Number(v.at) || now,
              }
            : null;
      }
      num('sent');
      num('fail');
      num('upFail');
      num('qlen');
      // versionCode：面板拿它和最新发布 code 比，标出「有新版」（老包没带 vc 时页面退回解析版本名末尾数字）
      num('vc');
      if (b.demo !== undefined) {
        const wasDemo = d.demo === true;
        d.demo = b.demo === true;
        // 刚打开演示的时刻：idleSec 还是 null 时给它 stuckSec 宽限，不立刻判卡住。
        if (d.demo && !wasDemo) d.demoSince = now;
        if (!d.demo) d.demoSince = 0;
      }
      saveStore();

      appendBeat(id, {
        at: now, v: d.version, model: d.model, w: d.w, h: d.h, pkg: d.pkg,
        demo: d.demo, idleSec: d.idleSec, sent: d.sent, fail: d.fail,
        upFail: d.upFail, qlen: d.qlen, first: b.first === true, bytes: buf.length,
      });
      console.log(`[beat] id=${id} no=${no} v=${d.version || '?'} ${d.model || '?'} `
        + `${d.w}x${d.h} ${buf.length}B demo=${d.demo} `
        + `idle=${d.idleSec === null ? '还没发过' : d.idleSec + 's'}`
        + (d.curInc ? ` 当前问题=${d.curInc.code}` : ''));
      return json(res, 200, { ok: true, no, serverTime: now });
    });
  }

  // 现场包：**只在出错时**来一条。GZIP 由客户端决定（Node 自己不认
  // Content-Encoding，所以这里显式解开；设备端用 GZIPOutputStream 传）。
  if (p === '/v1/incident' && req.method === 'POST') {
    const id = deviceFromToken(bearer(req));
    if (!id) {
      console.log(`[incident] id=${id || '?'} 401 令牌无效`);
      return json(res, 401, { error: { type: 'unauthorized', message: '设备令牌无效' } });
    }
    return readBody(req, res, (rawBuf) => {
      if (!String(req.headers['content-encoding'] || '').toLowerCase().includes('gzip')) return acceptIncident(rawBuf);
      if (incidentDecodes >= 4) return json(res, 503, { error: '现场包解压繁忙' });
      incidentDecodes++;
      zlib.gunzip(rawBuf, { maxOutputLength: 2 * 1024 * 1024 }, (err, buf) => {
        incidentDecodes--;
        if (res.destroyed) return;
        if (err) return json(res, 400, { error: 'gzip 解不开' });
        acceptIncident(buf);
      });
    });
    function acceptIncident(buf) {
      let body;
      try {
        body = JSON.parse(buf.toString('utf8'));
      } catch (_) {
        console.log(`[incident] id=${id} 400 不是合法 JSON (${buf.length}B)`);
        return json(res, 400, { error: '请求不是合法 JSON' });
      }
      if (!body || typeof body !== 'object' || Array.isArray(body)) return json(res, 400, { error: '请求不是对象' });
      const d = admitDevice(id, remoteIp);
      if (!d) return denyDevice(res);
      // 现场包本身也要落进心跳的时间线：面板点开时先看「这台报过什么」，
      // 心跳那边只有状态，说不出"坏在哪"。
      d.lastSeen = d.lastSeen || Date.now();
      const got = saveIncident(id, d, body);
      console.log(`[incident] id=${id} no=${d.no} code=${body.code || '?'} `
        + `${buf.length}B ${got.ok ? (got.suppressed ? '已去重（' + got.reason + '）' : 'id=' + got.id) : '失败：' + got.reason}`);
      if (!got.ok) return json(res, 500, { error: got.reason || '写盘失败' });
      return json(res, 200, { ok: true, id: got.id || '', suppressed: !!got.suppressed });
    }
  }

  // ---------------------------------------------------------- 管理（仅本机）

  if (p === '/admin' && req.method === 'GET') {
    res.writeHead(200, { 'Content-Type': 'text/html; charset=utf-8' });
    return res.end(adminPage());
  }

  if (p === '/admin/api/devices' && req.method === 'GET') {
    if (!adminAllowed(req)) return denyAdmin(res);
    const now = Date.now();
    return json(res, 200, {
      now,
      // 时窗跟面板同源：面板拿到就照它染色，不自己算阈值。
      thresholds: stateWindows(),
      // 全局闸门的今日用量（面板可看）：全体设备合计成功数 / 上限
      globalToday: { used: globalUsedToday(), max: GLOBAL_DAILY_MAX, devices: Object.keys(store.devices).length, maxDevices: MAX_DEVICES },
      // 最新分发包：面板拿它跟每台设备的 versionCode 比，标出「有新版」。
      // 没有包时 code=0，页面不画升级提示。
      latest: (() => {
        const u = buildUpdateInfo();
        return { code: u ? Number(u.code) || 0 : 0, name: u ? String(u.name || '') : '' };
      })(),
      devices: Object.keys(store.devices).map((id) => {
        const d = store.devices[id];
        return {
          id,
          no: Number(d.no) || 0,
          note: d.note || '',
          state: stateOf(d, now),
          // 一律用服务器算出来的相对时差，不让浏览器拿本地时钟去减 ——
          // 手机端时钟本来就不准，浏览器那台也未必准。
          ageSec: d.lastSeen ? Math.round((now - d.lastSeen) / 1000) : -1,
          // 建档时间：判「刚装上还没跑起来」和「跑了一天突然没了」要用到
          firstSeen: Number(d.firstSeen) || 0,
          version: d.version || '',
          vc: Number(d.vc) || 0,
          model: d.model || '',
          sdk: d.sdk || 0,
          w: d.w || 0,
          h: d.h || 0,
          pkg: d.pkg || '',
          demo: !!d.demo,
          // null 原样传出去：面板要能说「还没发过」，而不是「0 秒前刚动过」。
          idleSec: d.idleSec === null ? null : Number(d.idleSec) || 0,
          sent: Number(d.sent) || 0,
          fail: Number(d.fail) || 0,
          upFail: Number(d.upFail) || 0,
          qlen: Number(d.qlen) || 0,
          used: Number((d.days || {})[dayKey()] || 0),
          limit: limitOf(id),
          dual: Number(d.dual) || 0,
          // 「现在还有没有毛病」由设备自己维护（修好了就发 null 清掉）。
          // 面板据此染红；一条修好的旧问题不该永远挂着红。
          curInc: d.curInc
            ? Object.assign({}, d.curInc, { label: incLabel(d.curInc.code) })
            : null,
          // 「最后一次坏是什么时候」。它和 curInc 的差别是：
          // curInc 为空但有 lastInc = 坏过、已经好了 —— 这个必须能看见，
          // 否则用户会说「当时明明坏了，后台一条记录都没有」。
          lastInc: d.lastInc
            ? Object.assign({}, d.lastInc, { label: incLabel(d.lastInc.code) })
            : null,
          incCount: Number(d.incCount) || 0,
          incDropped: Number(d.incDropped) || 0,
        };
      }).sort((a, b) => (a.no || 9999) - (b.no || 9999)),
    });
  }

  // 健康度：按机型分组的「今日发了几条 / 失败几次 / 报错几次」。
  // 单独一个接口而不是塞进 devices：设备表回答"这台现在怎样"，
  // 健康度回答"这类机器今天整体怎样"。两件事的刷新频率和失败容忍度都不一样
  // （这个接口要读心跳文件，比 devices 慢，慢了不能拖累设备表）。
  if (p === '/admin/api/health' && req.method === 'GET') {
    if (!adminAllowed(req)) return denyAdmin(res);
    const now = Date.now();
    const h = healthGroups(now);
    return json(res, 200, {
      now,
      day: dayKey(),
      since: h.since,
      totals: h.totals,
      groups: h.groups,
    });
  }

  // 「这条错影响几台」——按 code 汇总今天（或最近 N 天）的现场包。
  //
  // 为什么不让页面自己把 incidents 按 code 分：**「几台」必须是去重后的设备数**。
  // index 里一台机器可能连报 3 条（凌晨那次 + 两次重试），直接数条数会把
  // 「一台上坏了 3 次」显示成「3 台都坏了」—— 人会照着这个数去查一台不存在的机器，
  // 而真正该看的是"同一台反复报"这个更严重的信号。两个数分开给：台 / 条。
  if (p === '/admin/api/codes' && req.method === 'GET') {
    if (!adminAllowed(req)) return denyAdmin(res);
    const days = Math.min(Math.max(Number(url.searchParams.get('days')) || 1, 1), 30);
    const limit = Math.min(Number(url.searchParams.get('limit')) || 20, 100);
    const since = startOfToday(Date.now()) - (days - 1) * 24 * 3600 * 1000;
    const byCode = {};
    for (const row of readIncidentIndex()) {
      const at = Number(row.at) || 0;
      const code = row.code || '';
      // 没设备号的行（早期版本没带）不能进 devs —— 会凭空多出一台叫 undefined 的机器。
      if (at < since || !code || !row.dev) continue;
      const c = byCode[code] ||
        (byCode[code] = { code, label: incLabel(code), count: 0, lastAt: 0, devs: {} });
      c.count++;
      if (at > c.lastAt) c.lastAt = at;
      const d = c.devs[row.dev] ||
        (c.devs[row.dev] = { id: row.dev, count: 0, lastAt: 0 });
      d.count++;
      if (at > d.lastAt) d.lastAt = at;
    }
    const list = Object.keys(byCode).map((k) => {
      const c = byCode[k];
      const devs = Object.keys(c.devs)
        .map((id) => {
          const d = store.devices[id] || {};
          return {
            id,
            no: Number(d.no) || 0,
            note: d.note || '',
            count: c.devs[id].count,
            lastAt: c.devs[id].lastAt,
          };
        })
        .sort((a, b) => b.lastAt - a.lastAt);
      return {
        code: c.code,
        label: c.label,
        count: c.count,
        lastAt: c.lastAt,
        // **去重后的设备数**，不是条数（见上面的注释）。
        devices: devs.length,
        devs,
      };
    }).sort((a, b) => (b.devices - a.devices) || (b.count - a.count) || (b.lastAt - a.lastAt));
    return json(res, 200, {
      now: Date.now(),
      days,
      since,
      total: list.length,
      codes: list.slice(0, limit),
    });
  }

  // 现场包列表：面板点开某一台时拉这个，也是「按 code 看影响几台」的入口。
  if (p === '/admin/api/incidents' && req.method === 'GET') {
    if (!adminAllowed(req)) return denyAdmin(res);
    const dev = url.searchParams.get('dev') || '';
    const code = url.searchParams.get('code') || '';
    const since = Number(url.searchParams.get('since')) || 0;
    const limit = Math.min(Number(url.searchParams.get('limit')) || 50, 200);
    let rows = readIncidentIndex();
    if (dev) rows = rows.filter((x) => x.dev === dev);
    if (code) rows = rows.filter((x) => x.code === code);
    if (since) rows = rows.filter((x) => Number(x.at) >= since);
    return json(res, 200, {
      now: Date.now(),
      total: rows.length,
      // 最新的在前：面板是"刚才出了什么事"，不是档案馆。
      incidents: rows
        .sort((a, b) => Number(b.at) - Number(a.at))
        .slice(0, limit)
        .map((x) => Object.assign({}, x, { label: incLabel(x.code) })),
    });
  }

  // 单个现场包全文。**只读、只按 id 取** —— 不做目录遍历。
  if (p === '/admin/api/incident' && req.method === 'GET') {
    if (!adminAllowed(req)) return denyAdmin(res);
    const dev = safeId(url.searchParams.get('dev'));
    const incId = safeId(url.searchParams.get('id'));
    if (!incId) return json(res, 400, { error: '缺少 id' });
    try {
      const raw = fs.readFileSync(path.join(incidentDir(dev), `${incId}.json`), 'utf8');
      return json(res, 200, { id: incId, dev, pack: JSON.parse(raw) });
    } catch (e) {
      return json(res, 404, { error: '找不到这个现场包（可能已被裁掉）：' + e.message });
    }
  }

  // 每日汇总：面板顶部横幅读它。**只算，不发** —— 邮件通道留着位置，没接。
  if (p === '/admin/api/digest' && req.method === 'GET') {
    if (!adminAllowed(req)) return denyAdmin(res);
    return json(res, 200, digestOf(Date.now()));
  }

  // 汇总邮件地址：只落盘，不发信。
  //
  // 为什么现在就做这一步：留了邮箱却**没有发信**这件事，必须在页面上说清楚，
  // 否则用户填完等一早上，以为通道坏了。所以 `connected:false` 是返回值里
  // 唯一有意义的字段 —— 页面照着它写「预留 · 未接通」。
  if (p === '/admin/api/mailcfg' && req.method === 'POST') {
    if (!adminAllowed(req)) return denyAdmin(res);
    return readBody(req, res, (buf) => {
      let body;
      try {
        body = JSON.parse(buf.toString('utf8'));
      } catch (_) {
        return json(res, 400, { error: '请求不是合法 JSON' });
      }
      const email = String(body.email || '').trim();
      if (email.length > 120 || (email && !/^[^\s@]+@[^\s@]+\.[^\s@]{2,}$/.test(email))) {
        return json(res, 400, { error: '邮箱格式不对（示例：you@163.com）' });
      }
      store.mail = { email, at: Date.now() };
      saveStore();
      return json(res, 200, { ok: true, email, connected: false });
    });
  }

  if (p === '/admin/devices' && req.method === 'GET') {
    if (!adminAllowed(req)) return denyAdmin(res);
    const today = dayKey();
    return json(res, 200, {
      day: today,
      devices: Object.keys(store.devices).map((id) => {
        const d = store.devices[id];
        return { id, note: d.note || '', used: Number(d.days[today] || 0), limit: limitOf(id) };
      }),
    });
  }

  if (p === '/admin/quota' && req.method === 'POST') {
    if (!adminAllowed(req)) return denyAdmin(res);
    return readBody(req, res, (buf) => {
      let body;
      try {
        body = JSON.parse(buf.toString('utf8'));
      } catch (_) {
        return json(res, 400, { error: '请求不是合法 JSON' });
      }
      const id = String(body.id || '').trim();
      const limit = Number(body.limit);
      if (!id || !Number.isFinite(limit) || limit < 0 || limit > 10000) {
        return json(res, 400, { error: '要 { id, limit }，limit 取 0~10000' });
      }
      if (limit > HARD_LIMIT) {
        return json(res, 400, {
          error: `limit 超过单机硬顶 ${HARD_LIMIT}（改 env DAILY_LIMIT 并重启才能提高）`,
        });
      }
      const d = admitDevice(id, null);
      if (!d) return denyDevice(res);
      d.limit = Math.floor(limit);
      if (typeof body.note === 'string') d.note = body.note.slice(0, 40);
      saveStore();
      return json(res, 200, {
        ok: true, id, limit: d.limit, used: Number(d.days[dayKey()] || 0),
      });
    });
  }

  json(res, 404, { error: '不认识的路径：' + p });
});

// ------------------------------------------------------------------ 命令行

function cli() {
  const cmd = process.argv[2];

  // 生成一个够长的固定假 key。pinned 模式用它，或随便要一串口令时也能用。
  if (cmd === 'keygen') {
    console.log(crypto.randomBytes(24).toString('base64url'));
    return true;
  }

  if (cmd === 'issue') {
    const id = process.argv[3];
    if (!id || !/^[A-Za-z0-9_-]{6,32}$/.test(id)) {
      console.error('用法：node relay.js issue <设备ID>（6~32 位字母数字）');
      process.exit(1);
    }
    if (AUTH_MODE === 'pinned') {
      if (!SHARED_KEY) {
        console.error('需要先设 SHARED_KEY（可用 node relay.js keygen 生成）');
        process.exit(1);
      }
    } else if (!SECRET) {
      console.error('需要先设 SECRET，否则签出来的令牌谁都验不过');
      process.exit(1);
    }
    console.log(issueToken(id));
    return true;
  }

  if (cmd === 'devices') {
    loadStoreOrExit();
    const today = dayKey();
    for (const id of Object.keys(store.devices)) {
      const d = store.devices[id];
      console.log(`${id}  今日 ${d.days[today] || 0}/${limitOf(id)}  ${d.note || ''}`);
    }
    return true;
  }
  return false;
}

if (!cli()) {
  // 2026-12-24（方案稿 P0 第 3/5 条）：未显式设 AUTH_MODE / ADMIN_TOKEN 又绑定非回环地址，
  // 直接拒绝启动 —— 原来只打警告然后照常 listen，等于「警告当没看见」。
  // 判定：HOST 不是 127.0.0.1 / ::1 / localhost 就算对外（0.0.0.0、局域网 IP、IPv6 全算）。
  // 回环内随便跑（自测），包括没设 AUTH_MODE、没设 ADMIN_TOKEN 的老用法。
  const loopback = HOST === '127.0.0.1' || HOST === '::1' || HOST === 'localhost';
  if (!loopback) {
    if (!process.env.AUTH_MODE) {
      console.error('[relay] 拒绝启动：监听 ' + HOST + ' 但没设 AUTH_MODE（open 模式不能对公网）'
        + '；设 AUTH_MODE=pinned 或 signed，或只监听 127.0.0.1');
      process.exit(1);
    }
    if (!ADMIN_TOKEN) {
      console.error('[relay] 拒绝启动：监听 ' + HOST + ' 但没设 ADMIN_TOKEN'
        + '；穿透转发来的请求源地址也是 127.0.0.1，没有口令管理接口就是敞开的');
      process.exit(1);
    }
  }
  loadStoreOrExit();
  if (!UPSTREAM_KEY) {
    console.error('[relay] 警告：没设 UPSTREAM_KEY，所有请求都会返回 500');
  }
  if (AUTH_MODE === 'signed' && !SECRET) {
    console.error('[relay] 警告：AUTH_MODE=signed 但没设 SECRET，所有令牌都会失败');
  }
  if (AUTH_MODE === 'pinned' && !SHARED_KEY) {
    console.error('[relay] 警告：AUTH_MODE=pinned 但没设 SHARED_KEY，所有设备都会 401');
  }
  if (AUTH_MODE === 'open' && !loopback) {
    console.error('[relay] 警告：open 模式任何人知道地址就能用，只适合本机自测');
  }
  if (!ADMIN_TOKEN && loopback) {
    console.error('[relay] 警告：没设 ADMIN_TOKEN（回环限本机，穿透映射前必须补上）');
  }
  // 端口被占是最常见的"起不来"：双击了两次、或者旧的窗口还留着、Termux 上 node 没退。
  // 不接这个事件的话 Node 直接抛栈（`throw er; // Unhandled 'error' event`），
  // 那一屏看着像程序坏了，而真正要做的只有一件事：关掉另一个。
  server.on('error', (e) => {
    if (e && e.code === 'EADDRINUSE') {
      console.error(`[relay] 端口 ${PORT} 已被占用 —— 是不是已经开着一个中转了？`
        + '关掉那个窗口再起，或改 relay.env 里的 PORT。');
    } else {
      console.error('[relay] 监听失败：' + (e && e.message));
    }
    process.exit(1);
  });
  server.listen(PORT, HOST, () => {
    console.log(`[relay] 监听 ${HOST}:${PORT}（穿透工具指向 127.0.0.1:${PORT} 即可）`);
    console.log(`[relay] 上游 ${UPSTREAM} · 模式 ${AUTH_MODE} · 每日 ${DAILY_LIMIT} 条`);
    console.log(`[relay] 管理接口：${ADMIN_TOKEN ? 'X-Admin-Token 口令保护' : '仅本机（未设 ADMIN_TOKEN）'}`);
    console.log(`[relay] 设备面板：http://127.0.0.1:${PORT}/admin`
      + (ADMIN_TOKEN ? `?token=${'<ADMIN_TOKEN>'}` : ''));
    console.log(`[relay] 心跳落盘：${REPORTS}`);
    // 更新源：一个目录 + 可选的 GitHub 自动同步。
    // 首次延迟 8 秒再拉 —— 让 listen 先就位，也不跟启动那一串初始化抢 IO。
    console.log(`[relay] 更新包目录：${APK_DIR}`
      + (GH_REPO ? `（每 ${UPDATE_SYNC_MIN} 分钟去 ${GH_REPO} Releases 拉一次）` : '（没配 GH_REPO，只发本地已有的包）'));
    if (GH_REPO) {
      setTimeout(syncFromGitHub, 8000);
      setInterval(syncFromGitHub, Math.max(5, UPDATE_SYNC_MIN) * 60 * 1000);
    }
    console.log(`[relay] 本机自测：curl http://127.0.0.1:${PORT}/healthz`);
    // 放在 listen 回调里，不是启动前：端口真的就位了才开浏览器，
    // 否则那一下必然"无法访问"(ERR_CONNECTION_REFUSED)，看起来像中转没起来。
    openAdminPage();
  });
}

/**
 * 启动后自动打开管理页（`OPEN_ADMIN=1` 时）。
 *
 * 为什么值得做：面板地址带 `?token=`，每次都要先去 relay.env 把值抄出来，
 * 抄错一次就跳成 403。而这一步是每天开机第一件事 —— 手动成本一次不多，
 * 但每天一次就是每天一次。
 *
 * 打不开就只打一行，不抛：Termux 上没有 `xdg-open`，没装桌面的机器上也没有，
 * 那不是错误，只是"这次没帮你开"。
 */
function openAdminPage() {
  if (!/^(1|true|yes|on)$/i.test(String(process.env.OPEN_ADMIN || '').trim())) return;
  const url = `http://127.0.0.1:${PORT}/admin`
    + (ADMIN_TOKEN ? `?token=${encodeURIComponent(ADMIN_TOKEN)}` : '');
  // URL 里只有 base64url / 字母数字，不会出现 shell 元字符；仍然整串加引号。
  const cmd = process.platform === 'win32'
    ? `start "" "${url}"`
    : process.platform === 'darwin'
      ? `open "${url}"`
      : `xdg-open "${url}" 2>/dev/null`;
  try {
    require('child_process').exec(cmd, () => {});
    console.log('[relay] 已打开管理页（不想自动开就把 relay.env 里的 OPEN_ADMIN 去掉）');
  } catch (_) {
    console.log('[relay] 管理页打不开，手动访问：' + url);
  }
}
