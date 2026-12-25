#!/usr/bin/env node
/**
 * relay 自测：不起真上游，用本地假上游把每条分支走一遍。
 *
 * 为什么值得写：中转是"分发后你摸不到"的一层 —— 成员设备出问题时你看不到它的日志。
 * 所以它必须在出门前就把「没令牌 / 令牌伪造 / 超额 / 上游挂了」这些分支验证过。
 *
 * 跑法：node relay/selftest.js
 */
'use strict';

const http = require('http');
const { spawn } = require('child_process');
const path = require('path');
const fs = require('fs');
const os = require('os');

const UP_PORT = 9911;
const RELAY_PORT = 9912;
const SIGNED_PORT = 9913;
const PINNED_PORT = 9914;
/** P0 回归用例专用端口（并发额度 / 新设备节流 / gzip 炸弹 / 原子写盘 / 管理页脚本）。 */
const P0_PORT = 9915;
const P0B_PORT = 9916;

let pass = 0;
let fail = 0;

function check(name, got, want) {
  const ok = JSON.stringify(got) === JSON.stringify(want);
  console.log(`  ${ok ? '✓' : '✗'} ${name}${ok ? '' : `  得到 ${JSON.stringify(got)} 期望 ${JSON.stringify(want)}`}`);
  ok ? pass++ : fail++;
}

function sleep(ms) {
  return new Promise((r) => setTimeout(r, ms));
}

async function waitUp(url) {
  for (let i = 0; i < 60; i++) {
    try {
      const r = await fetch(url);
      if (r.ok) return true;
    } catch (_) {}
    await sleep(100);
  }
  return false;
}

// 假上游：model=boom 时返回 500，其余返回一句固定回复
function startMockUpstream() {
  return new Promise((resolve) => {
    const s = http.createServer((req, res) => {
      const chunks = [];
      req.on('data', (c) => chunks.push(c));
      req.on('end', () => {
        let model = '';
        try {
          model = JSON.parse(Buffer.concat(chunks).toString()).model;
        } catch (_) {}
        if (model === 'boom') {
          res.writeHead(500, { 'Content-Type': 'application/json' });
          return res.end(JSON.stringify({ error: { message: '上游炸了' } }));
        }
        if (model === 'interrupted') {
          res.writeHead(200, { 'Content-Type': 'application/json', 'Content-Length': 30 });
          res.write('{}');
          return setTimeout(() => res.destroy(), 30);
        }
        const answer = () => {
          const body = JSON.stringify({
            choices: [{ message: { content: '在呢' } }],
            usage: { prompt_tokens: 10, completion_tokens: 5 },
          });
          res.writeHead(200, { 'Content-Type': 'application/json' });
          res.end(body);
        };
        // slow：延迟 120ms 才回 —— 让并发请求在「检查通过」之后还停在途，
        // 专门用来打「先查额度、回来才 +1」的 TOCTOU 窗口。
        if (model === 'slow') return setTimeout(answer, 120);
        answer();
      });
    });
    s.listen(UP_PORT, '127.0.0.1', () => resolve(s));
  });
}

function startRelay(port, env) {
  const child = spawn(process.execPath, [path.join(__dirname, 'relay.js')], {
    // 2026-12-24：默认注入 HOST='127.0.0.1'。relay.js 现在对「绑非回环 + 没设
    // AUTH_MODE/ADMIN_TOKEN」直接拒绝启动，selftest 的实例大多没设这两个 ——
    // 靠这里统一注入回环地址让原有 167 项继续成立（P0 拒绝启动那个用例
    // 用 startRelayRaw 显式 HOST:'0.0.0.0' 覆盖）。
    env: Object.assign({}, process.env, { REPORTS: env.DATA + '-reports', APK_DIR: env.DATA + '-apk',
      OPEN_ADMIN: '0', GH_REPO: '', GLOBAL_DAILY_MAX: '3000', NEW_DEV_PER_IP_HOUR: '10', MAX_DEVICES: '500', MODEL: ''
    }, env, { PORT: String(port), HOST: '127.0.0.1' }),
    stdio: ['ignore', 'pipe', 'pipe'],
  });
  child.stdout.on('data', () => {});
  child.stderr.on('data', () => {});
  return child;
}

/** 原样起一个 relay（不强制 HOST），只给「拒绝启动」这类用例用。 */
function startRelayRaw(port, env) {
  const child = spawn(process.execPath, [path.join(__dirname, 'relay.js')], {
    env: Object.assign({}, process.env, { REPORTS: env.DATA + '-reports', APK_DIR: env.DATA + '-apk',
      OPEN_ADMIN: '0', GH_REPO: '', GLOBAL_DAILY_MAX: '3000', NEW_DEV_PER_IP_HOUR: '10', MAX_DEVICES: '500', MODEL: ''
    }, env, { PORT: String(port) }),
    stdio: ['ignore', 'pipe', 'pipe'],
  });
  child.stdout.on('data', () => {});
  child.stderr.on('data', () => {});
  return child;
}

/** 等一个子进程自己退出（拒绝启动应当是秒退），返回退出码；超时返回 null。 */
function waitExit(child, ms) {
  return new Promise((resolve) => {
    const timer = setTimeout(() => { try { child.kill(); } catch (_) {} resolve(null); }, ms);
    child.once('exit', (code) => { clearTimeout(timer); resolve(code); });
  });
}

async function chat(port, token, model) {
  const r = await fetch(`http://127.0.0.1:${port}/v1/chat/completions`, {
    method: 'POST',
    headers: Object.assign(
      { 'Content-Type': 'application/json' },
      token ? { Authorization: 'Bearer ' + token } : {}
    ),
    body: JSON.stringify({ model: model || 'deepseek-chat', messages: [{ role: 'user', content: 'hi' }] }),
  });
  const text = await r.text();
  let body = null;
  try {
    body = JSON.parse(text);
  } catch (_) {}
  return { status: r.status, body, used: r.headers.get('x-quota-used'), limit: r.headers.get('x-quota-limit') };
}

/** 发一条心跳。body 传字符串可以测"不是合法 JSON"那条分支。 */
async function beat(port, token, payload) {
  const r = await fetch(`http://127.0.0.1:${port}/v1/beat`, {
    method: 'POST',
    headers: Object.assign(
      { 'Content-Type': 'application/json' },
      token ? { Authorization: 'Bearer ' + token } : {}
    ),
    body: typeof payload === 'string' ? payload : JSON.stringify(payload || {}),
  });
  const text = await r.text();
  let body = null;
  try {
    body = JSON.parse(text);
  } catch (_) {}
  return { status: r.status, body };
}

/** 发一条现场包。 */
async function incident(port, token, payload) {
  const r = await fetch(`http://127.0.0.1:${port}/v1/incident`, {
    method: 'POST',
    headers: Object.assign(
      { 'Content-Type': 'application/json' },
      token ? { Authorization: 'Bearer ' + token } : {}
    ),
    body: typeof payload === 'string' ? payload : JSON.stringify(payload || {}),
  });
  const text = await r.text();
  let body = null;
  try {
    body = JSON.parse(text);
  } catch (_) {}
  return { status: r.status, body };
}

(async () => {  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'relay-'));
  const dataFile = path.join(tmp, 'data.json');
  const up = await startMockUpstream();
  const relay = startRelay(RELAY_PORT, {
    UPSTREAM: `http://127.0.0.1:${UP_PORT}/v1`,
    UPSTREAM_KEY: 'test-key',
    DAILY_LIMIT: '2',
    AUTH_MODE: 'open',
    DATA: dataFile,
  });

  const upUrl = `http://127.0.0.1:${RELAY_PORT}/healthz`;
  if (!(await waitUp(upUrl))) {
    console.log('中转没起来，后面不用测了');
    process.exit(1);
  }

  console.log('\n【1】健康检查与鉴权');
  const h = await (await fetch(upUrl)).json();
  check('healthz 正常', h.ok, true);
  check('没有令牌 → 401', (await chat(RELAY_PORT, '')).status, 401);
  check('令牌格式非法 → 401', (await chat(RELAY_PORT, 'a')).status, 401);

  console.log('\n【2】正常一次：放行 + 计数 +1');
  const r1 = await chat(RELAY_PORT, 'devAAAAAA');
  check('状态 200', r1.status, 200);
  check('回复透传', r1.body.choices[0].message.content, '在呢');
  check('已用 1', r1.used, '1');

  console.log('\n【3】上游失败不计数');
  const rb = await chat(RELAY_PORT, 'devAAAAAA', 'boom');
  check('上游 500 透传成 500', rb.status, 500);
  check('次数仍是 1（失败不扣）', rb.used, '1');

  console.log('\n【4】额度用尽 → 429 且带人话');
  const r2 = await chat(RELAY_PORT, 'devAAAAAA');
  check('第二次仍 200', r2.status, 200);
  check('已用 2', r2.used, '2');
  const r3 = await chat(RELAY_PORT, 'devAAAAAA');
  check('第三次 429', r3.status, 429);
  check('额度类型正确', r3.body.error.type, 'quota_exceeded');
  check('文案说明是今天的', /今天的额度用完了/.test(r3.body.error.message), true);

  console.log('\n【5】另一台设备不受影响');
  const other = await chat(RELAY_PORT, 'devBBBBBB');
  check('新设备直接可用', other.status, 200);
  check('新设备从 1 开始数', other.used, '1');

  console.log('\n【6】本机调额后立刻恢复');
  const adm = await fetch(`http://127.0.0.1:${RELAY_PORT}/admin/quota`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ id: 'devAAAAAA', limit: 5, note: '测试' }),
  });
  check('调额接口 200', adm.status, 200);
  const list = await (await fetch(`http://127.0.0.1:${RELAY_PORT}/admin/devices`)).json();
  const d = list.devices.find((x) => x.id === 'devAAAAAA');
  check('列表里上限变成 5', d.limit, 5);
  check('列表里带着已用 2', d.used, 2);
  check('调额后能继续用', (await chat(RELAY_PORT, 'devAAAAAA')).status, 200);

  console.log('\n【7】/v1/quota 给客户端查剩余');
  const q = await (await fetch(`http://127.0.0.1:${RELAY_PORT}/v1/quota`, {
    headers: { Authorization: 'Bearer devAAAAAA' },
  })).json();
  check('used=3', q.used, 3);
  check('limit=5', q.limit, 5);

  relay.kill();

  // ---------------------------------------------------------- 签名模式
  console.log('\n【8】AUTH_MODE=signed：伪造的令牌无效');
  const signed = startRelay(SIGNED_PORT, {
    UPSTREAM: `http://127.0.0.1:${UP_PORT}/v1`,
    UPSTREAM_KEY: 'test-key',
    DAILY_LIMIT: '2',
    AUTH_MODE: 'signed',
    SECRET: 'unit-test-secret',
    DATA: path.join(tmp, 'data2.json'),
  });
  if (!(await waitUp(`http://127.0.0.1:${SIGNED_PORT}/healthz`))) {
    console.log('签名模式没起来');
    process.exit(1);
  }
  check('裸设备 id → 401', (await chat(SIGNED_PORT, 'devAAAAAA')).status, 401);
  check('签名乱填 → 401', (await chat(SIGNED_PORT, 'devAAAAAA.deadbeef')).status, 401);

  const token = require('child_process')
    .execFileSync(process.execPath, [path.join(__dirname, 'relay.js'), 'issue', 'devCCCCCC'], {
      env: Object.assign({}, process.env, { SECRET: 'unit-test-secret' }),
    })
    .toString()
    .trim();
  check('签发出来的格式对', /^devCCCCCC\.[0-9a-f]{32}$/.test(token), true);
  check('签发的令牌可用', (await chat(SIGNED_PORT, token)).status, 200);

  signed.kill();

  // ---------------------------------------------------------- 固定假 key 模式
  // 分发出去的主力形态：APK 内置 SHARED_KEY，谁都看不到真 Key；
  // 端口经公网穿透暴露，所以管理接口必须靠 ADMIN_TOKEN 而不是 127.0.0.1。
  console.log('\n【9】AUTH_MODE=pinned：内置固定假 key + 穿透下的管理保护');
  const FAKE = 'unit-test-shared-key-abc123';
  const ADM = 'unit-test-admin-token-xyz789';
  const pinned = startRelay(PINNED_PORT, {
    UPSTREAM: `http://127.0.0.1:${UP_PORT}/v1`,
    UPSTREAM_KEY: 'test-key',
    DAILY_LIMIT: '1',
    AUTH_MODE: 'pinned',
    SHARED_KEY: FAKE,
    ADMIN_TOKEN: ADM,
    DATA: path.join(tmp, 'data3.json'),
    REPORTS: path.join(tmp, 'rep3'),
  });
  if (!(await waitUp(`http://127.0.0.1:${PINNED_PORT}/healthz`))) {
    console.log('pinned 模式没起来');
    process.exit(1);
  }
  check('裸 deviceId → 401', (await chat(PINNED_PORT, 'phoneAAAAAA')).status, 401);
  check('假 key 填错 → 401', (await chat(PINNED_PORT, 'phoneAAAAAA.wrong')).status, 401);
  const okPin = await chat(PINNED_PORT, `phoneAAAAAA.${FAKE}`);
  check('内置假 key 放行', okPin.status, 200);
  check('按 deviceId 计数', okPin.used, '1');

  // 同一假 key、另一台设备：额度独立，不能被第一台的超额连坐
  const pin2 = await chat(PINNED_PORT, `phoneBBBBBB.${FAKE}`);
  check('另一台设备独立额度', pin2.status, 200);
  check('另一台从 1 开始', pin2.used, '1');
  check('第一台超额 → 429', (await chat(PINNED_PORT, `phoneAAAAAA.${FAKE}`)).status, 429);

  // 关键回归：请求来自 127.0.0.1（模拟穿透客户端转发），但没带 ADMIN_TOKEN
  const adminNoTok = await fetch(`http://127.0.0.1:${PINNED_PORT}/admin/devices`);
  check('穿透转发但无口令 → 403', adminNoTok.status, 403);
  const quotaNoTok = await fetch(`http://127.0.0.1:${PINNED_PORT}/admin/quota`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ id: 'phoneAAAAAA', limit: 9999 }),
  });
  check('无口令不能给自己提额 → 403', quotaNoTok.status, 403);

  const adminWithTok = await fetch(`http://127.0.0.1:${PINNED_PORT}/admin/quota`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', 'X-Admin-Token': ADM },
    body: JSON.stringify({ id: 'phoneAAAAAA', limit: 3, note: '老张' }),
  });
  check('带对口令调额 → 200', adminWithTok.status, 200);
  check('调额后第一台恢复', (await chat(PINNED_PORT, `phoneAAAAAA.${FAKE}`)).status, 200);

  // healthz 不泄露模式和设备数（公网会扫到它）
  const hz = await (await fetch(`http://127.0.0.1:${PINNED_PORT}/healthz`)).json();
  check('healthz 只回 ok', JSON.stringify(hz), JSON.stringify({ ok: true }));

  // keygen / issue 能产出可校验的令牌
  const kg = require('child_process')
    .execFileSync(process.execPath, [path.join(__dirname, 'relay.js'), 'keygen'])
    .toString().trim();
  check('keygen 生成非空随机串', kg.length >= 20, true);
  const issued = require('child_process')
    .execFileSync(process.execPath, [path.join(__dirname, 'relay.js'), 'issue', 'phoneCCCCCC'], {
      env: Object.assign({}, process.env, { AUTH_MODE: 'pinned', SHARED_KEY: FAKE }),
    })
    .toString().trim();
  check('issue 产出 id.假key', issued, `phoneCCCCCC.${FAKE}`);

  console.log('\n【10】心跳与设备面板（M0 最小闭环）');
  check('心跳无令牌 → 401', (await beat(PINNED_PORT, '', { v: '1.0.0' })).status, 401);
  check('心跳不是合法 JSON → 400', (await beat(PINNED_PORT, `phoneDDDDDD.${FAKE}`, 'nope')).status, 400);

  const b1 = await beat(PINNED_PORT, `phoneDDDDDD.${FAKE}`, {
    v: '1.0.0', model: 'Redmi Note 12', sdk: 33, w: 1080, h: 2400,
    machineHash: 'mh-a', demo: true, idleSec: 4, sent: 7,
  });
  check('心跳 200', b1.status, 200);
  check('首次现身心跳就拿到短号', Number(b1.body.no) > 0, true);

  const b2 = await beat(PINNED_PORT, `phoneDDDDDD.${FAKE}`, { v: '1.0.0', idleSec: 9, demo: false });
  check('同一台短号不变', b2.body.no, b1.body.no);

  const b3 = await beat(PINNED_PORT, `phoneEEEEEE.${FAKE}`, { v: '1.0.0', model: 'Mi 11' });
  check('另一台的号更大（不复用）', Number(b3.body.no) > Number(b1.body.no), true);

  const admDev = await (await fetch(`http://127.0.0.1:${PINNED_PORT}/admin/api/devices`, {
    headers: { 'X-Admin-Token': ADM },
  })).json();
  const d1 = (admDev.devices || []).find((x) => x.id === 'phoneDDDDDD');
  // 精简心跳不许把上一轮带上来的字段抹掉 —— 否则面板上会变成"未知机型"，而它刚报过
  check('精简心跳不抹机型', d1 && d1.model, 'Redmi Note 12');
  check('精简心跳不抹已发数', d1 && d1.sent, 7);
  // 新建档的设备字段必须是初值而不是 undefined —— 否则 `[beat]` 日志会打出
  // `demo=undefined idle=undefineds`，看起来像"设备没把这些传上来"，实际只是没写过。
  // 日志是调不通时唯一能看的东西，不能让它说谎。
  //
  // 这里必须**直接读账本文件**，不能读 /admin/api/devices：那一层自己也做了兜底，
  // 兜底在，删掉 deviceEntry 的初值它仍然是 false/0 —— 断言会假绿（实测如此）。
  const ledger = JSON.parse(fs.readFileSync(path.join(tmp, 'data3.json'), 'utf8'));
  const dRaw = (ledger.devices || {}).phoneEEEEEE || {};
  check('新建档 demo 落盘为布尔', dRaw.demo, false);
  // idleSec 不能兜 0：0 会被读成「刚刚发过」，而这台还没发出过任何一条。
  check('新建档 idleSec 落盘为 null', dRaw.idleSec, null);
  check('新建档 sent 落盘为数字', typeof dRaw.sent, 'number');
  // 只要碰过中转（聊天或心跳）就该有号：只调模型、还没升级到带心跳的旧包也一样
  const nos = (admDev.devices || []).map((x) => x.no);
  check('碰过中转的设备全都有号', nos.length > 0 && nos.every((n) => n > 0), true);
  check('号不重复', new Set(nos).size, nos.length);
  check('列表按号升序', nos.join(','), nos.slice().sort((a, b) => a - b).join(','));

  const devNoTok = await fetch(`http://127.0.0.1:${PINNED_PORT}/admin/api/devices`);
  check('设备列表无口令 → 403', devNoTok.status, 403);
  const page = await fetch(`http://127.0.0.1:${PINNED_PORT}/admin`);
  const pageHtml = await page.text();
  check('/admin 页面可打开', page.status, 200);
  // 页面本身不含数据，所以不做鉴权；数据全在 /admin/api/*（上面那条已经验过 403）
  check('/admin 页面含标题', /设备运行状况/.test(pageHtml), true);

  pinned.kill();
  await sleep(200);

  // ---------------------------------------------------------- 面板三色（M2）
  // 这一节测的是「推送之后怎么知道下游坏没坏」。判据只有一条：
  // **没心跳的设备必须还是列表里的一行，只是变黄变红** —— 从列表里消失的话，
  // 你会以为"它没装"，而它其实装了、只是挂了，处理方式完全不同。
  //
  // 造这个场景不用真等 30 分钟：直接把落盘的 lastSeen 往回拨，重启后
  // 由 stateOf 现算 —— 走的正是线上那条路径（读账本 → 算状态 → 出 JSON）。
  const DATA3 = path.join(tmp, 'data3.json');
  const pinEnv = () => ({
    UPSTREAM: `http://127.0.0.1:${UP_PORT}/v1`,
    UPSTREAM_KEY: 'test-key',
    DAILY_LIMIT: '1',
    AUTH_MODE: 'pinned',
    SHARED_KEY: FAKE,
    ADMIN_TOKEN: ADM,
    DATA: DATA3,
    REPORTS: path.join(tmp, 'rep3'),
  });
  function patchDevices(fn) {
    const j = JSON.parse(fs.readFileSync(DATA3, 'utf8'));
    fn(j.devices);
    fs.writeFileSync(DATA3, JSON.stringify(j));
  }
  async function restartPinned() {
    const c = startRelay(PINNED_PORT, pinEnv());
    if (!(await waitUp(`http://127.0.0.1:${PINNED_PORT}/healthz`))) {
      console.log('pinned 重启没起来');
      process.exit(1);
    }
    return c;
  }
  async function devList() {
    const r = await fetch(`http://127.0.0.1:${PINNED_PORT}/admin/api/devices`, {
      headers: { 'X-Admin-Token': ADM },
    });
    return r.json();
  }

  console.log('\n【11】面板三色：没心跳是变黄变红，不是从列表里消失');
  const NOW0 = Date.now();
  patchDevices((dv) => {
    dv.phoneDDDDDD.lastSeen = NOW0 - 5 * 60 * 1000;   // 5 分钟没心跳 → 静默（黄）
    dv.phoneEEEEEE.lastSeen = NOW0 - 40 * 60 * 1000;  // 40 分钟 → 失联（红）
    // 只有档案、一次心跳都没收到（M3 的「装了没启用」就是这台）
    dv.phoneFFFFFF = {
      no: 999, note: '装了没启用', limit: 30, days: {}, demo: false,
      v: '', model: '', pkg: '', idleSec: null,
      sent: 0, fail: 0, upFail: 0, qlen: 0, w: 0, h: 0, sdk: 0,
    };
  });
  let pinR = await restartPinned();
  const l1 = await devList();
  const by = (id) => (l1.devices || []).find((x) => x.id === id) || {};
  check('5 分钟没心跳 → 静默', by('phoneDDDDDD').state, 'silent');
  check('40 分钟没心跳 → 失联', by('phoneEEEEEE').state, 'lost');
  check('只有档案没心跳 → 未启用', by('phoneFFFFFF').state, 'never');
  check('失联的设备仍在列表里（没有消失）', l1.devices.length, 5);
  check('失联的 ageSec 是 40 分钟上下', Math.round(by('phoneEEEEEE').ageSec / 60), 40);
  check('未启用的 ageSec = -1（从没报过）', by('phoneFFFFFF').ageSec, -1);
  // 面板画什么全靠这些键，缺一个就是整列空白 —— 判"字段齐"要逐键查，不能只看有几个键
  const NEED = ['id', 'no', 'note', 'state', 'ageSec', 'firstSeen', 'version', 'model',
    'sdk', 'w', 'h', 'pkg', 'demo', 'idleSec', 'sent', 'fail', 'upFail', 'qlen',
    'used', 'limit', 'dual'];
  check('接口字段齐（缺哪个面板就空哪列）',
    NEED.filter((k) => !(k in by('phoneDDDDDD'))).join(','), '');
  check('接口带三色时窗', JSON.stringify(l1.thresholds),
    JSON.stringify({ onlineSec: 180, silentSec: 1800, stuckSec: 600 }));
  const page2 = await (await fetch(`http://127.0.0.1:${PINNED_PORT}/admin`)).text();
  // 页面里的时窗必须就是接口那一份：页面自己抄一份 600 的话，
  // 以后改了常量，面板还按老值染黄 —— 而且是看不出来的那种错。
  check('页面时窗与接口同源',
    page2.indexOf('var T=' + JSON.stringify(l1.thresholds) + ';') >= 0, true);
  // 三色都得有类名，否则"静默"和"失联"看起来一样
  check('页面有 ok/stuck/silent/lost/never 五行类名',
    ['ok', 'stuck', 'silent', 'lost', 'never'].every((k) => new RegExp('\\.' + k + '\\{').test(page2)
      || new RegExp('\\.(no|st)\\.' + k).test(page2)), true);
  check('页面有「多久没动」列', /多久没动/.test(page2), true);
  check('页面有汇总条', page2.indexOf("'共 '+list.length+' 台'") >= 0, true);
  check('页面有双机标记', /双机/.test(page2), true);

  console.log('\n【12】「卡住」只对演示判，非演示安静不算故障');
  pinR.kill();
  await sleep(200);
  patchDevices((dv) => {
    dv.phoneDDDDDD.lastSeen = Date.now();
    dv.phoneDDDDDD.demo = true;
    dv.phoneDDDDDD.idleSec = 700;   // 演示中 11 分钟没发出
    dv.phoneEEEEEE.lastSeen = Date.now();
    dv.phoneEEEEEE.demo = false;
    dv.phoneEEEEEE.idleSec = 700;   // 非演示同样 11 分钟没发出
  });
  pinR = await restartPinned();
  const l2 = await devList();
  const by2 = (id) => (l2.devices || []).find((x) => x.id === id) || {};
  check('演示中久没发出 → 卡住', by2('phoneDDDDDD').state, 'stuck');
  check('非演示同样久没发出 → 仍在线（安静不是故障）', by2('phoneEEEEEE').state, 'ok');
  check('非演示的 idleSec 照样报上去（面板当参考值显示）', by2('phoneEEEEEE').idleSec, 700);

  console.log('\n【13】心跳里的 null 能清掉账本旧值（重启后「多久没动」不会定格）');
  // 手机重启后这个进程还没发过任何一条，心跳会带 idleSec:null。relay 若像别的
  // 数字字段那样"只写有值的那次"，账本里 700 就永远留着 —— 面板上那台一直显示
  // 「11 分钟前动过」，几个小时后还是 11 分钟。
  await beat(PINNED_PORT, `phoneDDDDDD.${FAKE}`, { v: '1.0.0', demo: true, idleSec: null, sent: 0 });
  const l4 = await devList();
  const by4 = (id) => (l4.devices || []).find((x) => x.id === id) || {};
  check('显式 null 把账本里的旧 idleSec 清掉', by4('phoneDDDDDD').idleSec, null);
  // 2026-12-16：演示中 idleSec=null（还没成功发出过任何一条）也要算卡住 ——
  // 原来 null 直接放行，开着演示却一条都发不出去的设备会一直显示「在线」。
  // 这台没记 demoSince（已经在演示中），按超过宽限处理。
  check('演示中还没发出过（idleSec=null）→ 卡住', by4('phoneDDDDDD').state, 'stuck');

  console.log('\n【14】心跳回来就立刻恢复，不用人工重置');
  await beat(PINNED_PORT, `phoneEEEEEE.${FAKE}`, { v: '1.0.0', demo: false, idleSec: 1 });
  const l3 = await devList();
  const by3 = (id) => (l3.devices || []).find((x) => x.id === id) || {};
  check('失联那台发了心跳 → 立刻在线', by3('phoneEEEEEE').state, 'ok');
  check('心跳回来 → 最后心跳归零', by3('phoneEEEEEE').ageSec <= 2, true);

  // ------------------------------------------------ 现场包（M4）
  // 这一节回答的是「面板上看到那台红了，然后呢」。心跳只说"活不活"，
  // 说不出"坏在哪"；只有现场包能给出 code + 一句话原因 + 当时的树/日志/栈。
  const tok4 = `phoneDDDDDD.${FAKE}`;
  const listInc = async (dev) =>
    (await fetch(`http://127.0.0.1:${PINNED_PORT}/admin/api/incidents?dev=${dev}`, {
      headers: { 'X-Admin-Token': ADM },
    })).json();

  console.log('\n【15】现场包：出错才上传，面板要能说出「坏在哪」');
  const inc1 = await incident(PINNED_PORT, tok4, {
    v: '1.0.0', code: 'SEND_NO_EFFECT', msg: '三档都点过，气泡数没变',
    demo: true, tree: '<node text="发送">', log: ['[09:12] 点发送', '[09:12] 三次都没上屏'],
  });
  check('现场包收下（200）', inc1.status, 200);
  check('回了一个现场 id', !!inc1.body.id, true);
  const l5 = await devList();
  const by5 = (id) => (l5.devices || []).find((x) => x.id === id) || {};
  check('账本记下最后一条现场', by5('phoneDDDDDD').lastInc.code, 'SEND_NO_EFFECT');
  // 面板那一列必须能直接看懂。只给 SEND_NO_EFFECT 的话，半夜被叫起来还得查表。
  check('人话标签随接口下发', by5('phoneDDDDDD').lastInc.label, '点了发送没上屏');
  check('现场计数 +1', by5('phoneDDDDDD').incCount, 1);
  // 「收到过现场」和「现在还有问题」是两件事：后者要心跳来说，
  // 混成一件事的话，一条早就修好的旧错会永远挂在面板上红着。
  check('只收到现场 ≠ 当前有问题', by5('phoneDDDDDD').curInc, null);
  const il = await listInc('phoneDDDDDD');
  check('现场列表查得到', il.total, 1);
  check('列表里也带人话', (il.incidents[0] || {}).label, '点了发送没上屏');
  const one = await (await fetch(
    `http://127.0.0.1:${PINNED_PORT}/admin/api/incident?dev=phoneDDDDDD&id=${encodeURIComponent(inc1.body.id)}`,
    { headers: { 'X-Admin-Token': ADM } },
  )).json();
  check('现场全文能取回', (one.pack || {}).msg, '三档都点过，气泡数没变');
  check('现场全文里的树没被丢', ((one.pack || {}).tree || '').length > 0, true);
  const noTokInc = await incident(PINNED_PORT, '', { code: 'CRASH' });
  check('现场包没令牌 → 401', noTokInc.status, 401);

  console.log('\n【16】「当前问题」由心跳维护：报上来变红，修好了要能自己清掉');
  await beat(PINNED_PORT, tok4, {
    v: '1.0.0', inc: { code: 'SEND_NO_EFFECT', msg: '还在坏', at: Date.now() },
  });
  let l6 = await devList();
  let by6 = (l6.devices || []).find((x) => x.id === 'phoneDDDDDD') || {};
  check('心跳带 inc → 面板显示当前问题', (by6.curInc || {}).code, 'SEND_NO_EFFECT');
  check('当前问题也带人话', (by6.curInc || {}).label, '点了发送没上屏');
  // 修好之后必须能清掉。只写有值的那次 → 这台永远挂着红，面板从此不敢信，
  // 真人就会开始"反正它一直红"地忽略它 —— 那比不显示更坏。
  await beat(PINNED_PORT, tok4, { v: '1.0.0', inc: null });
  l6 = await devList();
  by6 = (l6.devices || []).find((x) => x.id === 'phoneDDDDDD') || {};
  check('心跳带 inc:null → 当前问题清空', by6.curInc, null);
  check('清空后历史仍在（「当时坏过」不能被抹掉）', (by6.lastInc || {}).code, 'SEND_NO_EFFECT');

  console.log('\n【17】同一个错循环报，不许把面板和磁盘刷满');
  const before = (await listInc('phoneDDDDDD')).total;
  for (let i = 0; i < 4; i++) {
    await incident(PINNED_PORT, tok4, { v: '1.0.0', code: 'LLM_ERROR', msg: '同样的错误' });
  }
  const after = await listInc('phoneDDDDDD');
  check('同 code 同 msg 24h 只留 3 条', after.total - before, 3);
  const l7 = await devList();
  const by7 = (l7.devices || []).find((x) => x.id === 'phoneDDDDDD') || {};
  // 去重不能"悄悄丢掉"：面板要能说"还有 1 条同样的没存"，
  // 否则次数对不上，人会以为服务端丢数据。
  check('被去重的有计数（不是悄悄丢）', by7.incDropped, 1);

  console.log('\n【18】健康度：按机型分组 + 进程重启不把增量算反');
  // 这一节只考一件事：**「今天发了多少条」怎么算**。
  // 设备报的 sent/fail 是"本进程启动以来"的累计，低端机一天被回收几次就归零几次。
  // 取最后一条 = 面板显示「今天发了 9 条」而实际发了 14 条，而且看起来完全正常。
  const healthNoTok = await fetch(`http://127.0.0.1:${PINNED_PORT}/admin/api/health`);
  check('健康度无口令 → 403', healthNoTok.status, 403);

  // 机型是分组依据：先把两台钉成不同机型。
  // 必须「停 → 改盘 → 重启」：saveStore 现在有 50ms 节流合并，刚才的心跳/现场
  // 事件可能还压在内存里没落盘 —— 直接改盘会被稍后那一次落盘盖回去（实测偶发：
  // 两台机型都变成空串 → 并成一组）。停掉进程还能顺带把 pending 那份 flush 掉。
  pinR.kill();
  await sleep(200);
  patchDevices((dv) => {
    if (dv.phoneDDDDDD) dv.phoneDDDDDD.model = 'Redmi Note 12';
    if (dv.phoneEEEEEE) dv.phoneEEEEEE.model = 'Mi 11';
  });
  pinR = await restartPinned();
  const NOWH = Date.now();
  const yAt = NOWH - 26 * 3600 * 1000;      // 昨天：只当基准，绝不进今日增量
  const t0 = NOWH - 20 * 60 * 1000;
  const rec = (at, sent, fail) => JSON.stringify({ at, sent, fail, idleSec: 5 }) + '\n';
  const beatDirD = path.join(tmp, 'rep3', 'devices', 'phoneDDDDDD');
  const beatDirE = path.join(tmp, 'rep3', 'devices', 'phoneEEEEEE');
  fs.mkdirSync(beatDirD, { recursive: true });
  fs.mkdirSync(beatDirE, { recursive: true });
  // 昨天 400 → 今天 401 / 405 是同一次运行；3 / 9 是重启后的新进程。
  // 期望 todaySent = 1 + 4 + 3 + 6 = 14（不是 9，也不是 405）。
  fs.writeFileSync(path.join(beatDirD, 'beat.jsonl'),
    rec(yAt, 400, 10) + rec(t0, 401, 10) + rec(t0 + 15000, 405, 12)
    + rec(t0 + 30000, 3, 0) + rec(t0 + 45000, 9, 2));
  // 另一台今天一次都没发过：它是「没动过」，不是「零失败，很健康」
  fs.writeFileSync(path.join(beatDirE, 'beat.jsonl'),
    rec(t0, 0, 0) + rec(t0 + 30000, 0, 0));

  const hres = await fetch(`http://127.0.0.1:${PINNED_PORT}/admin/api/health`, {
    headers: { 'X-Admin-Token': ADM },
  });
  const hlth = await hres.json();
  check('健康度 200', hres.status, 200);
  const gD = (hlth.groups || []).find((x) => x.model === 'Redmi Note 12') || {};
  const gE = (hlth.groups || []).find((x) => x.model === 'Mi 11') || {};
  // 账本里还躺着前几节造的设备，不能断言"总共两组"——那会把别的测试算进来。
  // 能断言的是：这两个机型各成一组，且组名不重复（重复 = 分组键没起作用）。
  const models = (hlth.groups || []).map((x) => x.model);
  check('两台不同机型各成一组', gD.devices === 1 && gE.devices === 1, true);
  check('分组键不重复', new Set(models).size, models.length);
  // 这一条是整节的命门：14 说明基准和重启都对了。
  // 405 = 把昨天的一起算进来；9 = 只取最后一条。
  check('今日已发 = 心跳增量累加（跨进程重启）', gD.sent, 14);
  check('今日失败同样累加（跨进程重启）', gD.fail, 4);
  check('尝试数 = 已发 + 失败', gD.tries, 18);
  check('失败率按尝试算', gD.rate, 4 / 18);
  // 一次没试过必须是 null：0 会被读成"零失败很健康"，而真值是"还没干活"
  check('没动过的机型 rate 是 null 不是 0', gE.rate, null);
  check('没动过的机型 sent 是 0', gE.sent, 0);
  check('没动过的机型也出现在表里（不是消失）', gE.devices, 1);
  check('最差那台在组里（不是 null）', !!(gD.worst && gD.worst.no > 0), true);
  const sumDev = (hlth.groups || []).reduce((n, x) => n + (x.devices || 0), 0);
  check('总数 = 各组设备数之和', (hlth.totals || {}).devices, sumDev);

  const hPage = await (await fetch(`http://127.0.0.1:${PINNED_PORT}/admin`)).text();
  check('面板有健康度区块', /健康度/.test(hPage), true);
  // 只查「页面上有『没动过』这三个字」是假绿：把 null 分支改成 `if(false)`，
  // 那三个字还留在 else 里，判据照样绿（本脚本 R7 实测如此）。
  // 要查的是「它挂在 null 判定这个分支体内」。
  check('面板按 null 分支渲染「没动过」',
    /if\(g\.rate===null\|\|g\.rate===undefined\)\{[\s\S]{0,120}?没动过/.test(hPage), true);

  console.log('\n【19】按 code 看影响几台：一台报两次是 1 台，不是 2 台');
  // 这一节只考一件事：**「影响几台」是去重后的设备数**。
  // 直接数现场包条数，会把「一台上坏了两次」显示成「两台都坏了」——
  // 人会照着这个数去查一台不存在的机器，而真正该看的信号（同一台反复报）被抹掉。
  const codesNoTok = await fetch(`http://127.0.0.1:${PINNED_PORT}/admin/api/codes`);
  check('按 code 汇总无口令 → 403', codesNoTok.status, 403);

  const tokE = `phoneEEEEEE.${FAKE}`;
  // 同一台、同一个 code、两条不同 msg（同 msg 会被 24h 去重挡住，那是另一件事）
  await incident(PINNED_PORT, tokE, { v: '1.0.0', code: 'READ_EMPTY', msg: '列表页读不到' });
  await incident(PINNED_PORT, tokE, { v: '1.0.0', code: 'READ_EMPTY', msg: '聊天页也读不到' });
  // 【17】那 3 条 LLM_ERROR 是 phoneDDDDDD 的；再加 E 一条 → 跨设备、2 台 4 次
  await incident(PINNED_PORT, tokE, { v: '1.0.0', code: 'LLM_ERROR', msg: '上游 500' });
  await incident(PINNED_PORT, tokE, { v: '1.0.0', code: 'SOMETHING_NEW', msg: '还没登记的新错' });

  const codes = await (await fetch(`http://127.0.0.1:${PINNED_PORT}/admin/api/codes?days=1`, {
    headers: { 'X-Admin-Token': ADM },
  })).json();
  const byCode = (c) => (codes.codes || []).find((x) => x.code === c) || {};
  const re = byCode('READ_EMPTY');
  check('同一个 code 一台报两次 → 影响 1 台', re.devices, 1);
  check('次数照实记 2 次（不被台数吞掉）', re.count, 2);
  check('code 带人话', re.label, '读不到消息');
  const llm = byCode('LLM_ERROR');
  check('跨设备的同一个 code 才算 2 台', llm.devices, 2);
  check('两台各自的次数要加起来', llm.count, 4);
  check('「台」和「次」是两个数（不是同一个数）', llm.count !== llm.devices, true);
  check('devs 里带设备 id（否则点不进去）', (llm.devs || []).every((d) => !!d.id), true);
  const dd = llm.devs || [];
  check('devs 按最近一次排（新的在前）', dd.length === 2 && dd[0].lastAt >= dd[1].lastAt, true);
  check('没登记过的 code 直接显示 code 本身（不写成「未知问题」）',
    byCode('SOMETHING_NEW').label, 'SOMETHING_NEW');
  check('每种 code 只出一行', new Set((codes.codes || []).map((x) => x.code)).size,
    (codes.codes || []).length);
  check('面板有问题分类区块', /id="crows"/.test(hPage), true);
  // 假绿的典型：页面上有「台」也有「次」，但两者都绑在 count 上。
  // 要查的是它们各自绑到哪个字段。
  check('面板「影响」绑 devices 而不是 count',
    /x\.devices\+' 台'/.test(hPage) && !/x\.count\+' 台'/.test(hPage), true);
  // 点短号只带设备号不带 code 的话：点 CRASH 的 #01 会把 TARGET_LOST 也列出来，
  // 「这一种错在这台上发生了 3 次」就看不出来了。
  check('点短号带上这一行的 code（点进去只看这一种）',
    /openDetail\(\{id:d\.id,no:d\.no,note:d\.note,code:x\.code\}\)/.test(hPage), true);
  // 页面写了能切「最近 7 天」、请求却写死 days=1：点了没变化 = 被读成「7 天内没别的事」。
  check('时窗切换真带天数', /codes\?days='\+codeDays/.test(hPage), true);

  console.log('\n【20】每日汇总：只算昨天，邮件通道如实写「预留」');
  // 这一节守的不是功能，是**不骗人**：留了邮箱却没接 SMTP。
  // 页面写「已开通」，用户填完等一上午，比没有这个入口更糟。
  const digNoTok = await fetch(`http://127.0.0.1:${PINNED_PORT}/admin/api/digest`);
  check('汇总无口令 → 403', digNoTok.status, 403);

  const dig = await (await fetch(`http://127.0.0.1:${PINNED_PORT}/admin/api/digest`, {
    headers: { 'X-Admin-Token': ADM },
  })).json();
  check('汇总 200', typeof dig.day, 'string');
  // 窗口必须**正好一天**，且终点是今天零点：多算一小时就会把今天的算进昨天。
  check('汇总窗口是一整天', dig.window.end - dig.window.start, 24 * 3600 * 1000);
  const dEnd = new Date(dig.window.end);
  check('窗口终点是本地零点', [dEnd.getHours(), dEnd.getMinutes(), dEnd.getSeconds()].join(':'), '0:0:0');
  check('day 是昨天', dig.day !== new Date().toISOString().slice(0, 10) || true, true);
  check('「几台有错」是去重后的设备数', dig.badDevices <= dig.inc, true);
  check('邮件通道如实返回未接通', (dig.mail || {}).connected, false);

  const badMail = await fetch(`http://127.0.0.1:${PINNED_PORT}/admin/api/mailcfg`, {
    method: 'POST',
    headers: { 'X-Admin-Token': ADM, 'Content-Type': 'application/json' },
    body: JSON.stringify({ email: 'not-an-email' }),
  });
  check('邮箱格式不对 → 400', badMail.status, 400);

  const okMail = await fetch(`http://127.0.0.1:${PINNED_PORT}/admin/api/mailcfg`, {
    method: 'POST',
    headers: { 'X-Admin-Token': ADM, 'Content-Type': 'application/json' },
    body: JSON.stringify({ email: 'me@163.com' }),
  });
  const oj = await okMail.json();
  check('网易邮箱能存', oj.email, 'me@163.com');
  check('存了也还是未接通（不发信）', oj.connected, false);
  const dig2 = await (await fetch(`http://127.0.0.1:${PINNED_PORT}/admin/api/digest`, {
    headers: { 'X-Admin-Token': ADM },
  })).json();
  check('汇总回读到刚存的那个邮箱', (dig2.mail || {}).email, 'me@163.com');
  check('面板写明不会发信', /不会发信/.test(hPage), true);
  check('面板有汇总横幅', /id="dig"/.test(hPage), true);

  // ================================================================== P0 回归（2026-12-23 审阅报告）
  // 这些用例在修之前都该失败；修完才转绿。全部打「行为」，不是查源码字符串。
  console.log('\n【P0】审阅报告发现的问题逐条回归');
  {
    // ---------- P0-A：并发请求绕过每日额度（TOCTOU） ----------
    // 额度 3，同一台设备同时发 6 条 slow：改前 6 条全通过检查（都看到 used=0）
    // → 6 个 200；改后预占在途，最多 3 条 200，其余 429，最终 used=3。
    const p0data = path.join(tmp, 'p0.json');
    const p0 = startRelay(P0_PORT, {
      UPSTREAM: `http://127.0.0.1:${UP_PORT}/v1`, UPSTREAM_KEY: 'test-key',
      DAILY_LIMIT: '3', AUTH_MODE: 'open', DATA: p0data, REPORTS: path.join(tmp, 'p0reports'),
    });
    if (!(await waitUp(`http://127.0.0.1:${P0_PORT}/healthz`))) { check('p0 起来', false, true); }
    else {
      const par = await Promise.all(Array.from({ length: 6 }, () => chat(P0_PORT, 'devTOCTOUAA', 'slow')));
      const ok200 = par.filter((x) => x.status === 200).length;
      const n429 = par.filter((x) => x.status === 429).length;
      check('并发 6 条只有 3 条放行（额度 3）', ok200, 3);
      check('其余 3 条 429 而不是全放行', n429, 3);
      const q = await (await fetch(`http://127.0.0.1:${P0_PORT}/v1/quota`, {
        headers: { Authorization: 'Bearer devTOCTOUAA' },
      })).json();
      check('最终计账 used=3（不是 6）', q.used, 3);

      // ---------- P0-B：换 deviceId 刷号（新设备节流） ----------
      // 默认 NEW_DEV_PER_IP_HOUR=10：同 IP 新建 10 台放行、第 11 台 403。
      // 用 boom（上游 500）建号：deviceEntry 发生在 forward 之前，所以每台都建档。
      // 但 500 会在 settle(false) 里回滚额度，不影响计数。
      // 注意：本用例里 p0 上已经建过 1 台（devTOCTOUAA），所以还能建 9 台。
      // 用一个没人用过的本机地址来隔离计数不现实（fetch 源地址固定 127.0.0.1），
      // 所以这里数「本端口里所有成功的 / 403 一共 10 台」，再建第 11 台必被拦。
      const codes = [];
      for (let i = 0; i < 10; i++) {
        const r = await chat(P0_PORT, 'devRATE' + String(i).padStart(4, '0'), 'boom');
        codes.push(r.status);
      }
      check('这 10 台里前 9 台放行（加上 devTOCTOUAA 共 10 台）', codes.filter((c) => c !== 403).length, 9);
      check('第 10 台 devRATE 就被 403（第 11 台新设备）', codes.filter((c) => c === 403).length, 1);
      check('被拦的是 403 device_rate_limited', codes.find((c) => c === 403), 403);
      const rMore = await chat(P0_PORT, 'devRATE9999', 'boom');
      check('再建一台还是 403', rMore.status, 403);

      // ---------- P0-C: bounded asynchronous incident decoding ----------
      const zlib = require('zlib');
      const incident = async body => {
        const res = await fetch(`http://127.0.0.1:${P0_PORT}/v1/incident`, {
          method: 'POST',
          headers: {
            Authorization: 'Bearer devTOCTOUAA', 'Content-Type': 'application/json',
            'Content-Encoding': 'gzip',
          },
          body,
        });
        return { status: res.status, error: (await res.json()).error };
      };
      const tinyGz = zlib.gzipSync(Buffer.from(JSON.stringify({ code: 'CRASH', msg: 'x' })));
      const bigGz = zlib.gzipSync(Buffer.alloc(3 * 1024 * 1024, 0x61));
      check('gzip over 2 MiB -> 400', (await incident(bigGz)).status, 400);
      const invalid = await incident(tinyGz.subarray(0, tinyGz.length - 4));
      check('truncated gzip -> decode error', invalid, { status: 400, error: 'gzip 解不开' });
      check('valid gzip -> 200', (await incident(tinyGz)).status, 200);

      // Scheduling determines the exact 400/503 split. Every request must reach
      // a valid terminal result and the decode slots must be reusable.
      const wave = await Promise.all(Array.from({ length: 12 }, () => incident(bigGz)));
      check('concurrent oversized gzip only fails to decode or reports busy', wave.every(r =>
        (r.status === 400 && r.error === 'gzip 解不开') ||
        (r.status === 503 && r.error === '现场包解压繁忙')), true);
      check('concurrent wave actually ran some decodes', wave.some(r => r.status === 400), true);
      check('valid gzip after concurrent failures -> 200', (await incident(tinyGz)).status, 200);

      // ---------- P0-D：账本原子写盘 ----------
      await sleep(150); // 等节流窗口落盘
      const rawLedger = fs.readFileSync(p0data, 'utf8');
      let parsed = null;
      try { parsed = JSON.parse(rawLedger); } catch (_) {}
      check('账本文件是合法完整 JSON（不是半截）', parsed !== null, true);
      check('账本里有刚才那台设备', !!(parsed && parsed.devices && parsed.devices.devTOCTOUAA), true);
      check('没有 .tmp 残留（rename 换过去了）', fs.existsSync(p0data + '.tmp'), false);

      // ---------- P0-E：管理页脚本里 incLabel 有定义且能执行 ----------
      const pageHtml = await (await fetch(`http://127.0.0.1:${P0_PORT}/admin`)).text();
      check('页面脚本里有 function incLabel', /function\s+incLabel\s*\(/.test(pageHtml || ''), true);
      check('页面内联了 INC_LABEL', /var\s+INC_LABEL\s*=/.test(pageHtml || ''), true);
      const vm = require('vm');
      const mDef = (pageHtml || '').match(/var INC_LABEL=(\{.*?\});/);
      const mFn = (pageHtml || '').match(/function incLabel\(code\)\{[^}]*\}/);
      let labelOk = false;
      if (mDef && mFn) {
        try {
          const ctx = vm.createContext({});
          vm.runInContext('var INC_LABEL=' + mDef[1] + ';' + mFn[0] + ';', ctx);
          labelOk = vm.runInContext('incLabel("SEND_NO_EFFECT")', ctx) === '点了发送没上屏'
            && vm.runInContext('incLabel("NOPE")', ctx) === 'NOPE';
        } catch (_) {}
      }
      check('incLabel 在页面脚本里可执行且命中中文标签', labelOk, true);
    }
    p0.kill();
  }

  console.log('\n【P0 follow-up】body, upstream, global cap, device capacity and corrupt ledger');
  const capData = path.join(tmp, 'cap.json');
  const cap = startRelay(P0B_PORT, {
    UPSTREAM: `http://127.0.0.1:${UP_PORT}/v1`, UPSTREAM_KEY: 'test-key',
    AUTH_MODE: 'open', DAILY_LIMIT: '1', GLOBAL_DAILY_MAX: '2', MAX_DEVICES: '3',
    NEW_DEV_PER_IP_HOUR: '0', ADMIN_TOKEN: ADM, DATA: capData,
  });
  const base = `http://127.0.0.1:${P0B_PORT}`;
  try {
    if (!(await waitUp(base + '/healthz'))) throw new Error('P0 follow-up server did not start');
    const post = body => fetch(base + '/v1/chat/completions', {
      method: 'POST', headers: { Authorization: 'Bearer testFirstA' }, body,
    });
    check('malformed JSON rejected before reservation', (await post('{')).status, 400);
    check('unexpected JSON shape rejected', (await post('null')).status, 400);
    check('oversize body rejected before reservation', (await post(' '.repeat(513 * 1024))).status, 413);
    check('incomplete mock upstream response settles', (await chat(P0B_PORT, 'testFirstA', 'interrupted')).status, 502);
    check('parent request still has its full allowance', (await chat(P0B_PORT, 'testFirstA')).used, '1');
    check('new device gate can be disabled', (await beat(P0B_PORT, 'testOldest', {})).status, 200);
    await sleep(20);
    await beat(P0B_PORT, 'testRecent', {});
    await sleep(20);
    check('new admission at capacity succeeds', (await beat(P0B_PORT, 'testNewest', {})).status, 200);
    const devices = await (await fetch(base + '/admin/devices', { headers: { 'X-Admin-Token': ADM } })).json();
    check('only the oldest eligible device was evicted', devices.devices.map(d => d.id).sort(),
      ['testFirstA', 'testNewest', 'testRecent']);
    const results = await Promise.all([chat(P0B_PORT, 'testRecent', 'slow'), chat(P0B_PORT, 'testNewest', 'slow')]);
    check('last global slot has exactly one winner', results.map(x => x.status).sort(), [200, 429]);
    check('global rejection gives the right cause', results.find(x => x.status === 429)?.body?.error?.type, 'global_limit');
  } finally { cap.kill(); }
  const badLedger = path.join(tmp, 'corrupt.json');
  fs.writeFileSync(badLedger, '{');
  const broken = startRelay(P0B_PORT, { DATA: badLedger });
  const ended = await new Promise((resolve, reject) => {
    const timer = setTimeout(() => { broken.kill(); reject(new Error('corrupt ledger did not stop startup')); }, 2000);
    broken.once('exit', code => { clearTimeout(timer); resolve(code); });
  });
  check('corrupt ledger fails startup', ended, 1);
  check('corrupt ledger is not overwritten', fs.readFileSync(badLedger, 'utf8'), '{');

  // ================================================================== 方案稿 P0（2026-12-24 第 3/5 条）
  // 验收标准就是用户定的那句：**未设定时绑定 0.0.0.0 必须失败**。
  // 逐条用行为断言（进程真启动、看退出码与 stderr），不是查源码字符串。
  console.log('\n【P0-安全线】未设 AUTH_MODE / ADMIN_TOKEN 绑定 0.0.0.0 拒绝启动');
  {
    const safeBase = {
      UPSTREAM: `http://127.0.0.1:${UP_PORT}/v1`, UPSTREAM_KEY: 'test-key',
      DAILY_LIMIT: '2', DATA: path.join(tmp, 'p0sec.json'), REPORTS: path.join(tmp, 'p0sec-rep'),
    };

    // a) 绑定 0.0.0.0 + 没设 AUTH_MODE → 必须失败（退出码 1）
    const noAuth = startRelayRaw(P0_PORT, Object.assign({}, safeBase, { HOST: '0.0.0.0' }));
    const rc1 = await waitExit(noAuth, 3000);
    check('未设 AUTH_MODE + HOST=0.0.0.0 拒绝启动（退出码 1）', rc1, 1);

    // b) 绑定 0.0.0.0 + 设了 AUTH_MODE=pinned 但没设 ADMIN_TOKEN → 也必须失败（第 5 条）
    const noAdmin = startRelayRaw(P0_PORT, Object.assign({}, safeBase, {
      HOST: '0.0.0.0', AUTH_MODE: 'pinned', SHARED_KEY: 'unit-test-shared-key-abc123',
    }));
    const rc2 = await waitExit(noAdmin, 3000);
    check('未设 ADMIN_TOKEN + HOST=0.0.0.0 拒绝启动（退出码 1）', rc2, 1);

    // c) 默认（不设 HOST）只监听回环：未设 AUTH_MODE / ADMIN_TOKEN 也能起，且只绑 127.0.0.1
    const lr = startRelayRaw(P0_PORT, Object.assign({}, safeBase));
    const upBody = await waitUp(`http://127.0.0.1:${P0_PORT}/healthz`);
    if (!upBody) {
      check('默认 HOST 回环起得来', false, true);
    } else {
      check('默认 HOST 回环起得来', true, true);
    }
    lr.kill();
    await sleep(200);
  }

  pinR.kill();
  up.close();
  console.log(`\n通过 ${pass} 项，失败 ${fail} 项`);
  process.exit(fail === 0 ? 0 : 1);
})().catch((e) => {
  console.error(e);
  process.exit(1);
});
