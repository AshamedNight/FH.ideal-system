#!/usr/bin/env bash
# 本机联调：编译 → 起模拟器 → 装三个包 → 打开无障碍 → 跑。
#
# 这个脚本**不参与 CI**，也不进 APK。它存在的原因是：每次编译错都推 CI 要 3 分钟，
# 而本地有 JDK 之后是 40 秒；再加上模拟器，就能把「读屏 → 生成 → 填字 → 确认」
# 这条链路在真号之外跑通 —— 演示模式会代点发送，那是明确会被风控的动作，
# 不该拿要保的号去调没调通的程序。
#
# 工具链默认装在 D:\android-local（C 盘只剩十几 G）。换位置：ANDROID_LOCAL=...
#   bash tools/local-dev.sh setup      一次性：建 AVD（已经建过就跳过）
#   bash tools/local-dev.sh build      本地编译 debug（两个模块）
#   bash tools/local-dev.sh emu        起模拟器（后台，HEADLESS=1 则无窗口）
#   bash tools/local-dev.sh install    装三个包（主 App + 假平台 A/B）
#   bash tools/local-dev.sh wire       打开无障碍 / 通知监听 / 简输入
#   bash tools/local-dev.sh unwire     全部关掉（验证「关掉后会怎样」）
#   bash tools/local-dev.sh start      打开主 App
#   bash tools/local-dev.sh mock      打开假平台 A（b 则是 B）
#   bash tools/local-dev.sh demo       沙盒全自动：清数据 + 写配置（演练模式，间隔压到 1 秒）+ 开演示
#   bash tools/local-dev.sh log        跟日志（debug 包会把界面那 4 条同时打进 logcat）
#   bash tools/local-dev.sh shot [名]  截图到 local-shots/
#   bash tools/local-dev.sh stop       关模拟器
set -euo pipefail

ROOT=$(cd "$(dirname "$0")/.." && pwd)
LOCAL="${ANDROID_LOCAL:-D:/android-local}"

# 两套写法，各有各的用处，混用就会「command not found」或者「sdk.dir 无效」：
#   LOCAL    给 JVM / AGP 读（Windows 形式，D:/...）
#   LOCAL_POSIX 给 Git Bash 的 PATH 用（只认 /d/...，塞 D:/... 进去找不到命令）
LOCAL_POSIX=$(cd "$LOCAL" && pwd)

export JAVA_HOME="$LOCAL/jdk"
export ANDROID_SDK_ROOT="$LOCAL/sdk"
export ANDROID_HOME="$LOCAL/sdk"
# AVD 和 Gradle 缓存都放 D 盘：AVD 光 userdata 就要几个 G，C 盘放不下
export ANDROID_AVD_HOME="$LOCAL/avd"
export ANDROID_USER_HOME="$LOCAL/android-user"
export GRADLE_USER_HOME="$LOCAL/gradle-home"
PATH="$LOCAL_POSIX/jdk/bin:$LOCAL_POSIX/gradle/bin:$LOCAL_POSIX/sdk/platform-tools:$LOCAL_POSIX/sdk/emulator:$LOCAL_POSIX/sdk/build-tools/34.0.0:$LOCAL_POSIX/sdk/cmdline-tools/latest/bin:$PATH"
export PATH

AVD=autoreply
# cmdline-tools 下只有 .bat：Git Bash 不会像 cmd 那样自动补 PATHEXT，
# 写 `avdmanager` 会得到 command not found，而 `avdmanager.bat` 能直接跑。
AVDMANAGER="$LOCAL_POSIX/sdk/cmdline-tools/latest/bin/avdmanager.bat"
PKG=com.autoreply.app
SVC="$PKG/$PKG.capture.CaptureService"
NLS="$PKG/$PKG.notify.MessageNotificationListener"
APK_MAIN="$ROOT/app/build/outputs/apk/debug/app-debug.apk"
APK_A="$ROOT/mockplatform/build/outputs/apk/chatA/debug/mockplatform-chatA-debug.apk"
APK_B="$ROOT/mockplatform/build/outputs/apk/chatB/debug/mockplatform-chatB-debug.apk"

say() { printf '\n\033[1m%s\033[0m\n' "$*"; }

# 本机固定签名密钥。
#
# 签名必须前后一致，否则每一步都要先卸载 —— 卸载会清掉 SharedPreferences，
# 用户的人设、词表、已回复记录一起没。
#
# 2026-12-17：以前这里「文件不存在就现场 keytool 生成一把」。这是两把密钥分叉的源头：
# 新机器/换 ANDROID_LOCAL 就悄悄生成新密钥，签出来的包装不进旧包，手机只报
# 「签名不一致 / 应用未安装」。现在改成**失败关闭**：
#   - 密钥不存在 → 直接报错（从签发机拷 autoreply.p12，禁止现场新造）；
#   - 密钥存在但证书 SHA-256 ≠ signing.json 钉住的指纹 → 直接报错，不签、不编译。
keystore_env() {
  local ks="$LOCAL/autoreply.p12"
  if [ ! -f "$ks" ]; then
    echo "缺少本机固定签名密钥：$ks" >&2
    echo "请从签发机拷一份 autoreply.p12（证书指纹见 signing.json），禁止现场新生成。" >&2
    echo "新密钥签出的 APK 无法覆盖安装，手机只会报「签名不一致 / 应用未安装」。" >&2
    return 1
  fi
  export KEYSTORE_FILE="$ks"
  export KEYSTORE_PASS=autoreply-test-2026
  export KEYSTORE_ALIAS=autoreply
  local got want
  got=$(keytool -list -v -keystore "$ks" -storepass "$KEYSTORE_PASS" 2>/dev/null \
    | grep -iE 'SHA-?256' \
    | grep -oE '([0-9A-Fa-f]{2}:){31}[0-9A-Fa-f]{2}' \
    | head -1 | tr -d ':' | tr 'A-F' 'a-f')
  want=$(python "$ROOT/tools/apk_signature.py" --pinned 2>/dev/null || true)
  if [ -z "$got" ] || [ -z "$want" ] || [ "$got" != "$want" ]; then
    echo "签名密钥指纹与 signing.json 不一致，已拒绝出包。" >&2
    echo "  密钥: $ks" >&2
    echo "  实际: ${got:-读不出}" >&2
    echo "  期望: ${want:-读不出 signing.json}" >&2
    echo "换回原密钥（D:/android-local/autoreply.p12）；若确实要轮换，需同步改 signing.json + CI Secrets，并通知全员卸载重装一次。" >&2
    return 1
  fi
}

need_emu() {
  if ! adb devices | grep -q "emulator-.*device"; then
    echo "没有在跑的模拟器。先 bash tools/local-dev.sh emu" >&2
    exit 1
  fi
}

cmd_setup() {
  say "建 AVD（$LOCAL/avd）"
  mkdir -p "$ANDROID_AVD_HOME"
  if [ -d "$ANDROID_AVD_HOME/$AVD.avd" ]; then
    echo "已存在，跳过"
    return
  fi
  # 必须指定机型：不指定就是通用默认档（320x640 @160dpi、96M 内存），
  # 我们的页面在那种屏幕上挤成一团，看起来像布局写坏了。
  printf 'no\n' | "$AVDMANAGER" create avd -n "$AVD" -d "${AVD_DEVICE:-pixel_5}" \
    -k "system-images;android-34;default;x86_64" --force
}

cmd_build() {
  say "本地编译（debug）"
  keystore_env
  # 版本号必须从 version.json 注入（唯一真相）。
  # 2026-12-16 -25 事故：以前本地 build 不注入，APK 恒为 code=100/name=0.1.0，
  # 而 update.json 被手动改成 211+，手机装上 211 后再装本地包就是降级，装不上。
  # CI 那套（APP_VERSION/APP_VERSION_CODE）本来就是这么注入的，本地必须对齐。
  eval "$(python tools/app_version.py --env)"
  say "  versionCode=$APP_VERSION_CODE versionName=$APP_VERSION"
  if [ "${EVAL_BUILD:-0}" = "1" ]; then
    say "  ⚠ EVAL_BUILD=1：打进评测用 distribution.json（enabled=false，地址可手填）；这个包不能 publish"
  fi
  # 不用 daemon：7.8G 内存的机器上，daemon 留着会和模拟器抢内存。
  # 依赖要联网拉（首次约 300M），走 PROXY；直连可 PROXY= 清空。
  local p="${PROXY-http://127.0.0.1:7890}" pargs=()
  if [ -n "$p" ]; then
    local hostport="${p#*://}"
    pargs=(
      "-Dhttp.proxyHost=${hostport%%:*}" "-Dhttp.proxyPort=${hostport##*:}"
      "-Dhttps.proxyHost=${hostport%%:*}" "-Dhttps.proxyPort=${hostport##*:}"
    )
  fi
  ( cd "$ROOT" && \
      APP_VERSION="$APP_VERSION" APP_VERSION_CODE="$APP_VERSION_CODE" \
      gradle "${pargs[@]}" :app:assembleDebug :mockplatform:assembleDebug \
      --no-daemon --console=plain )
  ls -lh "$APK_MAIN" "$APK_A" "$APK_B"
}

cmd_emu() {
  say "起模拟器（$AVD）—— 这个窗口别关，Ctrl+C 就是关机"
  local win=""
  [ "${HEADLESS:-0}" = "1" ] && win="-no-window"
  # swiftshader_indirect：CPU 软件渲染。宿主 7.8G 内存、核显驱动不一定稳，
  # 而我们要的是无障碍树和截图，不是帧率。
  # 前台跑而不是 nohup：万一起不来，报错就在眼前，不用再去翻日志文件。
  exec emulator -avd "$AVD" -memory 2048 -cores 2 \
    -no-snapshot -no-boot-anim -no-audio -gpu swiftshader_indirect $win
}

cmd_wait() {
  say "等开机完成"
  adb wait-for-device
  for _ in $(seq 1 120); do
    if [ "$(adb shell getprop sys.boot_completed 2>/dev/null | tr -d '\r')" = "1" ]; then
      echo "boot_completed=1"
      return
    fi
    sleep 2
  done
  echo "等不到开机，看 $LOCAL/emulator.log" >&2
  exit 1
}

cmd_install() {
  need_emu
  say "装三个包"
  for apk in "$APK_MAIN" "$APK_A" "$APK_B"; do
    [ -f "$apk" ] || { echo "缺 $apk ，先 build" >&2; exit 1; }
    adb install -r -t "$apk" | tail -1
  done
}

cmd_wire() {
  need_emu
  say "打开无障碍 / 通知监听 / 简输入"
  # Android 13+ 默认不给侧载应用「受限设置」，无障碍开关会被灰掉；
  # appops 直接放行，省得去界面里点「允许受限设置」。
  adb shell appops set "$PKG" ACCESS_RESTRICTED_SETTINGS allow || true
  # 先清空再写：把同一个值再写一遍**不会触发重绑**（系统当成 no-op），
  # 于是 force-stop 或重装之后无障碍一直是「未开启」，看起来像开关坏了。
  #
  # 清空这一句必须把整条命令当**字符串**传过去：`adb shell settings put ... ""`
  # 里的空参数会被 adb 丢掉，远端收到 2 个参数 → "Bad arguments" + exit 255，
  # 而脚本是 set -e，于是 wire 直接中断（表现就是「只打了一行 Bad arguments」）。
  adb shell "settings put secure enabled_accessibility_services ''"
  adb shell settings put secure accessibility_enabled 1
  adb shell settings put secure enabled_accessibility_services "$SVC"
  sleep 1
  adb shell cmd notification allow_listener "$NLS"
  local ime
  # 用 `ime list -a -s`（全部可用）而不是 `-s`（只有**已启用**的）：
  # 简输入刚装上是未启用状态，用 -s 永远查不到自己 → ime 为空 → 后面白跑。
  # 末尾 `|| true` 也必须有：grep 没匹配会返回 1，配合 set -o pipefail
  # 会让这个赋值失败、set -e 直接退出 —— 表现是「wire 打了一行标题就没了」。
  ime=$(adb shell ime list -a -s | tr -d '\r' | grep -i "$PKG" | head -1 || true)
  if [ -n "$ime" ]; then
    adb shell ime enable "$ime" > /dev/null
    echo "IME: $ime（已允许启用；默认输入法仍需在系统里手动选一次）"
  else
    echo "没找到简输入（不影响只走读屏的流程）"
  fi
  sleep 1
  adb shell settings get secure enabled_accessibility_services
}

cmd_unwire() {
  need_emu
  say "关掉全部服务"
  adb shell "settings put secure enabled_accessibility_services ''"
  adb shell settings put secure accessibility_enabled 0
  adb shell cmd notification disallow_listener "$NLS" || true
  adb shell ime disable "$PKG/.ime.AutoReplyImeService" 2>/dev/null || true
}

cmd_start() {
  need_emu
  adb shell am start -n "$PKG/.ui.MainActivity" | tail -1
}

cmd_mock() {
  need_emu
  local w="${1:-a}"
  adb shell am start -n "com.mock.chat.$w/com.mock.chat.MainActivity" | tail -1
}

cmd_log() {
  need_emu
  # debug 包里 logAuto 会同时 Log.i("AutoReply", ...)，界面那 4 条在这能看到全部
  adb logcat -c
  adb logcat -s AutoReply:I AndroidRuntime:E
}

# 沙盒全自动：把环境准备到「点一下演示」为止（点击那一下仍交给人）。
#
# 为什么每次都清数据：演示的判据是「对方没回新话就别追」。同一份会话上跑第二遍，
# 上一轮发出去的那条我方气泡还在，程序会**正确**地说「最后一句是你发的」然后跳过 ——
# 结果只发 1 条就停，看起来像坏了。清掉数据（或换个会话）才有干净的第一次。
cmd_demo() {
  need_emu
  say "① 复位沙盒（会话记忆 + 两个假平台的数据）"
  adb shell am force-stop "$PKG" 2>/dev/null || true
  adb shell "run-as $PKG rm -rf databases" 2>/dev/null || true
  adb shell pm clear com.mock.chat.a > /dev/null
  adb shell pm clear com.mock.chat.b > /dev/null

  say "② 写配置：目标应用=两个假平台，模型=mock（不花钱），开「全自动演示」"
  # 直接写 SharedPreferences：比在界面上手填快得多，也不依赖屏幕坐标。
  # 目标应用是按**换行**切分的（写逗号只会当成一个包名，一个都不命中）。
  # 落在 local-shots/（已 gitignore）：不用 mktemp -d，因为跑完要 rm -rf 临时目录，
  # 而本环境的 safe-delete 会拦带盘符的 rm（SAFE_DELETE_INVALID_PATH）并把脚本打断。
  local tmp; tmp="$ROOT/local-shots/demo-prefs"; mkdir -p "$tmp" 
  cat > "$tmp/autoreply.xml" <<'XML'
<?xml version='1.0' encoding='utf-8' standalone='yes' ?>
<map>
    <string name="target_pkgs">com.mock.chat.a
com.mock.chat.b</string>
    <string name="llm_url">mock</string>
    <string name="llm_key">local</string>
    <string name="llm_model">mock</string>
    <int name="demo_max_sends" value="3" />
    <int name="demo_max_minutes" value="5" />
    <!--
      演练模式 = 沙盒专用。开了之后演示的两条间隔压到 0.5~1.2 秒，
      跑回归不用等满 45 秒。真机上**必须关**（设置里能切），
      否则它就是在用 1 秒一条的节奏对着真平台发消息。
    -->
    <boolean name="drill_mode" value="true" />
</map>
XML
  cat > "$tmp/features.xml" <<'XML'
<?xml version='1.0' encoding='utf-8' standalone='yes' ?>
<map>
    <boolean name="demo" value="true" />
</map>
XML
  adb shell "run-as $PKG mkdir -p shared_prefs"
  for f in autoreply.xml features.xml; do
    adb shell "run-as $PKG sh -c 'cat > shared_prefs/$f'" < "$tmp/$f"
  done

  cmd_wire
  adb shell am start -n com.mock.chat.a/com.mock.chat.MainActivity > /dev/null
  sleep 2
  adb shell am start -n "$PKG/.ui.MainActivity" > /dev/null
  sleep 2
  say "③ 首页下滑到「03 操作」→ 点「演示（替我发送）」→「开始」"
  say "   另开一个窗口跟日志：bash tools/local-dev.sh log"
  say "   到上限会自己停（默认 3 条 / 5 分钟，在 设置→高级→节奏护栏 里改）"
}

cmd_shot() {
  need_emu
  mkdir -p "$ROOT/local-shots"
  local name="${1:-shot}"
  local f="$ROOT/local-shots/$(date +%H%M%S)-$name.png"
  adb exec-out screencap -p > "$f"
  echo "$f"
}

cmd_stop() {
  adb emu kill 2>/dev/null || true
  echo "已发关闭指令"
}

case "${1:-help}" in
  setup|build|emu|wait|install|wire|unwire|start|mock|demo|log|shot|stop)
    "cmd_$1" "${2:-}"
    ;;
  *)
    sed -n '2,21p' "$0" | sed 's/^# \{0,1\}//'
    ;;
esac
