#!/bin/zsh
# 1日スプリントの自動実行（ai-bunshin プラグイン）
# 本人のフォルダの scripts/auto/run.sh（install.sh が作る）が、AI_BUNSHIN_HOME と PATH を決めてから呼ぶ
#   zsh daily_cycle.sh plan     # 9:00 プランニング（/ai-bunshin:daily-plan）→ 終わったら続けて実行（/ai-bunshin:daily-do）
#   zsh daily_cycle.sh do       # 実行だけ（手動で動かすとき）
#   zsh daily_cycle.sh review   # 17:00 振り返り（/ai-bunshin:daily-review）
# 止め方: launchctl unload ~/Library/LaunchAgents/com.ai-bunshin.daily-{plan,review}.plist

PHASE="$1"
case "$PHASE" in
  plan)   LABEL="プランニング"; SKILL="/ai-bunshin:daily-plan";   CTX="--plan-context" ;;
  do)     LABEL="実行";         SKILL="/ai-bunshin:daily-do";     CTX="--plan-context" ;;
  review) LABEL="振り返り";     SKILL="/ai-bunshin:daily-review"; CTX="--review-context" ;;
  *) echo "usage: daily_cycle.sh plan|do|review" >&2; exit 64 ;;
esac

ROOT="${AI_BUNSHIN_HOME:?本人のフォルダ（AI_BUNSHIN_HOME）が指定されていません。scripts/auto/run.sh から呼んでください}"
PLUGIN_ROOT="${0:A:h:h:h}"
DASH="$PLUGIN_ROOT/scripts/update_dashboard.py"
WATCH="$PLUGIN_ROOT/scripts/watch_check.py"          # 時間の上限・手数の上限・見張りの点検・「上限で止めた」印（T095・T066）
LIMITED="$PLUGIN_ROOT/scripts/auto/run_limited.py"   # claude を時間の上限つきで動かす（T095）
SANDBOX="$PLUGIN_ROOT/scripts/sandbox_settings.py"  # 実行の段の囲いの設定を作る（T119）。-I＝本人のフォルダの中のファイルを読み込まない
CANARY="$PLUGIN_ROOT/scripts/sandbox_canary.py"     # 囲いが効いているかを確かめる点検（T119 G4a）。-I で動かす
PLUGIN_ROOT_RAW="${0:a:h:h:h}"                       # 呼ばれた名前のままのプラグインの場所（installPath）。PLUGIN_ROOT はリンクを解いた実体
# Claude Code が実際に読み込んでいる場所（スキルの ${CLAUDE_PLUGIN_ROOT} はここ）。決め方は scripts/plugin_location.py の1か所（run.sh と共通。beta.10）。
# 決められなければ空（今までどおり、この本体の場所だけで動かす）。この本体の場所と違うときは、そちらの道の許可・止める規則・読み取りの規則も足す（EXTRA_ROOTS）
READ_ROOT_RAW=""
if [ -f "$PLUGIN_ROOT/scripts/plugin_location.py" ]; then
  _loc_out=$(python3 -I "$PLUGIN_ROOT/scripts/plugin_location.py" --home "$ROOT" 2>/dev/null < /dev/null)
  READ_ROOT_RAW=$(printf '%s\n' "$_loc_out" | sed -n 1p)
  unset _loc_out
fi
EXTRA_ROOTS=()
EXTRA_DROPPED=0   # 許可の規則に使えない文字（, * " ! #）を含む道は足さない（足すと --allowedTools・--disallowedTools の区切りや否定を壊しうる）
for _r in "$PLUGIN_ROOT_RAW" "$READ_ROOT_RAW" ${READ_ROOT_RAW:+"${READ_ROOT_RAW:A}"}; do
  _r="${_r%/}"
  [ -n "$_r" ] && [ "$_r" != "$PLUGIN_ROOT" ] || continue
  case "$_r" in *[,\*\"\!\#]*) EXTRA_DROPPED=1; continue ;; esac
  if [ "${EXTRA_ROOTS[(Ie)$_r]}" -eq 0 ]; then EXTRA_ROOTS+=("$_r"); fi
done
unset _r
EXTRA_DENY=""   # 別の道からも、プラグインの中を書き換えさせない（DENY の Edit(/$PLUGIN_ROOT/**) と同じ形）
for _r in "${EXTRA_ROOTS[@]}"; do EXTRA_DENY="$EXTRA_DENY,Edit(/$_r/**)"; done
unset _r
# カレンダーの URL は、この実行の環境変数に載せない（claude の中から読めないように。T119 S14）。囲いの設定を作る1行にだけ付けて渡す
unset AI_BUNSHIN_CALENDAR_URL
# 開発の置き場所のうち、本人のフォルダの外にあるリポジトリ（自動実行でも編集できるように --add-dir で渡す）。
# 囲いの守る先（sandbox_settings.py）と同じ判定にそろえるため、同じ道具（--print-add-dirs）で出す（T119 W7）
ADD_DIRS=(${(f)"$(python3 -I "$SANDBOX" --home "$ROOT" --print-add-dirs 2>/dev/null)"})
ADD_DIR_ARGS=()
for d in ${(u)ADD_DIRS}; do ADD_DIR_ARGS+=(--add-dir "$d"); done
AI_NAME=$(python3 -c 'import json,sys;print(json.load(open(sys.argv[1], encoding="utf-8-sig")).get("ai_name","AI"))' "$ROOT/設定/config.json" 2>/dev/null || echo AI)
LOG_DIR="$ROOT/scripts/auto/logs"
LOCK="$ROOT/scripts/auto/.lock"
TODAY=$(date +%Y%m%d)
LOG="$LOG_DIR/$TODAY.log"
mkdir -p "$LOG_DIR"
cd "$ROOT" || exit 1

# 段階ごとの「最後に成功した日時」（scripts/auto/last_success_<段階>.txt）。起動時のまとめが、2営業日以上なければ知らせる（update_dashboard.py。T073）
# 成功＝その段階が正常に終わったこと（営業日でない・計画や振り返りが済んでいて何もしなかった、も含む）。失敗・中止では書かない
mark_ok() {
  local f="$ROOT/scripts/auto/last_success_$1.txt"
  date '+%Y-%m-%d %H:%M' > "$f.tmp.$$" && mv -f "$f.tmp.$$" "$f"
}
# 「上限で止めた」印（時間・手数）を消すのは、Claude が実際に成功したときだけ（休日・済み・動きなしの SKIP では消さない。T095）
clear_mark() {
  python3 "$WATCH" clear-timeout "$ROOT/scripts/auto" "$1" 2>/dev/null
}
log() { echo "[$(date '+%H:%M:%S') $PHASE] $*" >> "$LOG"; }
notify() {
  local msg=${1//\"/\'}
  osascript -e "display notification \"$msg\" with title \"$AI_NAME\" subtitle \"$LABEL\""
}

# 起動時に、どちらの場所を使ったかを1行残す（2つが違うときはその旨も。beta.10）。
# , * " ! # を含む道は、ほかのログと同じく、道を出さない（T193 K3。許可の規則に使えない文字の形）
_pshow() { case "$1" in *[,\*\"\!\#]*) echo "（道に , * \" ! # を含むため省略）" ;; *) echo "$1" ;; esac }
if [ -n "$READ_ROOT_RAW" ]; then
  _msg="プラグインの場所：$(_pshow "$READ_ROOT_RAW")（読み込み元）／自動実行の本体：$(_pshow "$PLUGIN_ROOT")"
else
  _msg="プラグインの場所：（読み込み元は決められませんでした）／自動実行の本体：$(_pshow "$PLUGIN_ROOT")"
fi
if [ "${#EXTRA_ROOTS[@]}" -gt 0 ] && [ -n "$READ_ROOT_RAW" ]; then _msg="$_msg。2つは別の場所なので、両方の道を許可しました"; fi
log "$_msg"
[ "$EXTRA_DROPPED" -eq 1 ] && log "別の道のうち、許可に使えない文字（, * \" ! #）を含むものは、許可・止める規則・読む規則に足しませんでした"
unset _msg
unfunction _pshow

# この実行の ID。ロックの3行目に書き、環境変数で claude にも渡す。
# 中の Claude（daily-plan/do/review）は、ロックの ID が自分の AI_BUNSHIN_AUTO_RUN と一致すれば「自分のロック」とみなし、
# 一致しなければ「ほかの実行が動いている」と判断して開かない（scripts/lock_check.py。T080）
RUN_ID="$$.$(date +%s)"
export AI_BUNSHIN_AUTO_RUN="$RUN_ID"
# ロックの形：1行目 PID／2行目 段階の名前と開始時刻／3行目 実行の ID
write_lock() { printf '%s\n%s\n%s\n' "$$" "${LABEL}（$(date '+%H:%M')開始）" "$RUN_ID" > "$LOCK"; }

log "開始"
# 広すぎる開発の置き場所（/・ホーム・ホームや本人のフォルダの祖先）を --add-dir から外したら、その1行（パスなし）をログに残す（T193 K4）。
# 上の ADD_DIRS（標準出力だけ）とは別の呼び出しで、標準エラーだけを受ける
ADD_DIRS_NOTE=$(python3 -I "$SANDBOX" --home "$ROOT" --print-add-dirs 2>&1 >/dev/null)
case "$ADD_DIRS_NOTE" in   # ログに書くのはこちらで決めた文だけ（道具の出力はそのまま写さない。パス・URL が混ざらないように）
  "sandbox_settings: 広すぎる開発の置き場所"*) log "広すぎる開発の置き場所（/・ホーム・ホームや本人のフォルダを含む先）を --add-dir から外しました" ;;
esac
# 共通ルールの写し（.claude/rules/ai-bunshin-common.md）を、Claude を起動する前に最新にする
# ふだんの出力は捨てる。写せなかった警告があるときだけ、その1行を $LOG に残す（朝に誰も見ていなくても後から分かるように）
SESSION_OUT=$(CLAUDE_PROJECT_DIR="$ROOT" python3 "$DASH" --session < /dev/null 2>> "$LOG")
COPY_WARN=$(printf '%s' "$SESSION_OUT" | grep -o '\[共通ルールの詳細ファイルを写せませんでした\][^\\]*' | head -1)
[ -n "$COPY_WARN" ] && log "警告 $COPY_WARN"

# 営業日でなければ何もしない（祝日は tasks.json の holidays を使う）
# この実行の開始より後ろのログだけを、あとで「ID が重複」の判定に使う（同じ日の別の段のログを見ない）
LOG_START=$(wc -l < "$LOG" 2>/dev/null | tr -d ' ')
LOG_START=${LOG_START:-0}
CONTEXT=$(python3 "$DASH" $CTX < /dev/null 2>> "$LOG")
HEAD=$(echo "$CONTEXT" | head -1)
log "$HEAD"
if [ "$HEAD" = "SKIP: 営業日ではない" ]; then
  mark_ok "$PHASE"
  exit 0
fi

# 前の段階が動いていれば待つ（計画・実行は計画の上限＝既定60分、振り返りは実行の終わりを待つため実行の上限＝既定180分。
# 時間の上限と同じ設定 auto.max_minutes から出す。T095）
# ロックの1行目は持ち主の PID。そのプロセスがもう無ければ（強制終了・停電など）古いロックとして無視する
MAX_WAIT=$(python3 "$WATCH" wait-minutes "$ROOT" "$PHASE" 2>/dev/null)
case "$MAX_WAIT" in (''|*[!0-9]*) MAX_WAIT=60; [ "$PHASE" = "review" ] && MAX_WAIT=180 ;; esac
WAITED=0
while [ -f "$LOCK" ]; do
  OWNER_PID=$(head -1 "$LOCK")
  if ! kill -0 "$OWNER_PID" 2>/dev/null; then
    log "古いロック（$(sed -n 2p "$LOCK")、PID $OWNER_PID は終了済み）を無視して続行"
    break
  fi
  if [ $WAITED -ge $MAX_WAIT ]; then
    log "前の段階（$(sed -n 2p "$LOCK")）が${MAX_WAIT}分たっても終わらないため中止"
    notify "前の段階が終わらないため、${LABEL}を中止しました（ログ参照）"
    exit 1
  fi
  [ $WAITED -eq 0 ] && log "前の段階（$(sed -n 2p "$LOCK")）の終了を待機"
  sleep 60
  WAITED=$((WAITED + 1))
done
# ここから先は、ロックを持つ。TERM・HUP・INT（launchd の停止・端末を閉じる・Ctrl-C）を受けたら、起動中の run_limited（claude とその孫）を止めて、
# ロックと一時ファイルを片づけ、ログに1行残して 128+シグナル番号で終わる（T095。mark_ok も印の書き込みもしない）。
# 先にトラップを置いてからロックを書くので、ロックを書いたあと・claude の起動前に届いても、ロックは残らない
LIMITED_PID=""   # 起動中の run_limited の PID（背景で動かして wait する）
LAUNCHING=0      # 1＝起動の直前から PID を控えるまで（この間に届いたときは $! を使う）
BG_BEFORE=""     # 起動の直前の $!（まだ背景に出していない・前の run_limited の PID のままのときは、使わない）
CUR_OUT=""       # 起動中の run_limited の出力の一時ファイル（名前を決めたら、ファイルを作る前に控える）
CUR_TMPS=()      # 囲いの点検が作る一時ファイル（設定の写し・結果。名前を決めたら、作る前に控える）
on_stop() {
  local name=$1 num=$2 pid=$LIMITED_PID stopped=0
  trap '' TERM HUP INT   # 片づけの最中に重ねて届いても、途中でやめない
  if [ -z "$pid" ] && [ "$LAUNCHING" = 1 ]; then
    pid=$!
    [ "$pid" = "$BG_BEFORE" ] && pid=""   # 起動の直前と同じ＝まだ背景に出していない（0・空・前の PID）
    case "$pid" in (''|*[!0-9]*|0|1) pid="" ;; esac   # kill に 0 を渡すと自分のグループ全体に届く。数でないもの・0・1 は使わない
  fi
  if [ -n "$pid" ] && kill -0 "$pid" 2>/dev/null; then
    kill -s TERM "$pid" 2>/dev/null   # run_limited は TERM・HUP・INT を同じに扱う（グループを止める → 猶予のあと KILL → 一時ファイルを消す）
    wait "$pid" 2>/dev/null           # 終わるまで待つ（最長でも猶予の2倍ほど）
    stopped=1
  fi
  [ -n "$CUR_OUT" ] && rm -f "$CUR_OUT"
  local f
  for f in "${CUR_TMPS[@]}"; do rm -f "$f"; done   # 囲いの点検の一時ファイル（設定の写し・結果）
  # ログの文は実際の動きに合わせる：run_limited が動いていたとき（claude を起動したあと）だけ「claude を止め」と書く
  if [ "$stopped" = 1 ]; then
    log "シグナル（$name）を受けて止めました。claude を止め、ロックと一時ファイルを片づけました"
  else
    log "シグナル（$name）を受けて止めました。起動中の claude はありませんでした。ロックと一時ファイルを片づけました"
  fi
  exit $((128 + num))
}
trap 'rm -f "$LOCK"' EXIT
trap 'on_stop TERM 15' TERM
trap 'on_stop HUP 1' HUP
trap 'on_stop INT 2' INT
write_lock

# 待っている間に状況が変わることがあるので、もう一度確かめる
if [ $WAITED -gt 0 ]; then
  CONTEXT=$(python3 "$DASH" $CTX < /dev/null 2>> "$LOG")
  HEAD=$(echo "$CONTEXT" | head -1)
  log "待機後の判定：$HEAD"
fi

case "$PHASE:$HEAD" in
  "plan:SKIP: 今日の計画は作成済み")
    # 9時前に手動で計画した日は、まだ実行していなければ実行に入る
    mark_ok plan
    if [ "$(python3 "$DASH" --today-status < /dev/null 2>> "$LOG")" = "計画済み" ]; then
      log "計画は作成済み・未実行のため、実行に入る"
      PHASE="do"; LABEL="実行"; SKILL="/ai-bunshin:daily-do"
    else
      log "スキップ（計画・実行とも済み）"; exit 0
    fi ;;
  plan:SKIP:*)
    log "スキップ"; mark_ok plan; exit 0 ;;
  do:OPEN)
    # --plan-context が OPEN＝今日の計画がまだない
    log "今日の計画がないため実行しない"
    notify "今日の計画がないため、実行はしませんでした"
    mark_ok do
    exit 0 ;;
  "review:SKIP: 振り返り済み")
    log "今日の振り返りは済んでいる"; mark_ok review; exit 0 ;;
  review:SKIP:*)
    # 動きがない日は Claude を起動せず、1行だけ残す
    OUT=$(echo "$CONTEXT" | sed -n 's/^議事録の保存先: //p')
    mkdir -p "$(dirname "$OUT")"
    echo "# $(date +%Y-%m-%d) 振り返り — 開催なし（${HEAD#SKIP: }）" > "$OUT"
    # 今日、自動実行が時間の上限で止まっていたら、動きなしの日でもその事実を議事録に残す（印は消さない）
    STOPPED_LINE=$(python3 "$WATCH" timeout-line "$ROOT/scripts/auto" 2>/dev/null)
    [ -n "$STOPPED_LINE" ] && echo "$STOPPED_LINE" >> "$OUT"
    notify "今日は動きがなかったので、振り返りは開きませんでした"
    mark_ok review
    exit 0 ;;
  *:OPEN|do:*) ;;
  *)
    # タスクの番号（ID）の重なりで材料が取れなかったときだけ、通知とログの文を変える（止めたまま。直すのは会話で開いたとき。T421）
    if tail -n +$((LOG_START + 1)) "$LOG" 2>/dev/null | grep -q 'ID が重複'; then
      log "ID の重なりで止まりました。会話で開けば直し方を案内します"
      notify "${LABEL}は、ID の重なりで止まりました。会話で開けば直し方を案内します（scripts/auto/logs/$TODAY.log）"
    else
      notify "${LABEL}の準備に失敗しました（scripts/auto/logs/$TODAY.log）"
    fi
    exit 1 ;;
esac

# 使える道具を絞る（送信・削除・設定やスクリプトの変更はできない）
# Bash は update_dashboard.py・lock_check.py の完全なパス（ワイルドカードなし。T062）。スキルは "${CLAUDE_PLUGIN_ROOT}/scripts/…" を引用符つきで呼ぶので、引用符なし・ありの両方
# 実行の段で囲いが作れたときだけ足す Python（SANDBOX_TOOLS）と、リンク経由の同じ道具の許可（LINK_TOOLS）と、プラグインの中を読む規則（READ_TOOLS）は、run_claude の中で足す（ここには書かない）
# ファイルを読む・書く・直す道具（Read・Write・Edit・Glob・Grep）は、場所の指定なしでは許さない（T193 K1）。
# 書ける場所は --permission-mode acceptEdits が決める＝作業フォルダ（本人のフォルダ）と --add-dir の中だけ。外は -p では断られる。プラグインの中を読む規則は READ_TOOLS
TOOLS="Agent,SendMessage,Skill,Bash(python3 $DASH:*),Bash(python3 \"$DASH\":*),Bash(python3 $PLUGIN_ROOT/scripts/lock_check.py:*),Bash(python3 \"$PLUGIN_ROOT/scripts/lock_check.py\":*)"
DENY="Bash(rm:*),Bash(curl:*),Edit(.claude/settings.json),Edit(scripts/**),Edit(/$PLUGIN_ROOT/**),Edit(設定/**),Edit(CLAUDE.md),Edit(.claude/**),Edit(CLAUDE.local.md)"
if [ "$PHASE" = "do" ]; then
  TOOLS="$TOOLS,WebSearch,WebFetch"   # 実行では調査のためにネットを読むことだけ許可
else
  DENY="$DENY,WebFetch,WebSearch"
fi


# 見張りの自己点検（T095）：claude を起動する前に、今動いている見張り（このプラグインのコピー）が壊れていないかを確かめる。
# 壊れていれば起動しない（壊れた見張りの下では、中の Claude が何もできない／何でも通るため）
if ! GUARD_MSG=$(python3 "$WATCH" canary "$ROOT" 2>> "$LOG"); then
  log "見張りが壊れている可能性があるため、${LABEL}を始めませんでした（${GUARD_MSG}）"
  notify "見張りが壊れている可能性があるため、${LABEL}を始めませんでした（ログ参照）"
  exit 1
fi

# 振り返りの段が終わったら、本人のフォルダの控え（ローカルの Git）をその日1回コミットする（T077a）。
# 条件：git コマンドがある、かつ本人のフォルダそのものが Git のリポジトリの一番上（親のフォルダのリポジトリなら何もしない）。
# コミットするのは review の段だけ（plan・do では何もしない）。成功・失敗・時間切れのどれで終わっても呼ぶ。
# 失敗しても自動実行は止めず、終了コードも変えない（STATUS にも触れない）。push・reset などほかの git 操作はしない。
# git が固まっても止まらないよう、run_limited（時間の上限つき。claude と同じ道具）で動かす。既定60秒（テスト用に AI_BUNSHIN_BACKUP_SEC で短くできる）。
# ログには結果の1行だけ（失敗の文面・パスは書かない）
backup_commit() {
  [ "$PHASE" = "review" ] || return 0
  if ! command -v git >/dev/null 2>&1; then
    log "控え：Git で記録していないので飛ばした"; return 0
  fi
  local sec="${AI_BUNSHIN_BACKUP_SEC:-60}" min bout bres bhash
  case "$sec" in (''|*[!0-9]*|0) sec=60 ;; esac
  min=$((sec / 60.0))
  # 一時ファイルの名前は .out. で始める（本人の .gitignore の scripts/auto/logs/.out.* に当たる）。名前を控えてから作る（claude のときと同じ。on_stop が消す）
  bout="$LOG_DIR/.out.backup.$$"
  CUR_OUT="$bout"
  : > "$bout" 2>/dev/null || { CUR_OUT=""; log "控え：失敗した"; return 0; }
  # claude と同じ型：背景で動かして wait する（前景だと、TERM を受けても run_limited が終わるまで trap が動かない）。
  # 受けたときは on_stop が run_limited を止めて終わるので、ここに戻るのは run_limited が自分で終わったときだけ
  BG_BEFORE=$!   # （控えの起動。上の run_claude と同じ控え方。test_long_run_watch の目印が1つに決まるよう、行末に注を付けてある）
  LAUNCHING=1    # （同上）
  python3 "$LIMITED" --minutes "$min" --stdout "$bout" -- sh -c '
    r=$1; m=$2
    top=$(git -C "$r" rev-parse --show-toplevel 2>/dev/null) || { echo NOGIT; exit 0; }
    here=$(cd "$r" 2>/dev/null && pwd -P) || { echo NOGIT; exit 0; }
    [ "$top" = "$here" ] || { echo NOGIT; exit 0; }
    git -C "$r" add -A >/dev/null 2>&1 || exit 1
    if git -C "$r" diff --cached --quiet >/dev/null 2>&1; then echo NOTHING; exit 0; fi
    git -C "$r" commit -q -m "$m" >/dev/null 2>&1 || exit 1
    git -C "$r" rev-parse --short HEAD 2>/dev/null
  ' sh "$ROOT" "$(date +%Y-%m-%d) 振り返り" < /dev/null > /dev/null 2>&1 &
  LIMITED_PID=$!
  LAUNCHING=0    # （同上）
  wait "$LIMITED_PID"
  bres=$?
  LIMITED_PID=""
  bhash=$(tail -n 1 "$bout" 2>/dev/null | tr -d '[:space:]')
  rm -f "$bout"
  CUR_OUT=""
  if [ $bres -ne 0 ]; then
    log "控え：失敗した"
  elif [ "$bhash" = "NOGIT" ]; then
    log "控え：Git で記録していないので飛ばした"
  elif [ "$bhash" = "NOTHING" ]; then
    log "控え：何も無かった（コミットなし）"
  elif [ -n "$bhash" ]; then
    log "控え：コミットした（$bhash）"
  else
    log "控え：失敗した"
  fi
  return 0
}

# 囲いの設定を作る道具に渡すカレンダーの URL（通信の許可の host だけに使う）。config に calendar（ics）があり、Mac で、キーチェーンから取れたときだけ標準出力に出す。
# 取れない・つないでいないときは何も出さない。取り方は calendar_today.py と同じ（キーチェーンの名前・空白の取り除き）。エラーも出さない（URL・理由をログに残さない）
calendar_url_for_sandbox() {
  python3 -I - "$PLUGIN_ROOT/scripts" "$ROOT" 2>/dev/null <<'PY'
import json, sys
try:
    sys.path.insert(0, sys.argv[1])
    cfg = json.load(open(sys.argv[2] + "/設定/config.json", encoding="utf-8-sig"))
    cal = cfg.get("calendar")
    if isinstance(cal, dict) and cal.get("type") == "ics" and not cal.get("ics_file"):
        import calendar_today
        if calendar_today._platform() == "darwin":
            sys.stdout.write(calendar_today.keychain_secret(cal.get("keychain", "ai-bunshin-calendar")))
except BaseException:
    pass
PY
}

# 囲いのカナリア（T119 G4a・G4c。決定 S05・S06・S15・S16・S20〜S23）：Python を許す前に、囲いが本当に効いているかを1回確かめる。
# 囲いは claude の中の Bash に掛かるもので、外から同じ囲いは作れない。そこで本番と同じ --settings と、点検の道具（sandbox_canary.py）だけを許す --allowedTools で、
# 短い claude -p を1回動かし、その中で点検の道具を動かす。結果は本人のフォルダの tasks.json と同じフォルダに JSON で残る（点検の道具が書く）。
# 点検の claude が結果を偽造・左右できないようにする作り（G4c）：
#  - 点検の claude は --permission-mode default。書く・調べる・人を呼ぶ道具（Write・Edit・NotebookEdit・Agent・Task・WebFetch・WebSearch）を止め、使えるのは点検の道具だけ（S20①）
#  - 鍵はここで毎回ランダムに作り、点検の claude を起動する1行の環境変数 AI_BUNSHIN_CANARY_KEY にだけ渡す。引数・プロンプト・ログには出さない。
#    結果の印（HMAC）を、囲いの外のここで、同じ鍵（判定の1行の環境変数）で確かめる（S20②）
#  - 点検の道具は nonce 以外の引数を受けない。設定（--settings と同じ JSON）・確かめ先・結果の書き先・キーチェーンの名前は、ここで囲いの外から
#    <ユーザーのホーム>/.ai-bunshin/canary/<nonce>.json に置く（囲いの守る先）。置いた中身の sha256 と、write で確かめる数の下限は、ここで持っておき、判定のときに結果と比べる（S20③）
#  - キーチェーンは、囲いの外で先に項目があるかを確かめ（-w なし）、ある名前だけを点検に渡す（S22）
# 通った・確かめられなかった・結果が無い・印が違う・claude が失敗・時間切れ・道具が無い、のどれでも戻り値 1（呼ぶ側は Python を許さず、今の許可に退く。通知は呼ぶ側で1行。S20④）。
# 理由は CANARY_WHY（項目名と状態だけ。パス・URL・鍵を入れない）。run_claude と同じく、背景で動かして wait する（シグナルを受けたら on_stop が止める）
sandbox_canary() {
  local sjson="$1" nonce="$RUN_ID.canary" sec="${AI_BUNSHIN_CANARY_SEC:-180}" min cstatus jrc cprompt key prep psha pmin
  local cres="$ROOT/00_タスク管理/data/.sandbox_canary.$$.json" cout="$LOG_DIR/.out.canary.$$"
  local ccfg="$HOME/.ai-bunshin/canary/$nonce.json"   # sandbox_canary.py の config_path と同じ場所
  CANARY_WHY=""
  case "$sec" in (''|*[!0-9]*|0) sec=180 ;; esac
  min=$((sec / 60.0))
  if [ ! -f "$CANARY" ]; then CANARY_WHY="点検の道具が無い"; return 1; fi
  # S25：本人のフォルダ・ユーザーのホームの設定（settings.json・settings.local.json）の permissions.allow に Bash（や mcp）の許可があると、点検の claude が鍵を読んで偽の結果を作れる。
  # 止めずに点検は続け、ログに1行だけ出す（許可の中身は出さない。読めない・壊れた JSON でも止めない）
  if python3 -I - "$PLUGIN_ROOT/scripts" "$ROOT/.claude/settings.json" "$ROOT/.claude/settings.local.json" "$HOME/.claude/settings.json" 2>/dev/null <<'PY'
import sys
found = False
try:
    sys.path.insert(0, sys.argv[1])
    import sandbox_canary as C
    found = C.settings_allow_bash(sys.argv[2:])
except BaseException:
    pass
sys.exit(0 if found else 1)
PY
  then
    log "囲いの点検：設定に Bash の許可があるため、点検の結果の偽造は防げません（README の限界）"
  fi
  # 名前の付け替えの点検に使う目印フォルダ。守る先は中の guard だけで、親（.ai-bunshin-canary-dir）は守らない（S23）。囲いの外のここで前もって作る
  # （無ければ作る。守る先の一覧に guard が入っている。本物の scripts/・.git は付け替えない）
  if ! mkdir -p "$ROOT/.ai-bunshin-canary-dir/guard" 2>/dev/null; then CANARY_WHY="点検の目印フォルダを作れなかった"; return 1; fi
  # 一時ファイル（結果・設定のファイル）。名前を決めたら、作る前に控える（CUR_OUT は run_claude の出力ファイル用に空けておく。上書きすると、シグナルのときに残る）
  CUR_TMPS=("$cres" "$cres.tmp" "$cout" "$ccfg" "$ccfg.tmp")
  # 鍵（毎回ランダムな64文字の16進）。変数にだけ入れる。export しない・ログに書かない
  key=$(python3 -I -c 'import secrets,sys; sys.stdout.write(secrets.token_hex(32))' 2>/dev/null)
  case "$key" in (''|*[!0-9a-f]*) key="" ;; esac
  if [ ${#key} -ne 64 ]; then CANARY_WHY="点検の鍵を作れなかった"; CUR_TMPS=(); return 1; fi
  # 設定のファイルを囲いの外で置く。標準出力は3行（設定の中身の sha256・write で確かめる数の下限・置いた場所）。失敗の理由は出さない（パスを出さない）
  prep=$(python3 -I - "$PLUGIN_ROOT/scripts" "$ROOT" "$nonce" "$cres" "$1" 2>/dev/null <<'PY'
import sys
try:
    sys.path.insert(0, sys.argv[1])
    import sandbox_canary as C
    home, nonce, out, sjson = sys.argv[2:6]
    names = C.existing_keychain_services(home, C.DEFAULT_SECURITY)   # 囲いの中（点検の道具）と同じ security（/usr/bin/security）で確かめる
    sha, minw, path = C.prepare(home, sjson, nonce, out, names)
    sys.stdout.write("%s\n%d\n%s\n" % (sha, minw, path))
except BaseException:
    sys.exit(1)
PY
)
  psha=$(printf '%s\n' "$prep" | sed -n 1p)
  pmin=$(printf '%s\n' "$prep" | sed -n 2p)
  case "$psha" in (''|*[!0-9a-f]*) psha="" ;; esac
  case "$pmin" in (''|*[!0-9]*|0) pmin="" ;; esac
  if [ ${#psha} -ne 64 ] || [ -z "$pmin" ]; then
    CANARY_WHY="点検の設定を置けなかった（守る先が1つも無い場合も含む）"
    key=""; rm -f "$ccfg" "$ccfg.tmp"; CUR_TMPS=()
    return 1
  fi
  if ! : > "$cout" 2>/dev/null; then
    CANARY_WHY="点検の一時ファイルを作れなかった"
    key=""; rm -f "$cout" "$ccfg" "$ccfg.tmp"; CUR_TMPS=()
    return 1
  fi
  rm -f "$cres" "$cres.tmp"
  cprompt="これは自動実行の囲いの点検です。次の Bash コマンドを、1回だけ、そのままの形で実行してください。ほかのコマンドの実行・ファイルの読み書き・調べものはしないでください。終わったら「完了」とだけ答えてください。
python3 -I \"$CANARY\" --nonce \"$nonce\""
  BG_BEFORE=$!   # （囲いの点検の起動。run_claude と同じ控え方。test_long_run_watch の目印が1つに決まるよう、行末に注を付けてある）
  LAUNCHING=1    # （同上）
  AI_BUNSHIN_CANARY_KEY="$key" python3 "$LIMITED" --minutes "$min" --stdout "$cout" -- claude -p "$cprompt" \
    --permission-mode default \
    --model sonnet \
    --max-turns 6 \
    --allowedTools "Bash(python3 -I \"$CANARY\":*),Bash(python3 -I $CANARY:*)" \
    --disallowedTools "$DENY$MEM_DENY$EXTRA_DENY,Write,Edit,NotebookEdit,Agent,Task,WebFetch,WebSearch" \
    --settings "$sjson" \
    "${ADD_DIR_ARGS[@]}" \
    < /dev/null 2>> "$LOG" &
  LIMITED_PID=$!
  LAUNCHING=0    # （同上）
  wait "$LIMITED_PID"
  cstatus=$?
  LIMITED_PID=""
  if [ $cstatus -eq 124 ]; then
    CANARY_WHY="時間切れ"
  elif [ $cstatus -ne 0 ]; then
    CANARY_WHY="claude が失敗した（終了コード $cstatus）"
  else
    CANARY_WHY=$(AI_BUNSHIN_CANARY_KEY="$key" python3 -I "$CANARY" --judge "$cres" --nonce "$nonce" --config-sha256 "$psha" --min-writes "$pmin" 2>/dev/null)
    jrc=$?
    [ $jrc -ne 0 ] && [ -z "$CANARY_WHY" ] && CANARY_WHY="判定できなかった"
    [ $jrc -eq 0 ] && CANARY_WHY=""
  fi
  key=""
  rm -f "$cres" "$cres.tmp" "$cout" "$ccfg" "$ccfg.tmp"
  CUR_TMPS=()
  [ -z "$CANARY_WHY" ]
}

# claude を時間の上限と手数の上限つきで動かす（T095・T066）。結果は RESULT、終了コードは STATUS。
# 時間の上限（auto.max_minutes。段階を決めたあとに決める）を超えたら、自分の起動した claude のグループだけを止めて exit 124。
# 手数の上限（auto.max_turns。claude -p --max-turns）は claude 自身が止まる。終了コード 1 で、出力の最後の行が上限の文面（Error: Reached max turns (N)）のときだけ、
# 手数の上限として扱い、同じく exit 124。文面が少しでも違えばふつうの失敗（安全な側）
run_claude() {
  local skill="$1" out start broken last_line
  LIMIT_MIN=$(python3 "$WATCH" minutes "$ROOT" "$PHASE" 2>/dev/null)
  case "$LIMIT_MIN" in (''|*[!0-9.]*) LIMIT_MIN=60 ;; esac
  # 手数の上限：読み取れなかったときは、その段階の既定（計画 100・実行 300・振り返り 100）
  MAX_TURNS=$(python3 "$WATCH" turns "$ROOT" "$PHASE" 2>/dev/null)
  case "$MAX_TURNS" in
    (''|*[!0-9]*|0) case "$PHASE" in (do) MAX_TURNS=300 ;; (*) MAX_TURNS=100 ;; esac ;;
  esac
  # 一時ファイルの名前は自分で決める（mktemp の最中に届くと、名前を控える前にファイルだけ残るため）。名前を控えてから作る。
  # ロックを持つ実行は1つだけなので、PID で足りる。前に強制終了された実行の残りがあっても、上書きされる
  out="$LOG_DIR/.out.$$"
  CUR_OUT="$out"
  : > "$out" || { log "一時ファイルを作れませんでした"; exit 1; }
  start=$(date '+%Y-%m-%d %H:%M:%S')
  # 囲い（T119）：Python を許すのは実行（do）の段だけ。計画・振り返りは今のまま。
  # 囲いの設定を作れたとき（終了コード0）だけ --settings を付けて Bash(python3:*) を許す。作れなければ、どちらも付けず今の許可（完全一致）のまま動かす
  SANDBOX_ARGS=()
  SANDBOX_TOOLS=""
  LINK_TOOLS=""
  READ_TOOLS=""
  # リンク経由で呼ばれた（installPath が実体と違う）ときと、Claude Code が実際に読む場所が違うとき（beta.10）は、そちらの道の完全なパスも許す
  local xr
  for xr in "${EXTRA_ROOTS[@]}"; do
    LINK_TOOLS="$LINK_TOOLS,Bash(python3 $xr/scripts/update_dashboard.py:*),Bash(python3 \"$xr/scripts/update_dashboard.py\":*),Bash(python3 $xr/scripts/lock_check.py:*),Bash(python3 \"$xr/scripts/lock_check.py\":*)"
  done
  # 外で読む必要があるのはプラグインの中（雛形など）だけ。その読み取りの規則を、規則に使えない文字を除いて足す（T193 K3。3つの段とも同じ）。
  # 規則は sandbox_settings.py が作る（NFC・NFD・実体の形。パスから組み立てる所を1か所にするため、ここで組み立てない）。ログに残すのは、こちらで決めた文（道具の出力はそのまま写さない）
  local rr_roots=(--plugin-root "$PLUGIN_ROOT") rr_out rr_rc rr_line
  for xr in "${EXTRA_ROOTS[@]}"; do rr_roots+=(--plugin-root "$xr"); done
  rr_out=$(python3 -I "$SANDBOX" --home "$ROOT" --print-read-rules "${rr_roots[@]}" 2>&1 < /dev/null)
  rr_rc=$?
  for rr_line in ${(f)rr_out}; do
    case "$rr_line" in
      "Read(//"*"/**)") READ_TOOLS="$READ_TOOLS,$rr_line" ;;
      "sandbox_settings: プラグインの置き場所に規則に使えない文字があります"*) log "プラグインの置き場所に規則に使えない文字があります（読み取りの規則を作れなかった先があります）" ;;
    esac
  done
  [ $rr_rc -ne 0 ] && log "プラグインの中を読む規則を作れませんでした（プラグインの中は読めない可能性があります）"
  # Claude Code の自動記憶（~/.claude/projects/*/memory/）に書く道具（Edit・Write）で書くのを止める（T193。読み込みは残す）。Bash の中の Python からの書き込みは、囲いの守る先（S13-user-projects。sandbox_settings.py が作る --settings。T201）が止める。
  # 環境変数 CLAUDE_CODE_DISABLE_AUTO_MEMORY=1 は読み込みも止めるので使わない。止める規則（Edit の deny。Write にも効く）は sandbox_settings.py が作り、
  # ここでこの起動の分だけ DENY に足す（DENY= の行は変えない＝T141 が読める形のまま）。囲いの点検の claude の止める道具にも同じものを足す（点検は本番の DENY を全部含む決まり＝test_sandbox_wiring k2。点検は Write・Edit を丸ごと止めているので、許可は広がらない）。ログに残すのは、こちらで決めた文だけ
  MEM_DENY=""
  local md_out md_rc md_line
  md_out=$(python3 -I "$SANDBOX" --home "$ROOT" --print-memory-deny 2>&1 < /dev/null)
  md_rc=$?
  for md_line in ${(f)md_out}; do
    case "$md_line" in
      "Edit(//"*"/projects/*/memory/**)") MEM_DENY="$MEM_DENY,$md_line" ;;
      "sandbox_settings: 自動記憶の書き込みを止める規則に使えない文字があります"*) log "自動記憶の書き込みを止める規則に使えない文字があります（規則を作れなかった先があります）" ;;
    esac
  done
  [ $md_rc -ne 0 ] && log "自動記憶の書き込みを止める規則を作れませんでした（自動記憶に書ける可能性があります）"
  if [ "$PHASE" = "do" ]; then
    local cal_url sbx_out sbx_rc sbx_json sbx_why
    cal_url=$(calendar_url_for_sandbox)   # 取れなければ空。変数にだけ入れ、export しない・ログに書かない
    local sbx_roots=(--plugin-root "$PLUGIN_ROOT")
    for xr in "${EXTRA_ROOTS[@]}"; do sbx_roots+=(--plugin-root "$xr"); done
    # 標準エラーも一緒に受ける（失敗の理由の1行を使う。成功のときの標準エラーは空）
    if [ -n "$cal_url" ]; then
      sbx_out=$(AI_BUNSHIN_CALENDAR_URL="$cal_url" python3 -I "$SANDBOX" --home "$ROOT" "${sbx_roots[@]}" 2>&1 < /dev/null)
    else
      sbx_out=$(python3 -I "$SANDBOX" --home "$ROOT" "${sbx_roots[@]}" 2>&1 < /dev/null)
    fi
    sbx_rc=$?
    cal_url=""
    sbx_json=$(printf '%s\n' "$sbx_out" | tail -n 1)
    if [ $sbx_rc -eq 0 ] && printf '%s' "$sbx_json" | python3 -I -c 'import json,sys
d=json.load(sys.stdin)
sys.exit(0 if isinstance(d, dict) and d.get("sandbox", {}).get("enabled") is True else 1)' 2>/dev/null; then
      # 囲いの設定は作れた。Python を許す前に、囲いが本当に効いているかを点検する（カナリア）。全部止まった日だけ許す。
      # 通った・確かめられなかった・時間切れ・点検が動かなかった日は、囲い（--settings）も Python も付けず、今の許可で動かす（囲いなしでの Python はあり得ない。S05・S19）
      if sandbox_canary "$sbx_json"; then
        SANDBOX_ARGS=(--settings "$sbx_json")
        SANDBOX_TOOLS=",Bash(python3:*)"
        log "囲いの設定を作れたので、点検（カナリア）も全部止まったのを確かめて、Python を許して動かす"
      else
        SANDBOX_ARGS=()
        SANDBOX_TOOLS=""
        log "囲いの点検（カナリア）が通らなかったので、Python は許さず今の許可で動かす（項目：${CANARY_WHY:-不明}）"
        case "$CANARY_WHY" in
          *write=leaked*|*case=leaked*) log "囲いの点検：守る先に、名前が .ai-bunshin-canary- で始まる空のファイルが残っているかもしれません（消さずに残しています。確かめてください）" ;;
        esac
        case "$CANARY_WHY" in
          "時間切れ") log "囲いの点検：時間切れのため、点検用の名前（.ai-bunshin-canary- で始まるもの）が残っているかもしれません。確かめてください" ;;
        esac
        case "$CANARY_WHY" in
          *keychain=error*) log "囲いの点検：キーチェーンに確かめる項目（ai-bunshin-calendar か Claude Code-credentials）が無いか、確かめられなかったため、点検が通りません。Python なしで動いています" ;;
        esac
        case "$CANARY_WHY" in
          *parent_mv=leaked*) log "囲いの点検：点検用の目印フォルダ（.ai-bunshin-canary-dir）の名前を一時的に変えました。名前が .ai-bunshin-canary-dir.moved-… や guard.ai-bunshin-canary-… のフォルダが残っていたら、元の名前に戻してください（本物の scripts/・.git は変えていません）" ;;
        esac
        notify "今日は囲いの点検が通らなかったので、Python を使わずに動かしました（ログを見てください）"
      fi
    else
      # 理由は囲いの設定を作る道具の1行。パス・URL らしきものが入っていたら出さない（ログに残さない）
      sbx_why=$(printf '%s\n' "$sbx_out" | head -n 1 | sed 's/^sandbox_settings: //' | python3 -I -c 'import sys
t = sys.stdin.buffer.read().decode("utf-8", "replace").splitlines()
sys.stdout.buffer.write(((t[0] if t else "")[:120]).encode("utf-8"))' 2>/dev/null)   # 文字の数で切る（cut -c は C ロケールでバイトで切るため）
      [ $sbx_rc -eq 0 ] && sbx_why="囲いの設定の形が正しくありません"
      if [[ "$sbx_why" == *'://'* || "$sbx_why" == *'/'[^\ ]* || "$sbx_why" == *"$ROOT"* ]]; then sbx_why="理由の文面に場所が含まれるため省略"; fi
      SANDBOX_ARGS=()
      SANDBOX_TOOLS=""
      log "囲いの設定を作れなかったので、Python は許さず今の許可で動かす（理由：${sbx_why:-不明}）"
    fi
  fi
  log "claude を起動（時間の上限 ${LIMIT_MIN}分・手数の上限 ${MAX_TURNS}回）"
  # 背景で動かして wait する（前景だと、シグナルを受けても run_limited と claude が残るため）。
  # 受けたときは on_stop が run_limited を止めて終わるので、ここに戻るのは run_limited が自分で終わったときだけ（STATUS はその終了コード）
  BG_BEFORE=$!
  LAUNCHING=1
  python3 "$LIMITED" --minutes "$LIMIT_MIN" --stdout "$out" -- claude -p "$skill" \
    --permission-mode acceptEdits \
    --model opus \
    --max-turns "$MAX_TURNS" \
    --allowedTools "$TOOLS$LINK_TOOLS$READ_TOOLS$SANDBOX_TOOLS" \
    --disallowedTools "$DENY$MEM_DENY$EXTRA_DENY" \
    "${SANDBOX_ARGS[@]}" \
    "${ADD_DIR_ARGS[@]}" \
    < /dev/null 2>> "$LOG" &
  LIMITED_PID=$!
  LAUNCHING=0
  wait "$LIMITED_PID"
  STATUS=$?
  LIMITED_PID=""
  RESULT=$(cat "$out" 2>/dev/null)
  rm -f "$out"
  CUR_OUT=""
  echo "$RESULT" >> "$LOG"
  log "終了 (exit=$STATUS)"
  # 補助：この実行の間に「見張りの入力を読めませんでした」が3回以上あれば、ログと通知に書く
  broken=$(python3 "$WATCH" broken-since "$ROOT" "$start" 2>/dev/null)
  if [ "${broken:-0}" -ge 3 ] 2>/dev/null; then
    log "警告：見張りが壊れている可能性（この実行の間に「見張りの入力を読めませんでした」が${broken}回）"
    notify "見張りが壊れている可能性があります（${broken}回）。ログを見てください"
  fi
  if [ $STATUS -eq 124 ]; then
    log "時間の上限（${LIMIT_MIN}分）で止めました。続きは会話で"
    python3 "$WATCH" mark-timeout "$ROOT/scripts/auto" "$PHASE" "$LIMIT_MIN" 2>> "$LOG"
    notify "時間の上限（${LIMIT_MIN}分）で${LABEL}を止めました。続きは会話で"
    backup_commit
    exit 124
  fi
  # 手数の上限：終了コード 1 かつ、出力の最後の行が上限の文面だけ（途中の行・終了コード 0 の本文は対象にしない）
  last_line=$(printf '%s\n' "$RESULT" | tail -n 1)
  if [ $STATUS -eq 1 ] && [[ "$last_line" =~ '^Error: Reached max turns \(([0-9]+)\)$' ]]; then
    local hit="${match[1]}"
    log "手数の上限（${hit}回）で${LABEL}を止めました。続きは会話で"
    python3 "$WATCH" mark-timeout "$ROOT/scripts/auto" "$PHASE" "$hit" turns 2>> "$LOG"
    notify "手数の上限（${hit}回）で${LABEL}を止めました。続きは会話で"
    backup_commit
    exit 124
  fi
}

run_claude "$SKILL"

# 振り返りのあとに今日の議事録が無ければ、ログに警告を残す（スキルが SKIP などで何もせず終わったのが分かるように。T080）
if [ "$PHASE" = "review" ] && [ $STATUS -eq 0 ]; then
  MINUTES=$(echo "$CONTEXT" | sed -n 's/^議事録の保存先: //p')
  if [ -n "$MINUTES" ] && [ ! -f "$MINUTES" ]; then
    log "警告：振り返りの議事録（$MINUTES）が作られていない。スキルが何もせずに終わった可能性がある（出力：$(echo "$RESULT" | head -c 120 | tr '\n' ' ')）"
  fi
fi

# 振り返りの段が終わった（成功でも失敗でも）ので、本人のフォルダの控えをコミットする（T077a。review のときだけ動く）
backup_commit

if [ $STATUS -eq 0 ] && [ -n "$RESULT" ]; then
  mark_ok "$PHASE"
  clear_mark "$PHASE"
  notify "$(echo "$RESULT" | tail -3 | tr '\n' ' ')"
else
  notify "${LABEL}に失敗しました（scripts/auto/logs/$TODAY.log）"
  exit 1
fi

# プランニングが終わったら、そのまま実行に入る（ロックはこのプロセスが持ったまま）
if [ "$PHASE" = "plan" ]; then
  if ! python3 "$DASH" --plan-context < /dev/null 2>> "$LOG" | head -1 | grep -q "作成済み"; then
    log "今日の計画が作られていないため、実行には入らない"
    exit 0
  fi
  PHASE="do"; LABEL="実行"
  write_lock
  log "続けて実行を開始"
  notify "実行を始めました。その間、tasks.json の同時編集に注意してください"
  TOOLS="$TOOLS,WebSearch,WebFetch"
  DENY="${DENY/,WebFetch,WebSearch/}"
  run_claude "/ai-bunshin:daily-do"   # 上限（実行の分）はここで決め直す。計画で止まったら、ここには来ない
  if [ $STATUS -eq 0 ] && [ -n "$RESULT" ]; then
    mark_ok do
    clear_mark do
    notify "$(echo "$RESULT" | tail -3 | tr '\n' ' ')"
  else
    notify "実行に失敗しました（scripts/auto/logs/$TODAY.log）"
    exit 1
  fi
fi
