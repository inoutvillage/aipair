#!/usr/bin/env bash
# aipair-relay-here must refuse to fire a relay whose sibling libs are not all present
# (D3 A6): --help imports them, so a missing lib fails the load check before anything else.
#   bash tests/relay-here-libcheck.sh
set -uo pipefail
HERE="$(cd "$(dirname "$0")" && pwd -P)"; REPO="$(dirname "$HERE")"
command -v tmux >/dev/null 2>&1 || { echo "skip (no tmux)"; exit 0; }
W="$(mktemp -d "${TMPDIR:-/tmp}/aipair-lc.XXXXXX")"
# relay-here keeps its per-bridge lock files under ${TMPDIR:-/tmp} (never deleted, by design): point TMPDIR at the
# test's own dir so each run's private sockets do not leave lock files in the real /tmp (removed with $W on exit)
export TMPDIR="$W/tmp"; mkdir -p "$TMPDIR"
# aipair-relay-here does a bare `tmux has-session` for session resolution, which would hit the
# user's DEFAULT server. Force every tmux call onto a PRIVATE -L socket so this test never
# touches the production server (guardrail; same isolation as the other tmux tests).
REAL_TMUX="$(command -v tmux)"; SOCKET="aipair-lc-$$-$RANDOM"
# The shim also carries two TEST HOOKS used by the ignition tests below (both opt-in per test):
#   AIPAIR_TEST_TMUX_LOG   — append every tmux invocation (so a test can prove nothing was sent)
#   AIPAIR_TEST_CMD_ANSWERS — a file of canned `#{pane_current_command}` answers, one per line,
#                             consumed in order (then it falls through to the real tmux). Lets a test
#                             make the bridge "become busy" exactly between two checks. Consumption
#                             uses tail -n +2 (never `sed -i`, which needs an argument on macOS).
#                             The line `__FAIL__` makes that one query FAIL (exit 1, no output).
#   AIPAIR_TEST_FAIL_FORMAT — every `display-message` whose format contains this string fails
#                             (exit 1, no output): injects a tmux query failure for one format.
#   AIPAIR_TEST_PAUSE_DIR   — the FIRST `capture-pane` creates <dir>/ready and then waits until
#                             <dir>/release exists: holds one relay-here in the middle of igniting.
cat > "$W/tmux" <<'SHIM'
#!/usr/bin/env bash
REAL="$AIPAIR_TEST_REAL_TMUX"; SOCK="$AIPAIR_TEST_SOCKET"
"$REAL" -L "$SOCK" start-server 2>/dev/null || true
"$REAL" -L "$SOCK" set-option -g exit-empty off 2>/dev/null || true
[ -n "${AIPAIR_TEST_TMUX_LOG:-}" ] && printf '%s\n' "$*" >> "$AIPAIR_TEST_TMUX_LOG"
if [ -n "${AIPAIR_TEST_PAUSE_DIR:-}" ] && [ "${1:-}" = capture-pane ] && [ ! -e "$AIPAIR_TEST_PAUSE_DIR/ready" ]; then
  : > "$AIPAIR_TEST_PAUSE_DIR/ready"
  while [ ! -e "$AIPAIR_TEST_PAUSE_DIR/release" ]; do sleep 0.05; done
fi
if [ -n "${AIPAIR_TEST_FAIL_FORMAT:-}" ] && [ "${1:-}" = display-message ]; then
  case " $* " in *"$AIPAIR_TEST_FAIL_FORMAT"*) exit 1 ;; esac
fi
if [ -n "${AIPAIR_TEST_CMD_ANSWERS:-}" ] && [ "${1:-}" = display-message ]; then
  case " $* " in
    *"#{pane_current_command}"*)
      ans="$(head -1 "$AIPAIR_TEST_CMD_ANSWERS" 2>/dev/null)"
      if [ -n "$ans" ]; then
        tail -n +2 "$AIPAIR_TEST_CMD_ANSWERS" > "$AIPAIR_TEST_CMD_ANSWERS.rest" 2>/dev/null \
          && mv "$AIPAIR_TEST_CMD_ANSWERS.rest" "$AIPAIR_TEST_CMD_ANSWERS"
        [ "$ans" = __FAIL__ ] && exit 1
        printf '%s\n' "$ans"; exit 0
      fi ;;
  esac
fi
exec "$REAL" -L "$SOCK" "$@"
SHIM
chmod +x "$W/tmux"
export AIPAIR_TEST_REAL_TMUX="$REAL_TMUX" AIPAIR_TEST_SOCKET="$SOCKET"
trap '"$REAL_TMUX" -L "$SOCKET" kill-server 2>/dev/null || true; rm -f "${TMUX_TMPDIR:-/tmp}/tmux-$(id -u)/$SOCKET" 2>/dev/null || true; rm -rf "$W"' EXIT
# refuse to run unless the shim provably targets the private socket (never the default server)
"$REAL_TMUX" -L "$SOCKET" new-session -d -s probe 2>/dev/null
want="$("$REAL_TMUX" -L "$SOCKET" display-message -p -t probe '#{socket_path}')"
got="$(PATH="$W:$PATH" tmux display-message -p -t probe '#{socket_path}')"
"$REAL_TMUX" -L "$SOCKET" kill-session -t probe 2>/dev/null || true
if [ "$got" != "$want" ] || [ "$(basename "$got")" != "$SOCKET" ]; then
  echo "tmux shim not effective (got '$got', want '$want') — refusing to touch the default server" >&2; exit 2
fi
export PATH="$W:$PATH"
fail=0; n=0
chk() { n=$((n+1)); if eval "$1"; then echo "ok   $2"; else echo "FAIL $2"; fail=1; fi; }

# The relay/peer-log are thin entrypoints that import the aipairlib package sitting next to
# them (#7). complete set → import succeeds → the load gate passes (relay-here then dies later
# on 'no session', a DIFFERENT failure, proving it got past the gate).
mkdir -p "$W/full/aipairlib"
cp "$REPO/bin/aipair-relay" "$REPO/bin/peer-log" "$W/full/"; chmod +x "$W/full/aipair-relay" "$W/full/peer-log"
cp "$REPO/bin/aipairlib/"*.py "$W/full/aipairlib/"
out="$(env -u TMUX AIPAIR_RELAY_BIN="$W/full/aipair-relay" bash "$REPO/bin/aipair-relay-here" --session none 2>&1)" || true
echo "$out" | grep -q "ロードできない" && loaderr=1 || loaderr=0
chk "[ $loaderr -eq 0 ]" "complete install passes the lib-load gate"

# missing one package module (tmuxlib.py) → the relay import fails → relay-here dies at the gate
mkdir -p "$W/partial/aipairlib"
cp "$REPO/bin/aipair-relay" "$REPO/bin/peer-log" "$W/partial/"; chmod +x "$W/partial/aipair-relay" "$W/partial/peer-log"
for f in "$REPO/bin/aipairlib/"*.py; do [ "$(basename "$f")" = tmuxlib.py ] || cp "$f" "$W/partial/aipairlib/"; done
rc=0; out="$(env -u TMUX AIPAIR_RELAY_BIN="$W/partial/aipair-relay" bash "$REPO/bin/aipair-relay-here" --session none 2>&1)" || rc=$?
chk "[ $rc -ne 0 ]" "missing lib → relay-here exits non-zero (got $rc)"
echo "$out" | grep -q "ロードできない" && loaderr2=1 || loaderr2=0
chk "[ $loaderr2 -eq 1 ]" "missing lib → reports the load failure, not a generic error"


# tmux外 自動解決 + @aipair-dir 逆検証（CEO 指示 2026-08-25）: VS Code の専用ターミナルは tmux 外
# （$TMUX 未設定）。aipair-relay-here は session 名生成を自前で持たず、同梱 aipair name <cwd> へ委譲し、
# 解決した session の @aipair-dir と canonical(cwd) を逆検証してから点火する。AIPAIR_BIN を差し替えて固定。
FB="$W/fakebin"; mkdir -p "$FB"
printf '#!/usr/bin/env bash\n[ "$1" = name ] && { echo aipair-fake-sess; exit 0; }\nexit 1\n' > "$FB/aipair"; chmod +x "$FB/aipair"

# (1) AIPAIR_BIN が実行不能 → 「解決に必要な aipair が見つからない」で die（PATH 非依存＝$0 隣接を使う設計）
rc=0; out="$( (cd "$W"; env -u TMUX AIPAIR_BIN="$W/nope/aipair" AIPAIR_RELAY_BIN="$W/full/aipair-relay" bash "$REPO/bin/aipair-relay-here" --print) 2>&1 )" || rc=$?
printf '%s' "$out" | grep -q '解決に必要な aipair' && g=1 || g=0
chk "[ $rc -ne 0 ] && [ $g -eq 1 ]" "auto: AIPAIR_BIN unusable -> dies with '解決に必要な aipair'"

# (2) 委譲した session が存在しない → 'セッションが無い'（旧 'セッションの外' では死なない）
rc=0; out="$( (cd "$W"; env -u TMUX AIPAIR_BIN="$FB/aipair" AIPAIR_RELAY_BIN="$W/full/aipair-relay" bash "$REPO/bin/aipair-relay-here" --print) 2>&1 )" || rc=$?
printf '%s' "$out" | grep -q 'セッションが無い' && g=1 || g=0
chk "[ $g -eq 1 ]" "auto: delegates to aipair name and checks existence (セッションが無い)"
printf '%s' "$out" | grep -q 'セッションの外' && g=1 || g=0
chk "[ $g -eq 0 ]" "auto: no longer dies on 'セッションの外' (it delegates)"

# session を作り @aipair-dir を正しく設定 → 逆検証パス（--print が session を解決する）
tmux new-session -d -s aipair-fake-sess -c "$W" 2>/dev/null
tmux set-option -t aipair-fake-sess @aipair-dir "$W" 2>/dev/null
tmux split-window -t aipair-fake-sess -c "$W" 2>/dev/null
out="$( (cd "$W"; env -u TMUX AIPAIR_BIN="$FB/aipair" AIPAIR_RELAY_BIN="$W/full/aipair-relay" bash "$REPO/bin/aipair-relay-here" --print) 2>&1 )" || true
printf '%s' "$out" | grep -q 'session : aipair-fake-sess' && g=1 || g=0
chk "[ $g -eq 1 ]" "auto: @aipair-dir==canonical(cwd) -> resolves (reverse-verify passes)"

# --no-endless + --allow-untested-dialogs → launch 行に両フラグが入り --endless は入らない（🔄 非endless タスク用）
out="$( (cd "$W"; env -u TMUX AIPAIR_BIN="$FB/aipair" AIPAIR_RELAY_BIN="$W/full/aipair-relay" bash "$REPO/bin/aipair-relay-here" --print --no-endless --allow-untested-dialogs) 2>&1 )" || true
printf '%s' "$out" | grep '^launch' | grep -qF "'--no-endless'" && a=1 || a=0
printf '%s' "$out" | grep '^launch' | grep -qF "'--allow-untested-dialogs'" && b=1 || b=0
printf '%s' "$out" | grep '^launch' | grep -qF "'--endless'" && c=1 || c=0
chk "[ $a -eq 1 ] && [ $b -eq 1 ] && [ $c -eq 0 ]" "flags: --no-endless+--allow-untested-dialogs → launch に反映・--endless 無し"

# (2b) tmux外 + --dir=session の dir（別 cwd から）→ session 解決も監視 dir も --dir に揃う（cwd で選ばない）
out="$( (cd /tmp; env -u TMUX AIPAIR_BIN="$FB/aipair" AIPAIR_RELAY_BIN="$W/full/aipair-relay" bash "$REPO/bin/aipair-relay-here" --print --dir "$W") 2>&1 )" || true
printf '%s' "$out" | grep -q 'session : aipair-fake-sess' && g=1 || g=0
chk "[ $g -eq 1 ]" "auto+--dir: --dir が対象を決める（cwd=/tmp でも --dir=W の pair を解決）"
printf '%s' "$out" | grep '^dir' | grep -q "$(basename "$W")" && g=1 || g=0
chk "[ $g -eq 1 ]" "auto+--dir: 監視 dir も --dir(W) 側（cwd=/tmp を採用しない=session/監視の分離なし）"

# (2c) tmux外 + --dir=別ディレクトリ（session の @aipair-dir と不一致）→ 逆検証 die（poke X/watch Y を防ぐ）
rc=0; out="$( (cd "$W"; env -u TMUX AIPAIR_BIN="$FB/aipair" AIPAIR_RELAY_BIN="$W/full/aipair-relay" bash "$REPO/bin/aipair-relay-here" --print --dir /tmp/aipair-elsewhere) 2>&1 )" || rc=$?
printf '%s' "$out" | grep -q '不一致' && g=1 || g=0
chk "[ $rc -ne 0 ] && [ $g -eq 1 ]" "auto+--dir: --dir != session dir -> reverse-verify dies (分離を作らない)"

# (3) @aipair-dir を別 dir に → 逆検証で不一致 die（identity 破壊防止・hash 衝突対策）
tmux set-option -t aipair-fake-sess @aipair-dir "/tmp/aipair-mismatch-xyz" 2>/dev/null
rc=0; out="$( (cd "$W"; env -u TMUX AIPAIR_BIN="$FB/aipair" AIPAIR_RELAY_BIN="$W/full/aipair-relay" bash "$REPO/bin/aipair-relay-here" --print) 2>&1 )" || rc=$?
printf '%s' "$out" | grep -q '不一致' && g=1 || g=0
chk "[ $rc -ne 0 ] && [ $g -eq 1 ]" "auto: @aipair-dir != cwd -> reverse-verify dies (不一致)"

# (4) @aipair-dir 無し（旧形式）→ fail-closed
tmux set-option -u -t aipair-fake-sess @aipair-dir 2>/dev/null || true
rc=0; out="$( (cd "$W"; env -u TMUX AIPAIR_BIN="$FB/aipair" AIPAIR_RELAY_BIN="$W/full/aipair-relay" bash "$REPO/bin/aipair-relay-here" --print) 2>&1 )" || rc=$?
printf '%s' "$out" | grep -q '@aipair-dir が無い' && g=1 || g=0
chk "[ $rc -ne 0 ] && [ $g -eq 1 ]" "auto: legacy session (no @aipair-dir) -> fail-closed"
tmux kill-session -t aipair-fake-sess 2>/dev/null || true
# --- 点火の確認（2026-09-12 実障害: bridge の打ちかけ入力で launch 行が壊れ、relay が立たないのに rc=0）---
# 偽 relay: --help に応答（relay-here の load gate 用）。mode=banner_sleep はバナーを出して走り続ける /
# banner_exit はバナーを出して即終了 / silent_exit はバナーを出さずに即終了 / silent_sleep はバナーを出さずに走り続ける。
mk_relay() {
  cat > "$1" <<EOF
#!/usr/bin/env bash
case "\$1" in --help) exit 0 ;; esac
case "$2" in banner*) printf '┌─ aipair-relay ──────────────\n' ;; esac
case "$2" in banner_sleep|silent_sleep) exec sleep 30 ;; esac
exit 0
EOF
  chmod +x "$1"
}
# 偽ペア。bridge 検出は「自ペイン以外の最初のシェルペイン」に落ちるので pane 一覧の先頭が bridge になる。
# default-shell が fish/nu でもガードに掛からないよう bash を明示する。tmux は必ず PATH のシム（私設 socket）。
mkses() {
  tmux kill-session -t "$1" 2>/dev/null || true
  tmux new-session -d -s "$1" -c "$W" bash 2>/dev/null
  tmux set-option -t "$1" @aipair-dir "$W" 2>/dev/null
  tmux split-window -t "$1" -c "$W" bash 2>/dev/null
}
bridge_of() { tmux list-panes -t "$1" -F '#{pane_id}' | head -1; }
ignite() {   # $1=session $2=relay bin、以降は env 追加（KEY=VAL）
  local s=$1 relay=$2; shift 2
  (cd "$W" || exit 1; env -u TMUX "$@" AIPAIR_RELAY_BIN="$relay" bash "$REPO/bin/aipair-relay-here" --session "$s") 2>&1
}

mk_relay "$W/relay_ok" banner_sleep
mk_relay "$W/relay_silent" silent_exit
mk_relay "$W/relay_diesfast" banner_exit
mk_relay "$W/relay_silent_runs" silent_sleep

S=aipair-ig1; mkses "$S"
rc=0; out="$(ignite "$S" "$W/relay_ok")" || rc=$?
printf '%s' "$out" | grep -q '起動を確認' && g=1 || g=0
chk "[ $rc -eq 0 ] && [ $g -eq 1 ]" "ignite: banner appeared -> exit 0 + confirmation (rc=$rc)"
tmux kill-session -t "$S" 2>/dev/null || true

# 打ちかけの入力が残っていても点火できる（C-c で行を破棄する＝今回の実障害の回帰）
S=aipair-ig2; mkses "$S"; B="$(bridge_of "$S")"
tmux send-keys -t "$B" -l 'rbo-p'
rc=0; out="$(ignite "$S" "$W/relay_ok")" || rc=$?
# rc だけでは修正前コード（送るだけで 0 を返す）でも通ってしまう → 起動の確認まで要求する
printf '%s' "$out" | grep -q '起動を確認' && g=1 || g=0
chk "[ $rc -eq 0 ] && [ $g -eq 1 ]" "ignite: half-typed input in the bridge -> still ignites, start CONFIRMED (rc=$rc)"
tmux kill-session -t "$S" 2>/dev/null || true

# copy-mode のままでも点火できる（解除してから送る）
S=aipair-ig3; mkses "$S"; B="$(bridge_of "$S")"
tmux copy-mode -t "$B" 2>/dev/null
rc=0; out="$(ignite "$S" "$W/relay_ok")" || rc=$?
printf '%s' "$out" | grep -q '起動を確認' && g=1 || g=0
chk "[ $rc -eq 0 ] && [ $g -eq 1 ]" "ignite: copy-mode is cancelled -> still ignites, start CONFIRMED (rc=$rc)"
tmux kill-session -t "$S" 2>/dev/null || true

# バナーが出ない（launch が壊れた / relay が即死）→ 非ゼロ＋bridge 末尾
S=aipair-ig4; mkses "$S"
rc=0; out="$(ignite "$S" "$W/relay_silent" AIPAIR_IGNITE_TIMEOUT=2)" || rc=$?
printf '%s' "$out" | grep -q '起動を確認できません' && g=1 || g=0
chk "[ $rc -ne 0 ] && [ $g -eq 1 ]" "ignite: no banner -> non-zero with the bridge tail (rc=$rc)"
tmux kill-session -t "$S" 2>/dev/null || true

# 古いバナーが画面に残っているだけでは成功にしない（存在判定ではなく件数比較）
S=aipair-ig5; mkses "$S"; B="$(bridge_of "$S")"
tmux send-keys -t "$B" -l "printf '┌─ aipair-relay ─\\n'"; tmux send-keys -t "$B" Enter
sleep 0.5
rc=0; out="$(ignite "$S" "$W/relay_silent" AIPAIR_IGNITE_TIMEOUT=2)" || rc=$?
chk "[ $rc -ne 0 ]" "ignite: a STALE banner alone is not success (count, not presence) (rc=$rc)"
tmux kill-session -t "$S" 2>/dev/null || true

# バナーを出した直後に終了 → 「起動したが即終了」で非ゼロ
S=aipair-ig6; mkses "$S"
rc=0; out="$(ignite "$S" "$W/relay_diesfast" AIPAIR_IGNITE_TIMEOUT=4)" || rc=$?
printf '%s' "$out" | grep -q '既に終了' && g=1 || g=0
chk "[ $rc -ne 0 ] && [ $g -eq 1 ]" "ignite: banner then immediate exit -> non-zero (rc=$rc)"
tmux kill-session -t "$S" 2>/dev/null || true

# 送信直前に busy 化 → launch を送らずに中止（TOCTOU。シムが pane_current_command の答えを差し替える）
S=aipair-ig7; mkses "$S"
printf 'bash\npython3\n' > "$W/answers7"      # 掃除前=シェル → 送信直前=relay 走行中
: > "$W/tmuxlog"
rc=0; out="$(ignite "$S" "$W/relay_ok" AIPAIR_TEST_CMD_ANSWERS="$W/answers7" AIPAIR_TEST_TMUX_LOG="$W/tmuxlog")" || rc=$?
printf '%s' "$out" | grep -q '送信直前に busy' && g=1 || g=0
grep -F 'send-keys' "$W/tmuxlog" 2>/dev/null | grep -qF -- '--adopt' && sent=1 || sent=0
chk "[ $rc -ne 0 ] && [ $g -eq 1 ] && [ $sent -eq 0 ]" "ignite: busy right before sending -> aborts WITHOUT sending launch (rc=$rc sent=$sent)"
tmux kill-session -t "$S" 2>/dev/null || true

# AIPAIR_IGNITE_TIMEOUT の不正値・0 → 送る前に死ぬ（無限待ち/算術エラーにしない）
S=aipair-ig8; mkses "$S"
for bad in abc 0; do
  : > "$W/tmuxlog"
  rc=0; out="$(ignite "$S" "$W/relay_ok" AIPAIR_IGNITE_TIMEOUT="$bad" AIPAIR_TEST_TMUX_LOG="$W/tmuxlog")" || rc=$?
  printf '%s' "$out" | grep -q 'AIPAIR_IGNITE_TIMEOUT' && g=1 || g=0
  grep -F 'send-keys' "$W/tmuxlog" 2>/dev/null | grep -qF -- '--adopt' && sent=1 || sent=0
  chk "[ $rc -ne 0 ] && [ $g -eq 1 ] && [ $sent -eq 0 ]" "ignite: AIPAIR_IGNITE_TIMEOUT=$bad -> dies before sending (rc=$rc)"
done
tmux kill-session -t "$S" 2>/dev/null || true

# ログインシェル（-bash）の bridge を busy と誤判定しない（シェル判定の共通化）
S=aipair-ig9; mkses "$S"
printf -- '-bash\n-bash\n' > "$W/answers9"
rc=0; out="$(ignite "$S" "$W/relay_ok" AIPAIR_TEST_CMD_ANSWERS="$W/answers9")" || rc=$?
chk "[ $rc -eq 0 ]" "ignite: a login shell (-bash) bridge counts as idle, not busy (rc=$rc)"
tmux kill-session -t "$S" 2>/dev/null || true

# copy-mode 状態の取得失敗を「copy-mode でない」と扱わない（実は copy-mode なのに送ると無言の空振り）
S=aipair-ig10; mkses "$S"
: > "$W/tmuxlog"
rc=0; out="$(ignite "$S" "$W/relay_ok" AIPAIR_TEST_FAIL_FORMAT='#{pane_in_mode}' AIPAIR_TEST_TMUX_LOG="$W/tmuxlog")" || rc=$?
printf '%s' "$out" | grep -q 'copy-mode 状態を取得できません' && g=1 || g=0
grep -F 'send-keys' "$W/tmuxlog" 2>/dev/null | grep -qF -- '--adopt' && sent=1 || sent=0
chk "[ $rc -ne 0 ] && [ $g -eq 1 ] && [ $sent -eq 0 ]" "ignite: pane_in_mode query FAILS -> abort without sending (rc=$rc sent=$sent)"
tmux kill-session -t "$S" 2>/dev/null || true

# 前景コマンドの取得失敗も「busy か判断できない」として送らずに中止
S=aipair-ig11; mkses "$S"
: > "$W/tmuxlog"
rc=0; out="$(ignite "$S" "$W/relay_ok" AIPAIR_TEST_FAIL_FORMAT='#{pane_current_command}' AIPAIR_TEST_TMUX_LOG="$W/tmuxlog")" || rc=$?
printf '%s' "$out" | grep -q '前景コマンドを取得できません' && g=1 || g=0
grep -F 'send-keys' "$W/tmuxlog" 2>/dev/null | grep -qF -- '--adopt' && sent=1 || sent=0
chk "[ $rc -ne 0 ] && [ $g -eq 1 ] && [ $sent -eq 0 ]" "ignite: pane_current_command query FAILS -> abort without sending (rc=$rc sent=$sent)"
tmux kill-session -t "$S" 2>/dev/null || true

# 起動後の取得失敗を「既に終了」と誤報しない（原因の取り違えで調査が的外れになる）
S=aipair-ig12; mkses "$S"
printf 'bash\nbash\n__FAIL__\n' > "$W/answers12"   # 掃除前・送信直前は成功 → 起動後の取得だけ失敗
rc=0; out="$(ignite "$S" "$W/relay_ok" AIPAIR_TEST_CMD_ANSWERS="$W/answers12")" || rc=$?
printf '%s' "$out" | grep -q '起動状態を確認できない' && g=1 || g=0
printf '%s' "$out" | grep -q '既に終了' && bad=1 || bad=0
chk "[ $rc -ne 0 ] && [ $g -eq 1 ] && [ $bad -eq 0 ]" "ignite: post-start query failure is diagnosed as such, not '既に終了' (rc=$rc)"
tmux kill-session -t "$S" 2>/dev/null || true

# --- bridge の peer-log（普通の `aipair` の見るだけの画面）は止めて relay に替える ---------------------
# pane_current_command は peer-log も relay も python3。前景のコマンド行で peer-log と確かめた時だけ止める。
# 偽の peer-log は名前が peer-log の python3 の台本（ps の args が「python3 …/peer-log …」になる）。
mkdir -p "$W/pl"
cat > "$W/pl/peer-log" <<'EOF'
#!/usr/bin/env python3
# mode: stubborn = SIGINT を無視（シェルに戻らない） / banner_on_stop = 止まる時にバナーの文字を出す
import os, signal, sys, time
mode = os.environ.get("FAKE_PEERLOG_MODE", "")
if mode == "stubborn":
    signal.signal(signal.SIGINT, signal.SIG_IGN)
print("● watching (fake peer-log)", flush=True)
try:
    while True:
        time.sleep(0.2)
except KeyboardInterrupt:
    if mode == "banner_on_stop":
        print("┌─ aipair-relay (quoted in a transcript)", flush=True)
EOF
chmod +x "$W/pl/peer-log"
# relay に見立てた python3（名前が peer-log でない）。止めてはいけない
cat > "$W/pl/aipair-relay" <<'EOF'
#!/usr/bin/env python3
import time
while True:
    time.sleep(0.2)
EOF
chmod +x "$W/pl/aipair-relay"
sq_t() { local s=$1; s=${s//\'/\'\\\'\'}; printf "'%s'" "$s"; }   # ペインに打つ語を単一引用符で包む
run_in_bridge() {   # $1=session $2=コマンド行。前景が python3 になるまで待つ
  local b; b="$(bridge_of "$1")"
  tmux send-keys -t "$b" -l "$2"; tmux send-keys -t "$b" Enter
  for _ in $(seq 1 50); do
    [ "$(tmux display-message -p -t "$b" '#{pane_current_command}')" = python3 ] && return 0
    sleep 0.1
  done
  return 1
}
fg_cmd() { tmux display-message -p -t "$(bridge_of "$1")" '#{pane_current_command}'; }

# 本物の peer-log（aipair が bridge に打つのと同じ形）→ 止めて relay に替え、起動を確認して 0
S=aipair-pl1; mkses "$S"
run_in_bridge "$S" "clear; env AI_SELF=bridge $(sq_t "$REPO/bin/peer-log") both --watch --last 15 --dir $(sq_t "$W")"
rc=0; out="$(ignite "$S" "$W/relay_ok")" || rc=$?
printf '%s' "$out" | grep -q '起動を確認' && g=1 || g=0
printf '%s' "$out" | grep -q 'peer-log（見るだけの画面）は止めて' && m=1 || m=0
tmux capture-pane -p -S - -t "$(bridge_of "$S")" | grep -q 'stopped' && st=1 || st=0
chk "[ $rc -eq 0 ] && [ $g -eq 1 ] && [ $m -eq 1 ] && [ $st -eq 1 ]" "peer-log: the real peer-log in the bridge is stopped and replaced by the relay, start CONFIRMED (rc=$rc)"
tmux kill-session -t "$S" 2>/dev/null || true

# --print は peer-log を替えると言うだけで、何も送らない（peer-log は動いたまま）
S=aipair-pl2; mkses "$S"
run_in_bridge "$S" "$(sq_t "$W/pl/peer-log") both --watch"
: > "$W/tmuxlog"
rc=0; out="$( (cd "$W" || exit 1; env -u TMUX AIPAIR_TEST_TMUX_LOG="$W/tmuxlog" AIPAIR_RELAY_BIN="$W/relay_ok" bash "$REPO/bin/aipair-relay-here" --print --session "$S") 2>&1)" || rc=$?
printf '%s' "$out" | grep -q 'peer-log を止めて relay に替える' && g=1 || g=0
grep -qF 'send-keys' "$W/tmuxlog" && sent=1 || sent=0
chk "[ $rc -eq 0 ] && [ $g -eq 1 ] && [ $sent -eq 0 ] && [ \"\$(fg_cmd $S)\" = python3 ]" "peer-log: --print says it would replace peer-log and sends nothing (rc=$rc sent=$sent)"
tmux kill-session -t "$S" 2>/dev/null || true

# peer-log でない python3（relay など）は止めない: busy で exit 2、キーは一つも送らない
S=aipair-pl3; mkses "$S"
run_in_bridge "$S" "$(sq_t "$W/pl/aipair-relay") --adopt"
: > "$W/tmuxlog"
rc=0; out="$(ignite "$S" "$W/relay_ok" AIPAIR_TEST_TMUX_LOG="$W/tmuxlog")" || rc=$?
printf '%s' "$out" | grep -q 'busy' && g=1 || g=0
grep -qF 'send-keys' "$W/tmuxlog" && sent=1 || sent=0
chk "[ $rc -eq 2 ] && [ $g -eq 1 ] && [ $sent -eq 0 ] && [ \"\$(fg_cmd $S)\" = python3 ]" "peer-log: another python3 in the bridge (a relay) is refused as busy, nothing sent, still running (rc=$rc sent=$sent)"
tmux kill-session -t "$S" 2>/dev/null || true

# SIGINT で止まらない peer-log → シェルに戻るのを待ってから中止。launch は送らない
S=aipair-pl4; mkses "$S"
run_in_bridge "$S" "FAKE_PEERLOG_MODE=stubborn $(sq_t "$W/pl/peer-log") both --watch"
: > "$W/tmuxlog"
rc=0; out="$(ignite "$S" "$W/relay_ok" AIPAIR_TEST_TMUX_LOG="$W/tmuxlog")" || rc=$?
printf '%s' "$out" | grep -q 'シェルに戻りません' && g=1 || g=0
grep -F 'send-keys' "$W/tmuxlog" 2>/dev/null | grep -qF -- '--adopt' && sent=1 || sent=0
chk "[ $rc -ne 0 ] && [ $g -eq 1 ] && [ $sent -eq 0 ]" "peer-log: a peer-log that does not stop on SIGINT -> abort WITHOUT sending launch (rc=$rc sent=$sent)"
tmux kill-session -t "$S" 2>/dev/null || true

# 止まる時の peer-log の出力にバナーの文字があっても、それを relay の起動と数えない（止まった後で数え直す）。
# relay はバナーを出さずに走り続ける形にする（数え違えると、起動していない relay を成功と言ってしまう）
S=aipair-pl5; mkses "$S"
run_in_bridge "$S" "FAKE_PEERLOG_MODE=banner_on_stop $(sq_t "$W/pl/peer-log") both --watch"
rc=0; out="$(ignite "$S" "$W/relay_silent_runs" AIPAIR_IGNITE_TIMEOUT=2)" || rc=$?
printf '%s' "$out" | grep -q '起動を確認できません' && g=1 || g=0
chk "[ $rc -ne 0 ] && [ $g -eq 1 ]" "peer-log: a banner string printed by the stopping peer-log is not taken as the relay's start (rc=$rc)"
tmux kill-session -t "$S" 2>/dev/null || true

# SIGINT は確かめた peer-log の pid にだけ送る（ペインへの C-c のように前景全体へは送らない）。peer-log の後ろに、
# SIGINT を受けると印を残すプロセスをつなぐ。peer-log が止まれば EOF で静かに終わるので、印が無ければ正しい
cat > "$W/pl/reader" <<'EOF'
#!/usr/bin/env python3
import pathlib, signal, sys
def hit(*_):
    pathlib.Path(sys.argv[1]).write_text("interrupted")
    sys.exit(1)
signal.signal(signal.SIGINT, hit)
for _ in sys.stdin:
    pass
EOF
chmod +x "$W/pl/reader"; rm -f "$W/intr"
S=aipair-pl6; mkses "$S"
run_in_bridge "$S" "$(sq_t "$W/pl/peer-log") both --watch | $(sq_t "$W/pl/reader") $(sq_t "$W/intr")"
rc=0; out="$(ignite "$S" "$W/relay_ok")" || rc=$?
printf '%s' "$out" | grep -q '起動を確認' && g=1 || g=0
chk "[ $rc -eq 0 ] && [ $g -eq 1 ] && [ ! -e $W/intr ]" "peer-log: SIGINT goes to the verified peer-log pid only, not the rest of the foreground (rc=$rc)"
tmux kill-session -t "$S" 2>/dev/null || true

# --- 同じ bridge への点火は 1 本ずつ（ロック）。Codex レビュー 2026-12-06 の再現: 確かめた後・送る前に止まって
# いる 1 本目の間に 2 本目が relay を起こし、1 本目が再開してその relay に C-c を送っていた -----------------
lock_of() {   # $1=session → その bridge のロックの道
  local b sock; b="$(bridge_of "$1")"; sock="$(tmux display-message -p -t "$b" '#{socket_path}')"
  printf '%s/aipair-relay-here-%s/%s.flock' "${TMPDIR:-/tmp}" "$(id -u)" "$(printf '%s|%s' "$sock" "$b" | cksum | awk '{print $1}')"
}
lock_free() {   # $1=ロックのファイル → 今だれも flock を持っていなければ真
  python3 -c 'import fcntl, sys
f = open(sys.argv[1], "a")
try:
    fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
except OSError:
    sys.exit(1)' "$1"
}

# 2 本が重なる: 1 本目をロックの中（最初の capture-pane）で止めておき、2 本目を打つ → 2 本目は何も送らずに中止。
# 1 本目を放すと relay を起こし、その relay は止められていない
S=aipair-lk1; mkses "$S"
run_in_bridge "$S" "$(sq_t "$W/pl/peer-log") both --watch"
rm -rf "$W/pause"; mkdir -p "$W/pause"; : > "$W/tmuxlogB"
ignite "$S" "$W/relay_ok" AIPAIR_TEST_PAUSE_DIR="$W/pause" > "$W/outA" 2>&1 &
pidA=$!
for _ in $(seq 1 100); do [ -e "$W/pause/ready" ] && break; sleep 0.05; done
rcB=0; outB="$(ignite "$S" "$W/relay_ok" AIPAIR_TEST_TMUX_LOG="$W/tmuxlogB")" || rcB=$?
printf '%s' "$outB" | grep -q '別の aipair-relay-here' && gB=1 || gB=0
grep -qF 'send-keys' "$W/tmuxlogB" && sentB=1 || sentB=0
: > "$W/pause/release"
rcA=0; wait "$pidA" || rcA=$?
grep -q '起動を確認' "$W/outA" && gA=1 || gA=0
chk "[ -e $W/pause/ready ] && [ $rcB -eq 2 ] && [ $gB -eq 1 ] && [ $sentB -eq 0 ]" "lock: a second relay-here while the first is igniting -> aborts, sends nothing (rc=$rcB sent=$sentB)"
chk "[ $rcA -eq 0 ] && [ $gA -eq 1 ] && [ \"\$(fg_cmd $S)\" = sleep ]" "lock: the first one then ignites and its relay keeps running (rc=$rcA)"
chk "lock_free \"\$(lock_of $S)\"" "lock: released after the run"
tmux kill-session -t "$S" 2>/dev/null || true

# ロックを生きたプロセスが持っている → 何も送らずに中止し、ロックには触らない。持ち主が終われば（SIGKILL でも）
# OS が外すので、ファイルに古い pid が残っていても点火できる（古いロックの回収は無い＝回収どうしの競合も無い）
S=aipair-lk2; mkses "$S"; L="$(lock_of "$S")"; mkdir -p "$(dirname "$L")"
python3 -c 'import fcntl, sys, time
f = open(sys.argv[1], "a")
fcntl.flock(f, fcntl.LOCK_EX)
f.truncate(0); f.write("424242\n"); f.flush()
open(sys.argv[2], "w").close()
time.sleep(30)' "$L" "$W/held" &
holder=$!
for _ in $(seq 1 100); do [ -e "$W/held" ] && break; sleep 0.05; done
: > "$W/tmuxlog"
rc=0; out="$(ignite "$S" "$W/relay_ok" AIPAIR_TEST_TMUX_LOG="$W/tmuxlog")" || rc=$?
printf '%s' "$out" | grep -q '別の aipair-relay-here（pid 424242）' && g=1 || g=0
grep -qF 'send-keys' "$W/tmuxlog" && sent=1 || sent=0
chk "[ $rc -eq 2 ] && [ $g -eq 1 ] && [ $sent -eq 0 ] && [ \"\$(cat $L)\" = 424242 ]" "lock: held by a live process -> aborts, sends nothing, leaves the lock alone (rc=$rc sent=$sent)"
kill -9 "$holder" 2>/dev/null; wait "$holder" 2>/dev/null
rc=0; out="$(ignite "$S" "$W/relay_ok")" || rc=$?
printf '%s' "$out" | grep -q '起動を確認' && g=1 || g=0
chk "[ $rc -eq 0 ] && [ $g -eq 1 ] && lock_free $L" "lock: its holder was SIGKILLed (a stale pid in the file) -> ignites, lock free afterwards (rc=$rc)"
case "$L" in "$W"/tmp/aipair-relay-here-*) inw=1 ;; *) inw=0 ;; esac
chk "[ $inw -eq 1 ]" "lock: the test's lock files are under its own temp dir, not the real /tmp ($L)"
tmux kill-session -t "$S" 2>/dev/null || true

# --start-side（Codex 先攻・役割交換ではない）: env の展開・CLI 優先（= 形も）・不正値は launch 行を組む前に止める
S=aipair-ss; mkses "$S"
hereprint() { (cd "$W" || exit 1; env -u TMUX "$@" AIPAIR_RELAY_BIN="$W/relay_ok" bash "$REPO/bin/aipair-relay-here" --print --session "$S") 2>&1; }
out="$(hereprint AIPAIR_START_SIDE=codex)" || true
printf '%s' "$out" | grep '^launch' | grep -qF "'--start-side' 'codex'" && a=1 || a=0
printf '%s' "$out" | grep '^launch' | grep -qF "'AIPAIR_START_SIDE=codex'" && b=1 || b=0
chk "[ $a -eq 1 ] && [ $b -eq 1 ]" "start-side: AIPAIR_START_SIDE=codex → launch has --start-side codex + the pinned env"
out="$( (cd "$W" || exit 1; env -u TMUX AIPAIR_START_SIDE=claude AIPAIR_RELAY_BIN="$W/relay_ok" bash "$REPO/bin/aipair-relay-here" --print --session "$S" --start-side=codex) 2>&1 )" || true
printf '%s' "$out" | grep '^launch' | grep -qF "'--start-side=codex'" && a=1 || a=0
printf '%s' "$out" | grep '^launch' | grep -qF "'--start-side' 'claude'" && b=1 || b=0
chk "[ $a -eq 1 ] && [ $b -eq 0 ]" "start-side: explicit --start-side=codex wins over AIPAIR_START_SIDE=claude (no env-derived flag)"
rc=0; out="$(hereprint AIPAIR_START_SIDE=typo)" || rc=$?
printf '%s' "$out" | grep -q '^launch' && l=1 || l=0
chk "[ $rc -ne 0 ] && [ $l -eq 0 ]" "start-side: AIPAIR_START_SIDE=typo → non-zero before building the launch line (rc=$rc)"
rc=0; out="$( (cd "$W" || exit 1; env -u TMUX -u AIPAIR_START_SIDE AIPAIR_RELAY_BIN="$W/relay_ok" bash "$REPO/bin/aipair-relay-here" --print --session "$S" --start-side) 2>&1 )" || rc=$?
printf '%s' "$out" | grep -q '^launch' && l=1 || l=0
chk "[ $rc -ne 0 ] && [ $l -eq 0 ]" "start-side: explicit --start-side with no value → non-zero before the launch line (rc=$rc)"
# 明示 --start-side は《全出現》を検証する。最後の値だけを見ると --print は通るのに、relay の argparse は出現ごとに
# 検査するので bridge で即死する（Codex レビュー 2026-09-14）。食い違う重複も bin/aipair と同じく拒否。
hereflags() { (cd "$W" || exit 1; env -u TMUX -u AIPAIR_START_SIDE AIPAIR_RELAY_BIN="$W/relay_ok" bash "$REPO/bin/aipair-relay-here" --print --session "$S" "$@") 2>&1; }
for bad in "--start-side=typo --start-side=codex" "--start-side --start-side=codex" "--start-side codex --start-side=claude"; do
  read -ra _f <<< "$bad"
  rc=0; out="$(hereflags "${_f[@]}")" || rc=$?
  printf '%s' "$out" | grep -q '^launch' && l=1 || l=0
  chk "[ $rc -ne 0 ] && [ $l -eq 0 ]" "start-side: '$bad' → non-zero before the launch line (rc=$rc)"
done
# 同じ値の重複は可。launch 行の relay 引数を《実物の relay の argparse》に通し、--print が通す形は relay も受理することを確認
out="$(hereflags --start-side codex --start-side=codex)" || true
ln="$(printf '%s\n' "$out" | grep '^launch' | sed 's/^launch  *: //')"
g=0
if [ -n "$ln" ]; then
  eval "set -- $ln"
  while [ $# -gt 0 ] && [ "$1" != "$W/relay_ok" ]; do shift; done
  [ $# -gt 0 ] && shift
  python3 -c 'import sys; sys.path.insert(0, sys.argv[1]); from aipairlib.cli import build_parser
a = build_parser().parse_args(sys.argv[2:]); sys.exit(0 if a.start_side == "codex" else 1)' "$REPO/bin" "$@" >/dev/null 2>&1 && g=1
fi
chk "[ $g -eq 1 ]" "start-side: the same value twice → launch line, and the real relay parser accepts its args (start_side=codex)"
out="$( (cd "$W" || exit 1; env -u TMUX -u AIPAIR_START_SIDE AIPAIR_RELAY_BIN="$W/relay_ok" bash "$REPO/bin/aipair-relay-here" --print --session "$S") 2>&1 )" || true
printf '%s' "$out" | grep '^launch' | grep -qF "'AIPAIR_START_SIDE='" && a=1 || a=0
printf '%s' "$out" | grep '^launch' | grep -qF -- "--start-side" && b=1 || b=0
chk "[ $a -eq 1 ] && [ $b -eq 0 ]" "start-side: unset → pinned empty and no --start-side flag"
tmux kill-session -t "$S" 2>/dev/null || true

echo; echo "$n checks, $([ $fail = 0 ] && echo ALL PASSED || echo SOME FAILED)"
exit $fail
