#!/usr/bin/env node
/**
 * 把 GitHub 上最新的一版装进 relay/apk/ —— 一条命令，不再手动下载再改名。
 *
 * 背景：CI 现在每次 push 到 main 都会发一个 tag 为 `latest` 的 Release
 * （见 .github/workflows/build.yml）。于是「最新一包」有一个恒定地址：
 *
 *   https://github.com/<owner>/<repo>/releases/latest/download/<asset>.apk
 *
 * 但 relay 要的目录形状是 `app-<code>.apk` + `update.json`（code 从**文件名**
 * 里数，update.json 里的 file 要和文件名对上）。这两步人工做必然出错：
 * 忘了改名 → code=0 → App 报「更新接口没有 code 字段」；忘了改 json 的 file →
 * 校验时候 sha256 对不上或者干脆发错文件。
 *
 * 所以这里一次做完：下载 → 校验 sha256/字节数 → 按 code 改名 → 写 update.json
 * → 删掉上一版。任何一步不对就**什么都不留**（先写 .part 再 rename）。
 *
 * 用法：
 *   node tools/fetch-apk.js                # 拉最新，落进 relay/apk/
 *   node tools/fetch-apk.js --dry          # 只打印会做什么
 *   node tools/fetch-apk.js --repo a/b     # 换仓库
 *   node tools/fetch-apk.js --proxy http://127.0.0.1:7890   # 强制走代理
 *
 * 为什么用 curl 而不是 node 的 fetch：fetch 不认系统代理，也不认 HTTPS_PROXY，
 * 而这台机器直连 github.com 是 000（见用户级记忆）。curl 天生支持 --proxy，
 * 且 Windows 10+ 自带。
 */
'use strict';

const { spawnSync } = require('node:child_process');
const crypto = require('node:crypto');
const fs = require('node:fs');
const path = require('node:path');

const ROOT = path.resolve(__dirname, '..');
const APK_DIR = path.join(ROOT, 'relay', 'apk');

const argv = process.argv.slice(2);
const arg = (name, fallback = '') => {
  const i = argv.indexOf('--' + name);
  if (i >= 0 && argv[i + 1] && !argv[i + 1].startsWith('--')) return argv[i + 1];
  return fallback;
};
const flag = (name) => argv.includes('--' + name);
const dry = flag('dry');

function curlBin() {
  for (const c of ['curl.exe', 'curl']) {
    const r = spawnSync(c, ['-V'], { encoding: 'utf8' });
    if (r.status === 0) return c;
  }
  return null;
}
const CURL = curlBin();

function curl(args) {
  const r = spawnSync(CURL, args, { encoding: 'utf8', maxBuffer: 64 * 1024 * 1024 });
  return { ok: r.status === 0, out: r.stdout || '', err: (r.stderr || '').trim() };
}

// 直连先试一次；不通再走代理。名单里放常见的本机代理口，
// 省得每次都手动 --proxy（这台机器上 Clash 是 7890）。
function proxyCandidates() {
  const out = [];
  for (const v of [process.env.HTTPS_PROXY, process.env.https_proxy, process.env.HTTP_PROXY, process.env.http_proxy]) {
    if (v) out.push(v.replace(/\/+$/, ''));
  }
  const forced = arg('proxy');
  if (forced) return [forced];
  out.push('http://127.0.0.1:7890');
  return [...new Set(out)];
}

/** 先直连，失败再逐个试代理。返回 {body, proxy} 或抛错。 */
function httpGet(url, { headers = [], timeout = 120 } = {}) {
  const base = ['-sS', '-L', '--fail', '--max-time', String(timeout)];
  for (const h of headers) base.push('-H', h);
  const tries = [null, ...proxyCandidates()];
  let lastErr = '';
  for (const proxy of tries) {
    const args = [...base];
    if (proxy) args.push('--proxy', proxy);
    args.push(url);
    const r = curl(args);
    if (r.ok && r.out) return { body: r.out, proxy: proxy || 'direct' };
    lastErr = r.err || '空响应';
  }
  throw new Error(`拿不到 ${url}：${lastErr}`);
}

function download(url, outFile, { timeout = 300, proxy = null } = {}) {
  const args = ['-sS', '-L', '--fail', '--retry', '2', '--max-time', String(timeout)];
  if (proxy) args.push('--proxy', proxy);
  args.push('-o', outFile, url);
  const r = curl(args);
  if (!r.ok) throw new Error(`下载失败 ${url}：${r.err}`);
}

function repoFromGit() {
  const r = spawnSync('git', ['config', '--get', 'remote.origin.url'], { cwd: ROOT, encoding: 'utf8' });
  const url = (r.stdout || '').trim();
  const m = /github\.com[:/]+([^/]+)\/(.+?)(?:\.git)?$/.exec(url);
  return m ? `${m[1]}/${m[2]}` : '';
}

function sha256(file) {
  const h = crypto.createHash('sha256');
  h.update(fs.readFileSync(file));
  return h.digest('hex');
}

/**
 * 不经 API 的兜底：`releases/latest/download/` 是 GitHub 的静态资产路径。
 *
 * 顺序是「先 API、403 再降级」，不是反过来：
 *   · API 给的信息更全（tag、发布时间、完整资产列表）；
 *   · 但匿名额度只有 60 次/小时，一次 CI 轮询就能耗掉，而这边是**另一套额度**、
 *     宽松得多 —— 2026-12-14 实测：API 403 的同时，这条静态路径 200。
 *
 * 拼出来的对象和 API 返回同形，后面的下载/校验逻辑一行都不用改。
 */
function latestByDownload(repo) {
  const base = `https://github.com/${repo}/releases/latest/download/`;
  let meta;
  try {
    meta = JSON.parse(httpGet(base + 'update.json', { timeout: 45 }).body);
  } catch (_) {
    return null;
  }
  const code = Number(meta.code) || 0;
  if (code <= 0) return null;
  const asset = String(meta.asset || 'app-release.apk').trim() || 'app-release.apk';
  return {
    _viaDownload: true,
    tag_name: String(meta.name || '').trim() || `code ${code}`,
    name: String(meta.notes || '').trim(),
    published_at: new Date(Number(meta.publishedAt) || Date.now()).toISOString(),
    assets: [
      { name: asset, size: Number(meta.size) || 0, browser_download_url: base + asset },
      { name: 'update.json', size: 0, browser_download_url: base + 'update.json' },
    ],
  };
}

function main() {
  if (!CURL) {
    console.error('[x] 找不到 curl。Windows 10+ 自带，或装一个再跑。');
    process.exit(1);
  }
  const repo = arg('repo') || repoFromGit();
  if (!/^[^/]+\/[^/]+$/.test(repo)) {
    console.error('[x] 认不出仓库。用 --repo owner/repo 指定。');
    process.exit(1);
  }

  const api = `https://api.github.com/repos/${repo}/releases/latest`;
  console.log(`[1/4] 查最新 release：${repo}`);
  const headers = ['Accept: application/vnd.github+json', 'User-Agent: autoreply-fetch-apk'];
  if (process.env.GH_TOKEN) headers.push(`Authorization: Bearer ${process.env.GH_TOKEN}`);

  let rel;
  try {
    rel = JSON.parse(httpGet(api, { headers }).body);
  } catch (err) {
    // 匿名 API 只有 60 次/小时，403 是最常见的一种失败；但它**不等于拿不到包** ——
    // `releases/latest/download/` 那条静态路径走的是另一套额度。所以先降级、后报错：
    // 直接甩一句「去建个 token」等于把一件本来能自动完成的事推给人。
    rel = latestByDownload(repo);
    if (rel) {
      console.warn(`[!] API 不通（${String(err.message).slice(0, 80)}…），改走 releases/latest/download/`);
    } else {
      console.error(`[x] ${err.message}`);
      // 404 和「连不上」是两件事：前者要去补 Release，后者才是网络/代理。
      // 混在一起报，第一反应一定是去查代理，然后发现代理明明是好的。
      if (/\b(403|429)\b/.test(err.message)) {
        console.error('    API 限流（匿名 60 次/小时），静态下载路径也没拿到 update.json：');
        console.error('    先确认 release 真的出了（打开 release 页面看一眼），');
        console.error('    要绕过限流就设 GH_TOKEN=<一个只读 token> 再跑。');
      } else if (/\b404\b/.test(err.message)) {
        console.error(`    仓库 ${repo} 还没有 Release。CI 的 release job 只在 main / tag 上跑，`);
        console.error('    先去 Actions 看那次构建，或用 --repo 指定真正出包的仓库。');
      } else {
        console.error('    直连和代理都不通：先确认代理开着（Clash 7890），或 --proxy 指定一个。');
      }
      process.exit(1);
    }
  }

  const assets = Array.isArray(rel.assets) ? rel.assets : [];
  if (!assets.length) {
    console.error(`[x] Release ${rel.tag_name} 上没有资产。CI 的 release job 跑成功了吗？`);
    process.exit(1);
  }
  const apk = assets.find(a => /\.apk$/i.test(a.name));
  const meta = assets.find(a => /^update\.json$/i.test(a.name));
  if (!apk) {
    console.error('[x] 这个 Release 里没有 .apk');
    process.exit(1);
  }

  // code 的优先级：update.json 里的 code（CI 写的就是 run_number）→ tag 里的数字
  // → 资产名里的数字。三个都没有就别猜了 —— 猜错会写成一个错误的 app-<code>.apk。
  let info = null;
  if (meta) {
    try {
      info = JSON.parse(httpGet(meta.browser_download_url, { timeout: 60 }).body);
    } catch (err) {
      console.warn(`[!] update.json 拉不下来（${err.message}），改用 tag 推 code`);
    }
  }
  const digits = (s) => {
    const m = String(s || '').match(/(\d{1,9})/);
    return m ? Number(m[1]) : 0;
  };
  const code = Number((info && info.code) || digits(rel.tag_name) || digits(apk.name));
  if (!code) {
    console.error('[x] 推不出 code：Release 上没有 update.json，tag/文件名里也没有数字');
    process.exit(1);
  }

  const outName = `app-${code}.apk`;
  const outFile = path.join(APK_DIR, outName);
  console.log(`[2/4] 最新：tag=${rel.tag_name} code=${code} asset=${apk.name} ${apk.size}B`);
  if (dry) {
    console.log(`      会写成 ${path.relative(ROOT, outFile)}（--dry 到此为止）`);
    return;
  }

  fs.mkdirSync(APK_DIR, { recursive: true });
  const wantSize = Number(info && info.size) || Number(apk.size) || 0;
  const wantHash = String((info && info.sha256) || '').toLowerCase();

  // 同一版已经在目录里、哈希也对得上 → 不重复下。
  // 重跑一次就再拉一遍 1.1MB，最容易得到的感觉是「这条命令没生效」。
  let size;
  let hash;
  if (fs.existsSync(outFile) && wantHash && sha256(outFile) === wantHash) {
    size = fs.statSync(outFile).size;
    hash = wantHash;
    console.log(`[3/4] 已就位：${outName} 与远端同哈希，跳过下载`);
  } else {
    const part = outFile + '.part';
    console.log(`[3/4] 下载 → ${outName}`);
    download(apk.browser_download_url, part);

    size = fs.statSync(part).size;
    hash = sha256(part);

    if (wantSize && size !== wantSize) {
      fs.unlinkSync(part);
      console.error(`[x] 字节数不对：下载 ${size}，声明 ${wantSize}。已删掉半包。`);
      process.exit(1);
    }
    if (wantHash && hash !== wantHash) {
      fs.unlinkSync(part);
      console.error(`[x] sha256 不对：\n    实际 ${hash}\n    声明 ${wantHash}\n    已删掉，没覆盖正式文件名。`);
      process.exit(1);
    }
    fs.renameSync(part, outFile);
  }

  const out = {
    code,
    name: String((info && info.name) || rel.tag_name || '').trim() || `code ${code}`,
    size,
    sha256: hash,
    file: outName,
    notes: String((info && info.notes) || rel.name || '').trim(),
    publishedAt: Date.parse(rel.published_at) || Date.now(),
  };
  fs.writeFileSync(path.join(APK_DIR, 'update.json'), JSON.stringify(out, null, 2) + '\n');

  // 只留最新一版：留着旧包除了占地方，还会让人分不清 /admin 上那个 code 是从哪来的。
  const olds = fs.readdirSync(APK_DIR)
    .filter(n => /^app-\d+\.apk$/.test(n) && n !== outName)
    .sort();
  for (const n of olds) fs.unlinkSync(path.join(APK_DIR, n));

  console.log(`[4/4] 就位：${outName} ${size}B`);
  console.log(`      sha256 ${hash.slice(0, 16)}…`);
  console.log(`      版本名 ${out.name}`);
  if (olds.length) console.log(`      清掉旧包 ${olds.join(', ')}`);
  console.log('\n中转不用重启：/v1/update 每次都现读这个目录。手机点「检查并下载」即可。');
}

main();
