#!/usr/bin/env node
/**
 * 一条命令验证「手机那一条路」是否通：门户(8787) → 中转(8021) → 上游模型。
 *
 * 为什么值得单独写：手机上出问题的时候，地址对不对、令牌对不对、中转起没起、
 * 模型还能不能调，四件事混在同一个界面上，而每一条的症状都是「没反应」或
 * 「连不上」。在电脑上把同一条 HTTP 链路按顺序打一遍，能把「哪一段断了」
 * 缩到一行。
 *
 * 用法：
 *   node tools/check-stack.js                    # 全查（含一次真模型调用）
 *   node tools/check-stack.js --no-chat          # 不花额度，只查更新/心跳
 *   node tools/check-stack.js --base https://2700c94a.r71.cpolar.top
 *   node tools/check-stack.js --key phone720.xxxxx
 *
 * 默认 key 取 relay/relay.env 的 SHARED_KEY，配成 `<设备ID>.<SHARED_KEY>`。
 */
'use strict';

const fs = require('node:fs');
const path = require('node:path');

const ROOT = path.resolve(__dirname, '..');
const argv = process.argv.slice(2);
const arg = (name, fallback = '') => {
  const i = argv.indexOf('--' + name);
  if (i >= 0 && argv[i + 1] && !argv[i + 1].startsWith('--')) return argv[i + 1];
  return fallback;
};
const has = (name) => argv.includes('--' + name);

const BASE = (arg('base', 'http://127.0.0.1:8787')).replace(/\/+$/, '');

function sharedKey() {
  const f = path.join(ROOT, 'relay', 'relay.env');
  if (!fs.existsSync(f)) return '';
  for (const line of fs.readFileSync(f, 'utf8').split(/\r?\n/)) {
    if (line.startsWith('SHARED_KEY=')) return line.slice('SHARED_KEY='.length).trim();
  }
  return '';
}
const DEVICE = arg('device', 'phone720');
const KEY = arg('key') || (sharedKey() ? `${DEVICE}.${sharedKey()}` : '');

let pass = 0;
let fail = 0;
const okLine = (m) => { pass++; console.log(`  ok   ${m}`); };
const badLine = (m) => { fail++; console.log(`  FAIL ${m}`); };

async function req(pathname, { method = 'GET', body = null, auth = null, timeout = 45000 } = {}) {
  const headers = {};
  if (auth) headers.authorization = `Bearer ${auth}`;
  if (body) headers['content-type'] = 'application/json';
  const r = await fetch(BASE + pathname, {
    method,
    headers,
    body: body ? JSON.stringify(body) : undefined,
    signal: AbortSignal.timeout(timeout),
  });
  const text = await r.text();
  return { status: r.status, text, json: (() => { try { return JSON.parse(text); } catch { return null; } })() };
}

async function main() {
  console.log(`目标 ${BASE}\n`);

  // 1. 门户活着
  try {
    const h = await req('/api/health', { timeout: 8000 });
    if (h.json && h.json.ok) okLine(`门户在跑（keys=${h.json.keys}，upstreamKeySet=${h.json.upstreamKeySet}）`);
    else badLine(`门户 /api/health 异常：${h.status} ${h.text.slice(0, 120)}`);
  } catch (err) {
    badLine(`门户连不上：${err.message}（先跑 tools/start-all.bat）`);
    console.log('\n后面的检查全部跳过 —— 第一段就断了。');
    return finish();
  }

  // 2. 中转活着（门户代理的那半条）
  try {
    const u = await req('/v1/update');
    if (u.status === 200 && u.json && u.json.code > 0) {
      okLine(`更新接口通：code=${u.json.code} ${u.json.name} ${u.json.size}B`);
    } else {
      badLine(`更新接口异常：${u.status} ${u.text.slice(0, 160)}（门户→中转这一段？）`);
    }
  } catch (err) {
    badLine(`更新接口拿不到：${err.message}`);
  }

  // 3. APK 真能下（大小和 update.json 说的一致）
  try {
    const head = await req('/v1/update/apk', { timeout: 120000 });
    if (head.status === 200) {
      okLine(`APK 能下载（${(head.text.length / 1024 / 1024).toFixed(2)} MB）`);
    } else {
      badLine(`APK 下载失败：${head.status}`);
    }
  } catch (err) {
    badLine(`APK 下载出错：${err.message}`);
  }

  if (!KEY) {
    badLine('没有设备令牌：relay/relay.env 里没有 SHARED_KEY，也没给 --key');
  } else {
    // 4. 心跳（这枚令牌中转认不认）
    try {
      const b = await req('/v1/beat', { method: 'POST', auth: KEY, body: { v: 'check-stack', model: 'preflight' } });
      if (b.status === 200 && b.json && b.json.ok) okLine(`心跳通过（本机编号 #${b.json.no}）`);
      else badLine(`心跳失败：${b.status} ${b.text.slice(0, 160)}`);
    } catch (err) {
      badLine(`心跳出错：${err.message}`);
    }

    // 5. 模型（这枚令牌门户认不认 —— 这一条是「能上报、不能生成回复」的判据）
    if (has('no-chat')) {
      console.log('  skip 模型调用（--no-chat）');
    } else {
      try {
        const c = await req('/v1/chat/completions', {
          method: 'POST',
          auth: KEY,
          timeout: 60000,
          body: { model: 'cn:deepseek-v4-flash', messages: [{ role: 'user', content: '只回复两个字：收到' }], max_tokens: 512, stream: false },
        });
        const content = c.json && c.json.choices && c.json.choices[0] && c.json.choices[0].message
          ? c.json.choices[0].message.content : '';
        if (c.status === 200 && content) okLine(`模型通了：「${String(content).slice(0, 20)}」`);
        else badLine(`模型调用失败：${c.status} ${c.text.slice(0, 200)}`);
      } catch (err) {
        badLine(`模型调用出错：${err.message}`);
      }
    }
  }

  return finish();
}

function finish() {
  console.log(`\n${pass} 项通过，${fail} 项失败`);
  if (fail) {
    console.log('逐段排查：门户(8787) → 中转(8021) → 上游(7863)。哪一段红就修哪一段。');
  }
  process.exit(fail ? 1 : 0);
}

main().catch((err) => {
  console.error('未预期的错误：', err);
  process.exit(1);
});
