# 项目长期约定（AutoReply）

## 构建与验证

- **本机没有 JDK / Android SDK**，编译不了。出包只能走 GitHub Actions：
  `git push` → Actions artifacts；`git tag vX.Y.Z` → 额外创建 Release。
- **push 前跑 `bash tools/precheck.sh`**（19 步，几秒钟）。它抓不到类型/作用域错误，
  但能抓 R 引用、漏 import、assets JSON、乱码这类"CI 会红、本地看不出"的错。
- 需要验算纯逻辑时，用 Python 复刻同一份算法，**从 .kt 源码 regex 读常量**，不要手抄：
  `tools/verify_splitter.py`、`tools/verify_emotion.py` 是范例。
- push 要认证，Agent 跑会卡在 credential 弹窗 → 由用户在自己终端执行。
  `git add -A` 不等于提交；三步 `add` → `commit` → `push`。PS 5.1 不支持 `&&`。
  Agent 可以代跑 add + commit，只把 push 留给用户。

## 技术约束

- **零第三方依赖**：不引 androidx / Material / Compose / OkHttp / Gson。
  HTTP、JSON、Trie 都用系统 API + 手写。
- 三页里后两页（Settings / Persona）是**纯代码 UI**，没有 XML layout；
  视觉 token 走 `res/values/styles.xml` 和 `res/drawable/*.xml`。
- style 名字**不能带点**（`Text.Display` 会被当隐式父样式）。
- 自定义 Button 必须 `stateListAnimator=@null` + min/maxSize=0 + inset 0。

## 已知教训

- 改函数名要全局搜：`label()` → `mono()` 漏了顶栏，CI 报 Unresolved reference。
- 不要把标点当"拼接符"（`joinToString("。")`）。
- **WebView 里 alert / file input / a.download 全是静默失效**：不报错、不留日志、
  只是"点了没反应"。装本地网页必须接管 onJsAlert + onJsConfirm +
  onShowFileChooser，导出改走 @JavascriptInterface。接缝靠
  `tools/verify_studio_app.py`（precheck 26）比对名字，编译检查不到。
- 网页进 APK 只留一份真源（`tools/`），构建时复制进 assets；仓库不留副本，
  否则改了网页忘了同步就是两套判据。

## 情绪与"像不像人"

- 改预设 JSON 只对"新导入"生效；在跑的那份在 `config.personaJson`，要点「同步内置人设」。
  代码层（Emotion 段 / oocOf / styleRules）立刻生效。
- 情绪靠**反应位置**不靠形容词。提示词写"动作"，不写台词（会被抄）。
- 三处指令打架时模型只执行最响的那句（system 末尾 / user 末行）。要压住就从源头关掉，
  加"例外"没用。
- `CONFLICT_REPLACE` 是删了重插：带状态的列（`first_seen`）必须先读再写回。

## 人设蒸馏（女娲 / nuwa-skill）

- 仓库 `alchaincyf/nuwa-skill`（MIT，39.6k stars）。**借方法论，不借流程**：
  它的六路调研要求对象有公开语料，我们的 preset 是虚构角色，第一步就卡死。
  六层里我们只用得上「表达 DNA」那一层。
- **不做运行时依赖**：APK 零依赖，且它要 agent runtime + 联网调研。只能做**构建期工具**
  （`tools/*.py` → 产出 `assets/personas/*.json`，APK 依赖数不变）。
- 最锋利的一条是「增量筛」：不看这份文档的模型会不会也这么说？会，就删。
  已落成 `tools/lint_persona_increment.py`（具体 / 守则 / 混合 / 空泛 / 中性，
  **守则不算废话**——护栏删掉人设只会更差）。
- 它的评分卡引 arXiv 2605.23899：LLM 自评接近随机。所以 `oocOf` 只能抓硬伤，不能当质量门。
- `tools/persona_studio.html`：网页版人设编辑器（单文件、无依赖）。实时跑同一套增量判据，
  刻意反「填得越多越好」——空泛条目一直红着且不计入增量率。
- `tools/persona_ratchet.py`：棘轮回归。改人设/提示词后，**只允许分数严格上涨的改动留下**。
  打分全是确定性规则（词表正则从 .kt 抽，自检会查一致性），不调模型——LLM 自评接近随机。
  刻度：95+ 可直接发 / 80~94 露怯 / <80 不像人。`delta < 3` 判 HOLD，别拿噪声当结论。
  考题（`tools/regression/cases.json`）只写**能被机器判定**的约束（ask/max_len/forbid），
  不写标准答案——写成标准答案会训出复读机。

## 插件体系（core/Features.kt）

- 14 项开关，四组。**默认全开 = 保持一致**，减配靠「基础」预设（3 项），不能替老用户关。
- 每个 Feature 三个必填：做什么 / 关掉后会怎样 / 默认值。"关掉后会怎样"那句是页面
  能不能用起来的关键 —— 不写，用户只能全部开着不敢动。
- 闸门在 UI 侧要**不构建**而不是 GONE：IME 那几行是均分宽度，藏一格留空洞。
- 不要在插件页和设置页各放一个开关管同一件事（clipboard_auto 踩过）。
  插件页只收**原本没有开关**的功能。
- `tools/verify_features.py`（precheck 21）：枚举写错不报错只不生效 ——
  id 撞车、needs 成环、声明了没接线，三种都编译能过运行不崩。
- **双闸段落必须写状态行**。插件（装没装）+ 本页勾（用不用）是 AND，设置页只画
  自己那一道时，插件关掉后界面还在说"启用中"。六处：开场白/提问/分条/早安/人设/记忆。
  状态文字、灰化、说明条都要在 `onResume` 重算（不做整页 recreate，会丢未保存输入）。
- 关掉时**变灰保留输入框**，不要不构建：`save()` 从 `inputs` 读，不建就等于把内容写成空。
  ViewGroup 的 `isEnabled` 不传给子 View，必须递归。
- 一次开关要能对上"它管哪一半"：`REENGAGE` 只有面板按钮（不是自动回访），
  `DRILL` 只藏面板 chip 不改 drillMode —— 文案承诺自动 = 用户以为关了其实还在跑。

