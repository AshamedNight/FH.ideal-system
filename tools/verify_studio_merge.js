#!/usr/bin/env node
/*
 * 工坊「追加 / 覆盖」的行为回归。
 *
 * 为什么要有这个：`applyExtractedPersona(data, merge)` 的 merge=false 分支
 * 原来写的是 `state.extra = {}` —— 它会把本页**不编辑、只负责原样带出去**的
 * 字段（boundaries / taboo_words，以及以后新增的）一起清掉。
 * 表现是：导入一份现成人设 → 提炼聊天记录 → 不勾「追加」→ 点下载，
 * 导出的 persona.json 里禁忌词和边界没了，而整页没有任何提示。
 * 这类错误不会报错、不会崩，只有打开导出文件才发现，所以必须用行为验证卡住。
 *
 * 判据刻意只测「归谁管」：
 *   - 提炼产出的那几类（anchors/stories/opinions/humor/never/rules/few/dialogues/knowledge）
 *     merge=false 时必须清空；
 *   - 不是提炼产出的（boundaries/taboo_words/未来新增字段）必须原样保留。
 *
 * 做法是把 HTML 里的函数**原文**抽出来，在 node 里用最小 stub 跑一遍。
 * 不用正则判断"有没有 state.extra = {}" —— 那是查字符串，改个写法就漏（踩过）。
 */

const fs = require("fs");
const path = require("path");

const HTML = path.join(__dirname, "persona_studio.html");

/** 从源码里按花括号配对抽出一个函数（含函数体）。 */
function extractFunction(src, name) {
  const at = src.indexOf("function " + name);
  if (at < 0) return null;
  let depth = 0, started = false;
  for (let i = at; i < src.length; i++) {
    const c = src[i];
    if (c === "{") { depth++; started = true; }
    else if (c === "}") {
      depth--;
      if (started && depth === 0) return src.slice(at, i + 1);
    }
  }
  return null;
}

let fails = 0;
function check(ok, msg) {
  console.log((ok ? "  ✓ " : "  ✗ ") + msg);
  if (!ok) fails++;
}

function main() {
  const src = fs.readFileSync(HTML, "utf8");
  const fn = extractFunction(src, "applyExtractedPersona");
  if (!fn) {
    console.log("  ✗ 抽不出 applyExtractedPersona —— 函数改名了？");
    return 1;
  }

  const dedupeStrings = (a) => Array.from(new Set((a || []).filter(Boolean)));
  const dedupeFew = (a) => (a || []).filter((x) => x && (x.q || x.a));

  const makeState = () => ({
    anchors: [{ k: "称呼", v: "小陈" }],
    stories: ["值夜班"],
    opinions: ["受不了磨叽"],
    humor: ["损人"],
    never: ["包养"],
    rules: ["别连问"],
    few: [{ q: "在吗", a: "在" }],
    extra: {
      dialogues: [{ user: "在吗", ai: "在" }],
      knowledge: [{ topic: "科室", answer: "急诊" }],
      boundaries: ["不聊钱", "不谈婚论嫁"],
      taboo_words: ["包养", "约"],
      some_future_field: { keep: true },
    },
  });

  // 用 new Function 把原文装进一个受控作用域：$ 给个万能假 DOM，
  // renderAll / score 是函数尾部会调的两个渲染入口，给空实现即可。
  const build = new Function(
    "state", "dedupeStrings", "dedupeFew", "$", "renderAll", "score",
    fn + "\nreturn applyExtractedPersona;"
  );

  // 万能替身：任何属性赋值/读取都不炸（`$("banner").style.display = ...`）。
  const anyObj = () => {
    const target = { value: "", textContent: "", checked: false, className: "" };
    return new Proxy(target, {
      get: (t, k) => (k in t ? t[k] : (t[k] = anyObj())),
      set: (t, k, v) => { t[k] = v; return true; },
    });
  };
  const $ = () => anyObj();
  const noop = () => {};

  const run = (st, data, merge) =>
    build(st, dedupeStrings, dedupeFew, $, noop, noop)(data, merge);

  console.log("\n[1] merge=false（不勾追加）：提炼产出的清空，透传字段保留");
  {
    const st = makeState();
    run(st, {}, false);
    // 清空之后会补 4 条空模板（称呼/年龄/常驻/职业），这是刻意的；
    // 关键是**原来的值不许留着**。
    check(st.anchors.length === 4 && st.anchors.every((a) => !a.v),
          "anchors 已清空并补了空模板（旧值「小陈」没留）");
    check(st.stories.length === 0 && st.opinions.length === 0 && st.rules.length === 0,
          "stories/opinions/rules 已清空");
    check(st.extra.dialogues === undefined, "dialogues 已清空（它归提炼管）");
    check(st.extra.knowledge === undefined, "knowledge 已清空（它归提炼管）");
    // ↓ 这三条就是这次修的 bug
    check(Array.isArray(st.extra.boundaries) && st.extra.boundaries.length === 2,
          "boundaries 原样保留（本页不编辑，删掉就是静默丢数据）");
    check(Array.isArray(st.extra.taboo_words) && st.extra.taboo_words.length === 2,
          "taboo_words 原样保留");
    check(st.extra.some_future_field && st.extra.some_future_field.keep === true,
          "以后新增的未知字段也不许清（白名单反了就会再踩一次）");
  }

  console.log("\n[2] merge=true（追加）：两边都在，且按内容去重");
  {
    const st = makeState();
    run(
      st,
      { stories: ["值夜班", "爱钓鱼"], opinions: ["受不了磨叽", "讨厌迟到"], boundaries: [] },
      true
    );
    check(st.stories.length === 2 && st.stories.includes("爱钓鱼"), "stories 追加且去重（值夜班只留一份）");
    check(st.opinions.length === 2 && st.opinions.includes("讨厌迟到"), "opinions 追加且去重");
    check(Array.isArray(st.extra.boundaries) && st.extra.boundaries.length === 2,
          "追加模式下 boundaries 不受影响");
    check(Array.isArray(st.extra.dialogues) && st.extra.dialogues.length === 1,
          "追加模式下原有 dialogues 还在");
  }

  console.log("\n[3] merge=false + 提炼结果里只有 anchors：其余不该凭空长出东西");
  {
    const st = makeState();
    run(st, { anchors: [{ k: "称呼", v: "小陈" }, { k: "", v: "" }] }, false);
    check(st.anchors.length === 1 && st.anchors[0].v === "小陈", "空值被过滤，只留 1 条锚点");
    check(Array.isArray(st.extra.boundaries) && st.extra.boundaries.length === 2,
          "boundaries 仍保留");
  }

  console.log();
  if (fails) {
    console.log("✗ %d 项未通过 —— 工坊的「覆盖」会静默清掉不该它管的字段", fails);
    return 1;
  }
  console.log("✓ 「追加 / 覆盖」的归属正确：提炼的清、透传的留");
  return 0;
}

process.exit(main());
