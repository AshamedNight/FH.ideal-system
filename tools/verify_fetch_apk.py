#!/usr/bin/env python
# -*- coding: utf-8 -*-
r"""`tools/fetch-apk.js`：API 限流时要能自己绕过去（2026-12-14）。

起因很具体：匿名 GitHub API 只有 60 次/小时，跑一次就 403 了，
而 release 明明是好的（`releases/latest/download/update.json` 200）。
当时的脚本只会甩一句「设 GH_TOKEN 再跑」—— 把一件能自动完成的事推给人。

所以这里查五件事：

1. 有 `latestByDownload`，且它走 `releases/latest/download/`（**不经过 API**，另一套额度）；
2. API 失败时**先降级**，只有降级也拿不到才报错退出 —— 一失败就 `process.exit` 等于没有兜底；
3. 降级拿到的对象与 API **同形**（assets / tag_name / published_at）：
   少一个字段，后面的 `assets.find(/\.apk$/)` 就会拿到 undefined，
   报出来是「这个 Release 里没有 .apk」—— 比限流更误导；
4. 资产名来自 update.json 的 `asset` 字段，不是写死 `app-release.apk`
   （CI 改一次资产名，写死的那份就永远 404）；
5. 同一版已经在目录里、哈希也对得上 → 跳过下载（重跑一次不该再拉一遍 1.1MB）。
"""
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = open(os.path.join(ROOT, "tools", "fetch-apk.js"), encoding="utf-8").read()

fails = []


def need(ok, msg):
    print(("  ok   " if ok else "  FAIL ") + msg)
    if not ok:
        fails.append(msg)


def between(start, end):
    i = SRC.find(start)
    if i < 0:
        return ""
    j = SRC.find(end, i + len(start))
    return SRC[i:j if j > 0 else len(SRC)]


print("[1] 有降级函数，且它真的不走 API")
fn = between("function latestByDownload(repo)", "\n}\n")
need(bool(fn), "存在 latestByDownload(repo)")
need("releases/latest/download/" in fn,
     "它走 releases/latest/download/（静态资产路径，和 api.github.com 是两套额度）")
need("api.github.com" not in fn,
     "函数里不许再碰 api.github.com —— 降级的全部意义就是绕开那个 60 次/小时")

print("[2] API 失败先降级，再谈报错")
catch = between("} catch (err) {\n    // 匿名 API 只有", "const assets =")
if not catch:
    catch = between("} catch (err) {\n    // 匿名 API", "const assets =")
need(bool(catch), "能找到「查 release」那个 catch 块")
i_call = catch.find("rel = latestByDownload(repo)")
i_exit = catch.find("process.exit(1)")
need(i_call > 0, "catch 里调了 latestByDownload")
need(i_call > 0 and i_exit > i_call,
     "降级调用在 process.exit 之前（反过来就是「先退出、再兜底」，等于没写）")
need("if (rel) {" in catch,
     "降级结果先判空：拿到了就不报错，拿不到才走那三条提示")

print("[3] 降级对象与 API 同形（少字段会变成「有包却说没有」）")
for field in ("assets:", "tag_name:", "published_at:"):
    need(field in fn, "返回对象里有 %s" % field.rstrip(":"))
need("/\\.apk$/i" in SRC or ".apk$/i" in SRC,
     "后面那份筛选逻辑没被改掉（降级对象要能被它筛出 apk）")

print("[4] 资产名来自 update.json，不是写死")
need("meta.asset" in fn,
     "资产名读 meta.asset —— CI 换个资产名，写死的那份就永远 404")
# 允许它当**默认值**（前面是 `||`），不允许当唯一来源。
# 判据要认这个区别，否则「默认值」和「写死」会一起报红，改的人只能删掉默认值。
_hits = [m.start() for m in re.finditer(r"'app-release\.apk'", fn)]
_bad = [s for s in _hits if "||" not in fn[max(0, s - 24):s]]
need(not _bad,
     "app-release.apk 只作默认值出现（%d 处，全都在 `||` 后面）" % len(_hits)
     if not _bad else "有 %d 处把 app-release.apk 写成了唯一来源" % len(_bad))

print("[5] 同版已就位就跳过下载")
need("fs.existsSync(outFile) && wantHash && sha256(outFile) === wantHash" in SRC,
     "下载前先看「同名文件已在、哈希对得上」")
i_skip = SRC.find("fs.existsSync(outFile) && wantHash")
i_dl = SRC.find("download(apk.browser_download_url, part)")
need(i_skip > 0 and i_dl > i_skip, "这个判断在 download 之前（放后面就是白下完再丢）")
need("跳过下载" in SRC, "日志里说清这次是跳过还是下载")

print()
if fails:
    print("%d 项不通过。" % len(fails))
    sys.exit(1)
print("全部通过。")
