"""aipair state machine — relay メインループの状態要素（D3 relay 分割 / P2-1）。

P2-1 は relay の巨大な状態機械を《state 単位》へ分割し、relay.py を arg 解析・依存構築・
起動・exit に寄せる。その最初の住人がこの `ResponseGate`：poke（依頼配達）の nonce ライフ
サイクルと「完了検知 → その poke への応答か？」の帰属ゲート（P1-2/P1-3）を所有する。

従来これは main() 内の nested closure（`response_done` / `poke_noshow`＋`probe*`/`last_rejected`
の nonlocal）で、tmux/ループ状態に埋もれ**単体テスト不能**だった。SchemaGuard（schema_guard.py）
と同じ設計でクラス化する：状態を《このオブジェクトが所有》し、実ログを読む純関数
（find_poke_ts / codex_response_complete / claude_response_attributed）と出力フック（dim/warn）を
注入で受け取り、tmux/画面には一切依存しない。これで tests/relay-parsers.py が
「キュー投入で先行ターンを誤帰属しない」「turn_id 欠落で fail-closed（自律判定に使わない）」
「nonce 未着は no-show 期限で停止」を直接被覆できる。

設計方針は spec と同じく **「判定できない場合は止まる（fail-closed）」**：帰属を turn_id / 応答
チェーンで確定できない完了は《採用せず reject（待機）》し、位置フォールバックには絶対に頼らない。

入力（コンストラクタ）:
  tracked                  {"claude": path|None, "codex": path|None}（relay と共有する可変 dict）
  find_poke_ts(agent, path, nonce) -> ts|None            nonce（user アイテム）の出現 ts
  codex_response_complete(path, nonce) -> (anchor, comp)  turn_id ペアリング（fail-closed）
  claude_response_attributed(path, nonce) -> bool         parentUuid チェーン帰属
  dim(msg) / warn(msg, bell=False)                        出力フック（relay 側の配色・ベル）
  clock                    時刻ソース（既定 time.time、テストは fake clock を注入）

出力: response_done() は「採用してよい完了 ts」または None（未確定→待機）。noshow() は
「未配達を確定して停止すべきか」を bool で返す（True の直前に warn 済み）。
"""
import os
import hashlib
import subprocess
import time

from . import peerlog
from .logs import c, log, dim
from .tmuxlib import tmux, set_pane_title
from .loglib import claude_done_ts, codex_done_ts, turn_texts
from .log_lock import (lock_claude, lock_codex, refresh_claude_lock, refresh_codex_lock,
                       claude_matches_pane)
from .dialoglib import (detect_plan_dialog, detect_question_dialog, scrape_questions,
                        send_plan_feedback, send_question_answer, PLAN_QUESTION, DIALOG_PASTE_LIMIT)
from .deliverylib import press, poke
from .gate import gate_or_message
from .corelib import hit_stop, oneline
from .review_protocol import (plan_poke_codex, question_poke_codex, question_fill_poke, autopilot_plan_extra,
                              autopilot_question_extra, autopilot_stall_poke_codex,
                              autopilot_no_progress_poke_claude, REVIEW_OK_POKE_CLAUDE, REVIEW_HR_POKE_CLAUDE,
                              with_claude_note)
from . import autopilot_flow
from .plan_flow import decide_plan_action
from .question_flow import decide_question_action, handle_question_answer, decide_question_relay
from .endless_flow import (decide_endless_terminal, resolve_task_identity, advance_no_progress,  # noqa: F401
                           canonical_task_key,
                           human_required_banner_lines, no_progress_banner_lines,
                           handle_endless_response, UNRESOLVED)
from . import tasklist

# endless BLOCKED/HUMAN_REQUIRED（メンテナーの決定 2026-08-24 / 設計メモ）: max-rounds(3) と
# 区別する固有 exit code。同じ 8 でも 2 つの内部理由を reason 文字列で区別する（Phase 2/4 が設定）:
#   HUMAN_REQUIRED   = 実行可能な [ ] が尽き、人間対応の [!] のみ残存（task-list 分類==BLOCKED）
#   BLOCKED (no-progress) = 同一タスクが snapshot 不変のまま 3 回連続再選択（relay 内部検出）
EXIT_BLOCKED = 8
BLOCKED_HR_REASON = "人間対応待ち（HUMAN_REQUIRED）"
BLOCKED_NOPROGRESS_REASON = "進捗なし（BLOCKED / no-progress）"
QUESTION_HR_REASON = "質問に人間判断が必要（HUMAN_REQUIRED）"    # P1-2: AskUserQuestion 経路の exit 8
QUESTION_OVERSIZE_REASON = "質問が自動中継上限超過（HUMAN_REQUIRED）"    # P1-3: truncate せず停止
# 通常のレビュー往復の停止理由（2026-09-24 実案件の障害: 「ユーザー判断待ち」↔「未修正」の空回り）
REVIEW_HR_REASON = "レビューの残りが人間判断（HUMAN_REQUIRED）"
REVIEW_STALL_REASON = "レビュー往復が停滞（進捗なし）"


def write_question_file(blocks):
    """autopilot: 自動中継上限を超える質問の全文を書き出し、そのパスを返す（Codex が読む）。
    失敗は None（呼び出し側は本文をそのまま渡す — truncate はしない）。"""
    # 質問文は秘密を含みうる → ディレクトリ 0700・ファイル 0600（umask に依らず）で作り、回答後に削除する
    # （discard_question_file。Codex レビュー 2026-09-25 P2）。
    base = os.path.join(os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache"), "aipair", "questions")
    try:
        os.makedirs(base, mode=0o700, exist_ok=True)
        os.chmod(base, 0o700)
        path = os.path.join(base, "q-%d-%d.md" % (os.getpid(), int(time.time() * 1000)))
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write("".join("◆%d問目:\n%s\n\n" % (i, b) for i, b in enumerate(blocks, 1)))
        return path
    except OSError:
        return None


def discard_question_file(path):
    """write_question_file の書き出しを消す（無い・消せないは無視）。常に None を返す（呼び出し側の変数を空に）。"""
    if path:
        try:
            os.remove(path)
        except OSError:
            pass
    return None


def force_pass_banner_lines(text, rounds):
    return [(None, ""),
            ("warn", "│ ◆ autopilot: レビューの膠着が解けないため relay が合格として扱いました"
                     f"（{rounds} 往復）"),
            ("warn", "│   残課題（Codex の最後の指摘）: " + oneline(text)[:400])]


def repo_fingerprint(cwd):
    """repo の状態の指紋（HEAD・変更/未追跡ファイルの一覧・差分本文・未追跡ファイルの大きさと時刻）。
    git 管理外・git が失敗した時は None（＝停滞検出を働かせない。推測で止めない）。"""
    def git(*args):
        return subprocess.run(["git", "-C", cwd] + list(args), capture_output=True, timeout=30)
    try:
        head = git("rev-parse", "HEAD")
        status = git("status", "--porcelain=v1", "-uall", "-z")
        diff = git("diff", "HEAD", "--binary")
        untracked = git("ls-files", "-o", "--exclude-standard", "-z")
    except (OSError, subprocess.SubprocessError):
        return None
    if any(r.returncode != 0 for r in (head, status, diff, untracked)):
        return None
    h = hashlib.sha1(head.stdout + b"\0" + status.stdout + b"\0" + diff.stdout)
    for name in untracked.stdout.split(b"\0"):
        if name:
            try:
                st = os.stat(os.path.join(cwd, os.fsdecode(name)))
                h.update(name + b"%d:%d" % (st.st_size, st.st_mtime_ns))
            except OSError:
                h.update(name + b"?")
    return h.hexdigest()


# git 管理外で autopilot の停滞検出に使う作業ツリーの指紋（走査の上限・除外ディレクトリ）
DIR_FP_LIMIT = 20000
DIR_FP_SKIP = {".git", "node_modules", "__pycache__", ".venv", "venv", ".next", "dist", "build"}


def dir_fingerprint(cwd, limit=DIR_FP_LIMIT):
    """git 管理外の作業ツリーの指紋（各ファイルの相対パス・大きさ・更新時刻）。autopilot 専用の代替 —
    git が無いと repo_fingerprint が None になり停滞の段が働かず、上限なしの autopilot が同じレビューを
    無期限に繰り返せるため（Codex レビュー 2026-09-25 P1）。走査は上限 limit 件（超過分は数えない）。
    読めない時は None。"""
    h = hashlib.sha1()
    n = 0
    try:
        for root, dirs, files in os.walk(cwd):
            dirs[:] = sorted(d for d in dirs if d not in DIR_FP_SKIP)
            for name in sorted(files):
                p = os.path.join(root, name)
                try:
                    st = os.stat(p)
                except OSError:
                    continue
                h.update(os.fsencode(os.path.relpath(p, cwd)) + b"%d:%d\0" % (st.st_size, st.st_mtime_ns))
                n += 1
                if n > limit:
                    return None      # 部分的な指紋は使わない（未走査のファイルだけが変わる進捗を見逃すため）
    except OSError:
        return None
    return h.hexdigest()


# 指紋が取れない（git 管理外かつ大きすぎる・読めない）時の autopilot の代替: どのレビューも「進捗不明」として数え、
# 収束の段は通常の NO_FP_FACTOR 倍の往復でだけ始める（進捗を見分けられない代わりに猶予を長く取る）。
NO_FINGERPRINT = "NO_FINGERPRINT"
NO_FP_FACTOR = 3


def progress_fingerprint(cwd, autopilot=False):
    """停滞検出に使う指紋。通常は repo_fingerprint（git 管理外なら None＝検出しない）。autopilot だけは
    git 管理外でも dir_fingerprint で代替し、収束の段を必ず働かせる。"""
    fp = repo_fingerprint(cwd)
    if fp is None and autopilot:
        fp = dir_fingerprint(cwd) or NO_FINGERPRINT
    return fp


def advance_stall(prev, fp):
    """合格が出なかったレビュー 1 回ごとの停滞ストリーク（純関数）。prev=(指紋, 回数) or None。
    指紋が前回と同じなら +1、変われば 0 から数え直す。指紋が取れない（None）なら数えない。"""
    if fp is None:
        return None
    if prev and prev[0] == fp:
        return (fp, prev[1] + 1)
    return (fp, 0)


def review_hr_banner_lines(who, text, rounds, exit_code):
    return [(None, ""),
            ("warn", "│ ■ 自動処理を停止しました"),
            ("warn", f"│   理由: {who} が『残りは人間の判断事項』と宣言（HUMAN_REQUIRED・exit {exit_code}・{rounds} 往復）"),
            ("warn", "│   " + oneline(text)[:300]),
            ("warn", "│   判断を伝えてから relay を再点火してください（aipair-relay-here）。")]


def review_stall_banner_lines(streak, rounds, exit_code):
    return [(None, ""),
            ("warn", "│ ■ 自動処理を停止しました"),
            ("warn", f"│   理由: 合格が出ないまま repo（HEAD と作業ツリー）が {streak} 往復続けて変わっていません"
                     f"（進捗なし・exit {exit_code}・{rounds} 往復）"),
            ("warn", "│   Claude と Codex の見解が平行線か、人間の判断待ちの可能性があります。peer-log both で確認してください。")]


class ResponseGate:
    POKE_NOSHOW = 1800   # nonce がログに現れないまま諦めるまでの秒数（未配達＝停止）

    def __init__(self, tracked, find_poke_ts, codex_response_complete,
                 claude_response_attributed, dim, warn, clock=time.time):
        self.tracked = tracked
        self._find_poke_ts = find_poke_ts
        self._codex_response_complete = codex_response_complete
        self._claude_response_attributed = claude_response_attributed
        self._dim = dim
        self._warn = warn                 # warn(msg, bell=False)
        self._clock = clock
        # poke ライフサイクル状態（従来 main の nonlocal）
        self.probe = None            # 未消化 poke の nonce（ログでの配達確認・応答帰属に使用）
        self.probe_ts_cache = None   # 応答判定アンカー ts（nonce 出現 ts → codex は新タスク開始 ts へ前進）
        self.probe_sent_at = 0.0     # poke 送出時刻（no-show 監視用）
        self.last_rejected = None    # 帰属棄却した完了 ts（棄却ログを完了値ごと1回に抑制）

    def arm(self, nonce):
        """poke 成功直後：nonce を仕掛け、アンカー未解決・送出時刻を now にする。"""
        self.probe, self.probe_ts_cache, self.probe_sent_at = nonce, None, self._clock()

    def clear(self):
        """ダイアログ経由の配達（nonce 無し）：帰属ゲートを無効化する。"""
        self.probe = None

    def response_done(self, agent, path, raw_done):
        """完了検知を「poke への応答」と確定できるときだけ通すゲート。
        キュー投入では nonce の user メッセージが先行ターンの完了前にログへ出るため
        「done > nonce_ts」だけでは先行ターンの完了が通ってしまう（Codex レビュー
        指摘）。codex は turn_id ペアリング（nonce アイテムの turn_id と同じ
        task_complete の ts を確定値として返す）、claude は「最終 assistant
        エントリの parentUuid チェーンが nonce エントリを祖先に持つ」ことまで
        要求する。棄却は新しい完了値のたびに1回だけ可視化する。"""
        if not raw_done or not self.probe:
            return raw_done

        def reject(reason):
            if raw_done != self.last_rejected:
                self.last_rejected = raw_done
                self._dim(f"完了を検知したが poke への応答と紐づかず棄却（{reason}）→ 継続監視")
            return None

        if self.probe_ts_cache is None:
            self.probe_ts_cache = self._find_poke_ts(agent, path, self.probe)
        if self.probe_ts_cache is None:
            return None  # nonce 未着（未配達）— noshow が期限を監視
        if agent == "codex":
            # 応答帰属ゲートでは turn_id 欠落時の位置フォールバックを《一切使わない》（P1-3 /
            # Codex レビュー）。位置推定は queue 投入で先行タスクを誤帰属し得るので、それで
            # 停止 sentinel 判定・レビュー転送・質問回答・プラン自動承認へ進むのは危険。
            # turn_id で確定できなければ compat mode でも帰属不能→reject（＝人間判断待ちで待機）。
            anchor, comp = self._codex_response_complete(path, self.probe)
            if anchor is None:
                return reject("応答帰属不能（turn_id 欠落 or nonce の user アイテム未発見）→ 自律判定に使わず待機")
            if comp is None:
                return reject("応答タスク（同 turn_id）が未完了")
            # texts 窓のアンカーを応答タスク開始時刻へ進める（先行タスク末尾の混入防止）
            self.probe_ts_cache = anchor
            # 確定した応答タスクの完了 ts を返す — raw_done（最新完了）をそのまま
            # 使うと、応答より後に完了した別タスクを応答として採用してしまう
            # （Codex レビュー指摘）
            return comp
        # claude: nonce 以後の完了 かつ 応答チェーンが nonce エントリを祖先に持つこと
        if raw_done <= self.probe_ts_cache:
            return reject("nonce 以前の完了")
        if not self._claude_response_attributed(path, self.probe):
            return reject("応答チェーン不一致")
        return raw_done

    def noshow(self, agent):
        """poke の nonce が一定時間ログに現れない = 配達失敗（キュー投入も不成立）。
        画面検証をすり抜けた未送信をここで確実に検知して停止させる。True を返す直前に
        warn 済み（fail-closed で relay は exit 4）。"""
        if not self.probe or self.probe_ts_cache is not None or not self.probe_sent_at:
            return False
        if self._clock() - self.probe_sent_at < self.POKE_NOSHOW:
            return False
        if self.tracked[agent]:
            self.probe_ts_cache = self._find_poke_ts(agent, self.tracked[agent], self.probe)
            if self.probe_ts_cache is not None:
                return False
        self._warn(f"│ ■ poke（{self.probe}）が{self.POKE_NOSHOW // 60}分経ってもログに現れません。"
                   "未配達（Enter不成立等）とみなし停止します。コンポーザを確認してください。", bell=True)
        return True
# Claude Code が自分で Claude への入力に入れるもの（relay が打った入力ではない）。claude_input で除く。
_INJECTED_PREFIXES = ("<task-notification>", "<agent-message ")
_INJECTED_ORIGINS = ("task-notification", "peer")


class LogWatch:
    """セッションログの「作成時点以降に追記された行」だけを見る監視。送信検証の source of truth。

    Claude Code の画面には実行中でも「esc to interrupt」が出ない（2026-08-16 実測: ツール
    実行中の下部はアイドルと同じ ❯ とステータス行だけ）。以前この検証が通っていたのは
    Claude の返答文に同語句が書かれていた偶然（偽陽性）で、別プロジェクトのペアでは
    codex→claude の配達確認が全滅した（実障害）。一方 jsonl は Enter 成立の瞬間に必ず
    書かれる — アイドル時は type=user（content=文字列）、実行中は type=queue-operation/
    enqueue（content=全文、長文ペーストでも即時・全文を実測）— ので、これを証拠にする。
    ダイアログの解決（承認/差し戻し/decline）は tool_result を持つ user 行として現れる。"""

    def __init__(self, path):
        self.path = path
        try:
            self.offset = os.path.getsize(path) if path else 0
        except OSError:
            self.offset = 0

    def reset(self):
        """チェックポイントを現在のファイル末尾へ進める（以後の追記だけを見る）。"""
        try:
            self.offset = os.path.getsize(self.path) if self.path else 0
        except OSError:
            self.offset = 0

    def new_lines(self):
        if not self.path:
            return []
        try:
            size = os.path.getsize(self.path)
            if size < self.offset:      # 切り詰め/ローテート → 先頭から
                self.offset = 0
            with open(self.path, "rb") as fh:
                fh.seek(self.offset)
                return fh.read().decode("utf-8", "replace").splitlines()
        except OSError:
            return []

    def has_raw(self, fragment):
        """追記行に fragment（ASCII nonce 等）が生で含まれるか（Codex rollout 用）。"""
        return any(fragment in l for l in self.new_lines())

    def claude_input(self, fragment=None):
        """Claude に「入力として送信された」行が追記されたか: type=user の文字列 content
        （アイドル時）または type=queue-operation/enqueue（実行中）。fragment 指定時は
        本文一致も要求。tool_result 等のブロック content はここでは対象外。
        Claude Code が自分で入れる行は数えない（fragment=None の短い回答で、無関係な到着を配達成功と
        取り違えるため）: 本文の無い enqueue（別の Claude からのメッセージの受付）、終端通知・
        別の Claude からのメッセージの enqueue（本文が <task-notification> / <agent-message で始まる）、
        origin.kind が task-notification / peer の user 行。"""
        for l in self.new_lines():
            if '"queue-operation"' not in l and '"user"' not in l:
                continue
            try:
                d = peerlog.json.loads(l)
            except ValueError:
                continue
            if not isinstance(d, dict):
                continue
            t = d.get("type")
            if t == "queue-operation":
                if d.get("operation") not in (None, "enqueue"):
                    continue
                text = d.get("content")
                if not isinstance(text, str) or text.lstrip().startswith(_INJECTED_PREFIXES):
                    continue
            elif t == "user":
                c = (d.get("message") or {}).get("content")
                if not isinstance(c, str):
                    continue
                origin = d.get("origin")
                if isinstance(origin, dict) and origin.get("kind") in _INJECTED_ORIGINS:
                    continue
                text = c
            else:
                continue
            if fragment is None or fragment in text:
                return True
        return False

    def claude_resolved(self):
        """tool_result を持つ user 行が追記されたか（= ダイアログの解決: プラン承認/
        差し戻し/decline）。ダイアログ待ちの間 Claude は停止しており、これ以外の
        user 行は書かれないので、承認キー/BTab/Enter の成立証拠になる。"""
        for l in self.new_lines():
            if '"tool_result"' not in l:
                continue
            try:
                d = peerlog.json.loads(l)
            except ValueError:
                continue
            if d.get("type") != "user":
                continue
            c = (d.get("message") or {}).get("content")
            if isinstance(c, list) and any(isinstance(b, dict) and b.get("type") == "tool_result"
                                           for b in c):
                return True
        return False


def approval_took_effect(pane, confirm=None):
    """プラン承認キー（数字）押下後、ダイアログ消失（画面）またはログ上の解決
    （confirm = LogWatch.claude_resolved）で成立を確認する。
    キーが吸収されると承認ダイアログが残ったまま relay が Claude 完了待ちで永久停止
    する（Codex レビュー指摘）。ダイアログ消失を成功条件にできるのは、押下直前まで
    PLAN_QUESTION が画面に出ていることが確定しているため。実行中バッジは Claude
    画面では信用できない（2026-08-16）ので使わない。
    capture 失敗・空キャプチャは「ダイアログ消失」と区別できない確認不能なので
    成功条件にせず、ポーリング継続 → timeout で False（Codex レビュー指摘）。"""
    deadline = time.time() + 7
    while time.time() < deadline:
        if confirm is not None and confirm():
            return True
        try:
            cap = tmux("capture-pane", "-p", "-t", pane, capture=True).stdout
        except subprocess.CalledProcessError:
            time.sleep(0.5)
            continue
        if not cap.strip():
            time.sleep(0.5)
            continue
        if PLAN_QUESTION not in cap:
            return True
        time.sleep(0.5)
    return False


def done_banner(rounds, who, all_done=False):
    label = "Codex" if who == "codex" else "Claude"
    what = "全タスク完了を宣言" if all_done else "停止ワードを宣言"
    print(c("ok", f"│ ■ 完了：{label} が{what}。{rounds} 往復でループ終了。"), flush=True)
    print("\a", end="", flush=True)


def print_banner(lines):
    """(level|None, text) 行列を着色して出力し、最後にベルを鳴らす（level=None は無着色）。
    banner の《文言》は question_flow 等の純 module 側で構築し、ここは表示だけ（P2-5）。"""
    for lvl, line in lines:
        print(c(lvl, line) if lvl else line, flush=True)
    print("\a", end="", flush=True)


def decide_delivery_back(dialog, qdlg, plan_allowed, question_allowed):
    """差し戻し（Codex のレビュー → Claude）の配達方法を決める純関数（P2-1 の decide_* と同じ流儀）。

    不変条件: Claude の画面にダイアログがある時は通常の poke に落とさない — ダイアログは入力をエコーせず、
    poke の nonce（16進）の数字が選択肢として解釈されうる。ダイアログ経由で配達できない時は画面に触れず停止。
      ダイアログ無し                                   → "poke"
      プラン: 許可（flags ON ∧ 版の再判定 OK）∧ Tell 肢 → "plan_tell"     それ以外 → "stop"
      質問:   許可                                     → "question_chat" それ以外 → "stop"
    優先順はプラン → 質問（現行どおり）。"""
    if dialog:
        return "plan_tell" if (plan_allowed and dialog.get("tell")) else "stop"
    if qdlg:
        return "question_chat" if question_allowed else "stop"
    return "poke"


class _NoVersionGuard:
    """vg 未指定（テスト等）用: 版の再判定をしない＝flags だけで判断する。"""
    def dialog_ok(self):
        return True


class StateMachine:
    """aipair relay の状態機械本体（P2-1: relay.main() から切り出し）。claude / codex /
    codex_plan / codex_question の 4 state を回し、ターン完了検知→相手ペインへの poke／ダイアログ
    自動操作（プラン承認・質問回答）／停止ワード・ゲート判定を行い、exit code を返す。ログ/画面副作用
    と密結合な統合レベルのループなので単体テストは効きにくいが、判定核（ResponseGate /
    decide_plan_action / decide_question_action）は既に純粋関数へ分離済みで、ここはそれらを配線して
    副作用を実行する薄いオーケストレータ。relay.main() は arg parse／依存構築／起動／exit のみを担い、
    このクラスを構築して run() するランチャに縮約される。"""

    def __init__(self, a, *, panes, own, cwd, tracked, claude_seen, codex_seen, baseline,
                 sg, rg, bw, poke_codex, poke_codex_next, poke_claude, poke_claude_pass,
                 poke_claude_next, stop_phrases, next_ask_phrases, all_done_phrases,
                 human_required_phrases=(), vg=None, claude_note=""):
        self.a = a
        # Claude へ送る全文面の末尾に足す一文（返答の言語の指示・review_protocol.REPLY_LANG_NOTE）。空なら足さない。
        # 足すのは run() の《Claude 宛ての送り口》3 つ（poke / プランの修正依頼 / 質問への回答）だけで、Claude へ
        # 文面を送る経路はすべてそこを通す（tests/relay-parsers.py の ClaudeReplyNote が直書きの送信を拒む）。
        self.claude_note = claude_note
        # VersionGuard（schema_guard.py）: Claude のダイアログに触れる直前の版の再判定。未指定は flags のみ。
        self.vg = vg if vg is not None else _NoVersionGuard()
        self.panes = panes
        self.own = own
        self.cwd = cwd
        self.tracked = tracked            # relay と共有する可変 dict（lock/refresh でピン更新）
        self.claude_seen = claude_seen
        self.codex_seen = codex_seen
        self.baseline = baseline
        self.sg = sg                      # SchemaGuard（fail-closed schema 監視）
        self.rg = rg                      # ResponseGate（poke nonce ライフサイクル・応答帰属）
        self.bw = bw                      # poke へ渡す idle budget
        self.poke_codex = poke_codex
        self.poke_codex_next = poke_codex_next
        self.poke_claude = poke_claude
        self.poke_claude_pass = poke_claude_pass
        self.poke_claude_next = poke_claude_next
        self.stop_phrases = stop_phrases
        self.next_ask_phrases = next_ask_phrases
        self.all_done_phrases = all_done_phrases
        self.human_required_phrases = human_required_phrases

    def run(self):
        """状態機械のメインループを回し、exit code を返す（P2-1: relay.main() から移設）。
        依存は self から一旦ローカルへ展開する — こうすることでループ本体を relay.main() 時代の
        コードと逐語同一（字下げのみ +4）に保ち、移設の挙動差リスクを最小化する。"""
        a = self.a
        panes, own, cwd, tracked = self.panes, self.own, self.cwd, self.tracked
        claude_seen, codex_seen, baseline = self.claude_seen, self.codex_seen, self.baseline
        sg, rg, vg, bw = self.sg, self.rg, self.vg, self.bw
        poke_codex, poke_codex_next = self.poke_codex, self.poke_codex_next
        poke_claude, poke_claude_pass, poke_claude_next = (self.poke_claude, self.poke_claude_pass,
                                                           self.poke_claude_next)
        stop_phrases, next_ask_phrases, all_done_phrases = (self.stop_phrases, self.next_ask_phrases,
                                                            self.all_done_phrases)
        human_required_phrases = self.human_required_phrases
        claude_note = self.claude_note

        # --- Claude 宛ての送り口（返答の言語の指示を必ず末尾に足す）------------------------------------
        # Claude ペインへ文面を送るのは、この 3 つからだけにする。Codex 宛ての poke には足さない。
        def poke_claude_pane(text, **kw):
            return poke(panes["claude"], with_claude_note(text, claude_note), **kw)

        def plan_feedback_to_claude(dialog, text, approve, watch=None):
            return send_plan_feedback(panes["claude"], dialog,
                                      with_claude_note(text, claude_note, DIALOG_PASTE_LIMIT),
                                      approve=approve, watch=watch)

        def question_answer_to_claude(qdlg, text, watch=None):
            return send_question_answer(panes["claude"], qdlg,
                                        with_claude_note(text, claude_note, DIALOG_PASTE_LIMIT), watch=watch)

        # P1-2: 質問リレーで Codex に HUMAN_REQUIRED を宣言させる際に表示する sentinel トークン。
        # 通常モードで --human-required を空にした場合は None（質問 HR 経路を案内しない）。
        hr_token = human_required_phrases[0] if human_required_phrases else None
        # --autopilot（完全自走）: 人間待ちで止めず、プラン/質問/停滞は autopilot_flow の《収束の段》で前へ進める。
        ap = bool(getattr(a, "autopilot", False))
        stop0 = stop_phrases[0] if stop_phrases else "[AIPAIR_REVIEW_OK]"
        max_rounds = getattr(a, "max_rounds", None)     # autopilot の既定は None＝上限なし

        def classify_tasklist():
            """endless: task-list を分類（唯一の権威）。読めない/解析不能は exit 2 で fail-closed。"""
            return tasklist.load_or_exit(a.task_list, cwd, emit=lambda m: log(c("warn", m)))

        def allowed(kind):
            """不変条件: Claude のダイアログ（kind = "plan" / "question"）を操作するのは、その自動操作が
            《今》ON で、かつペインで今動いている claude が検証済み（VersionGuard.dialog_ok）の時だけ。
            schema の fail-open 等で実行中に OFF になった場合も、ここで送信前に止まる。"""
            off = a.no_plan_review if kind == "plan" else a.no_question_relay
            return (not off) and vg.dialog_ok()

        _startup_state = None
        if a.endless:
            # 起動直後に一度分類して fail-closed 検証＋初期状態をログ（「読めない＝完了」で誤停止させない）。
            # 分類結果は下（code 初期化後）で状態遷移まで反映する（単なる検証ログに留めない）。
            _init_cls = classify_tasklist()
            _startup_state = _init_cls["state"]
            dim("task-list 初期分類: %s（ready=%d blocked=%d）"
                % (_init_cls["state"], len(_init_cls["ready"]), len(_init_cls["blocked"])))

        state = a.start_side
        gate_state = {"fails": 0}
        # endless: 直前に Codex へ何を頼んだか。"review"=コードレビュー / "next"=次タスクの指示。
        # 新しい state を足さず、codex ブロック内の配達処理（ダイアログ回避を含む）を共有するため。
        pending_kind = "review"
        since = baseline
        rounds = 0
        plan_rounds = 0
        plan_dialog = None
        plan_stage = "normal"      # autopilot: 今回のプランレビューの段（normal / converge / force）
        question_rounds = 0        # 連続質問リレー回数（Claude のターン完了でリセット）
        q_acc = ""                 # 欠番の追加回答を待つ間の、先の回答本文
        q_fill_asked = False       # この質問に欠番の追加回答を既に頼んだか（1 回まで）
        q_file = None              # autopilot: 上限超過の質問を書き出したファイル
        forced_pass = False        # autopilot: 停滞の最終段で relay が合格扱いにした
        np_escalated = None        # autopilot endless: no-progress で保留化を頼んだタスク（2 回目は relay が保留化）
        qs_blocks = []             # 直近に検知した質問ブロック（HUMAN_REQUIRED banner 表示用・P1-2）
        q_unconfirmed_warned = False  # 「画面は質問ダイアログだがログ照合できず」の警告を1回に抑制
        last_activity = time.time()

        def wait_heartbeat(who):
            # 待機フェーズごとに1回だけ表示（None = 表示済み。状態遷移時の time.time() 再セットで再アーム）
            nonlocal last_activity
            if last_activity is not None and time.time() - last_activity > 30:
                dim(f"… {who} の応答待ち")
                last_activity = None

        # サブエージェントは relay の起動（baseline）より後に起動した分を数える。since は使わない:
        # プラン承認・質問回答をダイアログで配達した時にも進むので、同じターンの中で起動済みの分が外れる。
        sub_wait = getattr(a, "subagent_wait", 0)
        sub_shown = (0, 0)         # 表示済みの (待っているサブエージェント数, 上限切れで待たない数)

        def note_subagents(waiting, expired):
            """Claude がサブエージェントの完了待ちでターンを終えている間、Codex へ渡さず待っている理由を
            見せる（件数が変わった時だけ）。上限切れで待つのをやめた分は警告する。"""
            nonlocal sub_shown
            if (waiting, expired) == sub_shown:
                return
            if expired > sub_shown[1]:
                log(c("warn", f"◆ サブエージェント {expired} 件は起動から {sub_wait} 秒を過ぎても完了通知が無い"
                              " → 待たずに進める（--subagent-wait）"))
            if waiting and waiting != sub_shown[0]:
                dim(f"Claude はサブエージェント {waiting} 件の完了待ち → ターン継続中とみなし、Codex へはまだ渡さない")
            sub_shown = (waiting, expired)

        def claude_watch():
            """Claude 宛配達の直前に作る LogWatch（ログ未特定なら None → 画面フォールバック）。"""
            return LogWatch(tracked["claude"]) if tracked["claude"] else None

        def codex_poke_confirm():
            w = LogWatch(tracked["codex"])
            return lambda p: w.has_raw(p)

        def claude_poke_confirm():
            w = LogWatch(tracked["claude"])
            return lambda p: w.claude_input(p)

        def stall_step(st):
            """autopilot: レビュー停滞の段を 1 つ適用する。"forward"（Claude へ通常どおり渡す）/ "force"
            （relay が合格扱い）/ "repoked"（Codex に打破・最終依頼を送った＝呼び出し側は continue）/
            "failed"（その poke の配達失敗）を返す。"""
            nonlocal since, state, last_activity, pending_kind
            limit = a.stall_rounds * (NO_FP_FACTOR if st and st[0] == NO_FINGERPRINT else 1)
            if not st or st[1] < limit:
                return "forward"
            act = autopilot_flow.stall_action(st[1], limit)
            if act in ("break", "final"):
                log(c("warn", f"◆ autopilot: レビューが {st[1]} 往復停滞 → Codex に"
                              + ("膠着打破を依頼" if act == "break" else "合格を最終依頼")))
                sent = poke(panes["codex"], autopilot_stall_poke_codex(act, stop0, st[1]),
                            confirm=codex_poke_confirm(), busy_wait=bw)
                if not sent:
                    return "failed"
                pending_kind = "review"
                rg.arm(sent)
                since = time.time(); state = "codex"; last_activity = time.time()
                return "repoked"
            return act

        def notify_loop_end(text, what, ending):
            """通常モードで Codex の判定（合格 / 残りは人間の判断事項）により終わる直前に、Claude へ判定と終了を知らせる。
            Claude の画面だけ見ていても、Codex がまだレビュー中か、もう終わったかが分かるようにする。
            ダイアログ表示中は画面に触れない（poke の nonce の数字が選択肢として解釈されうる）。
            知らせが届かなくても終わり方は決まっているので、終了コードは変えない（理由は表示する）。
            tmux の失敗（Claude ペインが閉じられた等）も同じ扱いで、relay を異常終了させない。"""
            if detect_plan_dialog(panes["claude"]) or detect_question_dialog(panes["claude"]):
                log(c("warn", f"◆ Claude がダイアログ表示中のため、{what}の知らせは送らずに終了します"))
                return
            why = "poke失敗"
            try:
                sent = poke_claude_pane(text, confirm=claude_poke_confirm(),
                                        badge=tracked["claude"] is None, busy_wait=bw)
            except (subprocess.CalledProcessError, OSError) as e:
                sent, why = None, f"tmux エラー: {e}"
            if sent:
                log("◆ " + c("ok", f"Claude に{what}とループ終了を知らせました"))
            else:
                log(c("warn", f"◆ Claude への{what}の知らせを配達できず（{why}）。{ending}"))

        # 終了理由を exit code で区別する（外部 orchestrator が成否を判別できるように）:
        #   0=停止ワード検知（正常完了） 3=最大往復キャップ 4=poke配達失敗
        #   5=プラン/質問リレー上限・選択肢欠落 6=停止ゲート失敗 7=ログschema不一致(fail-closed)
        #   8=人間対応待ち/進捗なし（HUMAN_REQUIRED / no-progress。max-rounds とは別。Phase 2/4 が設定）
        code = 0
        all_done_hit = False
        blocked_reason = None          # code==8 のサブ理由（BLOCKED_HR_REASON / BLOCKED_NOPROGRESS_REASON）
        np_state = None                # no-progress guard の (id, hash, streak)。Codex 次タスク指示ごとに更新
        stall = None                   # 通常レビューの停滞ストリーク (repo 指紋, 回数)。合格しなかったレビューごとに更新
        # 起動時分類が権威（メンテナーの決定 §2）: 既に ALL_DONE なら 1 度も poke せず即 exit 0、BLOCKED（[!] のみ）
        # なら即 exit 8。READY の時だけループを開始する。
        if _startup_state == tasklist.ALL_DONE:
            all_done_hit = True
            log(c("ok", "起動時点で全タスク完了（着手可 [ ] なし）→ 駆動せず exit 0"))
        elif _startup_state == tasklist.BLOCKED:
            blocked_reason = BLOCKED_HR_REASON
            code = EXIT_BLOCKED
            print_banner(human_required_banner_lines(_init_cls, rounds, EXIT_BLOCKED))      # 起動時点で [!] のみ → 駆動せず即終了
        _skip_loop = _startup_state in (tasklist.ALL_DONE, tasklist.BLOCKED)
        try:
            while True:
                if _skip_loop:          # 起動時点で ALL_DONE/BLOCKED → 1 度も駆動せず抜ける（poke しない）
                    break
                if sg.guard():          # between-iteration drift（latch 済みは安価な no-op）
                    code = 7
                    break
                if state == "claude":
                    if tracked["claude"] is None:
                        tracked["claude"] = lock_claude(cwd, claude_seen, panes["claude"], baseline)
                    # 🔴 ロック直後・完了判定前に probe（P1-a: probe 前に1回 poke される経路を塞ぐ）
                    if tracked["claude"] and sg.guard():
                        code = 7
                        break
                    done = (claude_done_ts(tracked["claude"], since, sub_wait, note_subagents,
                                           subagent_since=baseline)
                            if tracked["claude"] else None)
                    if done and not claude_matches_pane(tracked["claude"], panes["claude"]):
                        # 誤ピン先の end_turn を「Claude 完了」と誤認しない（2026-07-21 Codex レビュー）:
                        # ペイン照合に失敗した完了は採用せず、mtime 条件なしの強制 re-lock で
                        # ペイン一致ログへ乗り換えてから判定をやり直す（一致ログが無ければ保留）
                        dim("完了検知したが追跡ログがペイン照合に不一致（誤ピン疑い）→ 強制 re-lock")
                        relocked = refresh_claude_lock(tracked["claude"], cwd, panes["claude"], force=True)
                        done = (claude_done_ts(relocked, since, sub_wait, subagent_since=baseline)
                                if relocked != tracked["claude"] else None)
                        tracked["claude"] = relocked
                        # 強制 re-lock で新 path へ乗り換えた → response_done（レビュー依頼/停止判定）の
                        # 前に必ず新ログを再 probe。malformed な新ログでは poke せず exit 7（P1-4/Codex）。
                        if sg.guard():
                            code = 7
                            break
                    done = rg.response_done("claude", tracked["claude"], done)
                    if done:
                        time.sleep(a.settle)
                        # settle の間に Claude が再開していたら（新しい入力・サブエージェントの完了待ち）、
                        # 最初の完了値はもう古い。再確認が未完了なら渡さず監視へ戻る（往復数も数えない）。
                        done = rg.response_done("claude", tracked["claude"],
                                                claude_done_ts(tracked["claude"], since, sub_wait,
                                                               subagent_since=baseline))
                    if done:
                        rounds += 1
                        question_rounds = 0
                        q_unconfirmed_warned = False
                        tstart = max(since, rg.probe_ts_cache) if rg.probe else since
                        texts = turn_texts("claude", tracked["claude"], tstart, done)
                        text = "\n".join(texts)
                        # endless: Claude の手持ちが尽きた宣言なら、レビューではなく
                        # 「次のタスクをリストから指示せよ」を Codex に頼む
                        ask_next = a.endless and hit_stop(texts, next_ask_phrases)
                        log(f"● round {rounds}: " + c("claude", "Claude 完了")
                            + (" → Codex に次タスクを依頼" if ask_next else " → Codex にレビュー依頼"))
                        if text:
                            dim(c("claude", "claude") + ": " + oneline(text))
                        gate_msg = None
                        # 通常のレビュー往復: Claude が『残りは人間の判断事項』と宣言したら Codex へ回さず止める
                        # autopilot では止めず、そのまま Codex へ回す（Codex が代理で判断する文面）。
                        if (not a.endless) and (not ap) and human_required_phrases and hit_stop(texts, human_required_phrases):
                            blocked_reason = REVIEW_HR_REASON
                            code = EXIT_BLOCKED
                            print_banner(review_hr_banner_lines("Claude", text, rounds, EXIT_BLOCKED)); break
                        if (not a.endless) and a.stop_side in ("claude", "both") and hit_stop(texts, stop_phrases):
                            ok_gate, gate_msg = gate_or_message(a, gate_state, cwd)
                            if ok_gate:
                                done_banner(rounds, "claude"); break
                            if gate_msg is None:
                                code = 6; break
                        if gate_msg:      # stop phrase seen but the gate failed → back to Claude, not to Codex
                            sent = poke_claude_pane(gate_msg, confirm=claude_poke_confirm(),
                                                    badge=tracked["claude"] is None, busy_wait=bw)
                        else:
                            sent = poke(panes["codex"], poke_codex_next if ask_next else poke_codex,
                                        confirm=codex_poke_confirm(), busy_wait=bw)
                        if not sent:
                            print(c("warn", f"│ ■ {'Claude' if gate_msg else 'Codex'} への依頼を配達できず（poke失敗）。状態遷移せず停止します。"), flush=True)
                            print("\a", end="", flush=True)
                            code = 4
                            break
                        pending_kind = "next" if ask_next else "review"
                        rg.arm(sent)
                        since = time.time(); state = "claude" if gate_msg else "codex"; last_activity = time.time()
                    # ダイアログを検知した時だけ、ペインで今動いている claude の版を再判定する（毎 poll の
                    # /proc 走査を避ける）。不可なら分岐に入らず画面に触れない＝起動時から OFF と同じ経路。
                    elif (not a.no_plan_review) and (plan_dialog := detect_plan_dialog(panes["claude"])) and vg.dialog_ok():
                        if plan_rounds >= a.plan_rounds and not ap:
                            print(c("warn", f"│ ■ プランレビュー上限 {a.plan_rounds} 回に到達。"
                                            f"人間の判断が必要です（ダイアログはそのまま）。停止します。"), flush=True)
                            print("\a", end="", flush=True)
                            code = 5
                            break
                        plan_rounds += 1
                        plan_stage = autopilot_flow.stage(plan_rounds, a.plan_rounds) if ap else "normal"
                        log("◆ " + c("claude", "プラン承認ダイアログ検知")
                            + f"（{plan_rounds}/{a.plan_rounds}回目"
                            + (f"・autopilot {plan_stage}" if ap else "") + "）→ Codex にプランレビュー依頼")
                        dim(f"plan: {plan_dialog['plan'] or '(パス不明)'}")
                        plan_msg = plan_poke_codex(plan_dialog["plan"], a.plan_ok)
                        if ap:
                            plan_msg += autopilot_plan_extra(plan_stage, a.plan_ok, plan_rounds)
                        sent = poke(panes["codex"], plan_msg, confirm=codex_poke_confirm(), busy_wait=bw)
                        if not sent:
                            print(c("warn", "│ ■ Codex へのプランレビュー依頼を配達できず（poke失敗）。"
                                            "状態遷移せず停止します（ダイアログはそのまま）。"), flush=True)
                            print("\a", end="", flush=True)
                            code = 4
                            break
                        rg.arm(sent)
                        since = time.time(); state = "codex_plan"; last_activity = time.time()
                    elif (not a.no_question_relay) and detect_question_dialog(panes["claude"]) and vg.dialog_ok():
                        if question_rounds >= a.question_rounds and not ap:
                            print(c("warn", f"│ ■ 質問リレー上限 {a.question_rounds} 回に到達。"
                                            f"人間の判断が必要です（ダイアログはそのまま）。停止します。"), flush=True)
                            print("\a", end="", flush=True)
                            code = 5
                            break
                        # 全質問を画面から収集（未回答の tool_use は jsonl に無いため画面が唯一のソース）
                        qs_blocks = scrape_questions(panes["claude"])
                        if not qs_blocks:
                            if not q_unconfirmed_warned:
                                dim("質問ダイアログを検知したが質問文を抽出できず → 作用せず待機")
                                q_unconfirmed_warned = True
                            if tracked["claude"]:
                                tracked["claude"] = refresh_claude_lock(tracked["claude"], cwd, panes["claude"])
                            wait_heartbeat("Claude")
                        elif (not ap) and (relay_decision := decide_question_relay(qs_blocks)).kind == "human_required":
                            # P1-3: 質問本文が自動中継上限を超過 → truncate せず人間確認待ちで停止（exit 8）。
                            # 不完全な質問を Codex に渡して推測回答させない（判定/banner は question_flow）。
                            log(c(relay_decision.level, relay_decision.log))
                            blocked_reason = QUESTION_OVERSIZE_REASON
                            code = EXIT_BLOCKED
                            print_banner(relay_decision.banner)
                            break
                        else:
                            question_rounds += 1
                            q_stage = autopilot_flow.stage(question_rounds, a.question_rounds) if ap else "normal"
                            q_acc, q_fill_asked, q_file = "", False, discard_question_file(q_file)
                            if q_stage == "force":
                                # autopilot 最終段: Codex に聞かず、relay が安全側の固定回答を配達する。
                                # scrape のタブ移動で「Chat about this」の番号が変わりうる（版によっては肢が無い）ので今の画面で取り直す。
                                log("◆ " + c("claude", "質問ダイアログ検知")
                                    + f"（{question_rounds}回目・autopilot force）→ relay が安全側の固定回答を配達")
                                qdlg_now = detect_question_dialog(panes["claude"])
                                if qdlg_now:
                                    if not allowed("question"):
                                        print(c("warn", "│ ■ 質問ダイアログへの回答送信直前の再判定で自動操作が不可。"
                                                        "画面には触れず停止します（ダイアログはそのまま）。"), flush=True)
                                        print("\a", end="", flush=True)
                                        code = 5
                                        break
                                    if not question_answer_to_claude(qdlg_now,
                                                                     autopilot_flow.FORCE_QUESTION_ANSWER,
                                                                     watch=claude_watch()):
                                        print(c("warn", "│ ■ 質問回答の送信を確認できず（Enter失敗）。"
                                                        "状態遷移せず停止します。回答はコンポーザに残っています。"), flush=True)
                                        print("\a", end="", flush=True)
                                        code = 4
                                        break
                                rg.clear()
                                since = time.time(); state = "claude"; last_activity = time.time()
                            else:
                                if ap and decide_question_relay(qs_blocks).kind == "human_required":
                                    q_file = write_question_file(qs_blocks)   # 上限超過: truncate せずファイルで渡す
                                    dim(f"質問が自動中継上限を超過 → 全文を書き出して渡す: {q_file or '(書き出し失敗・本文を直接渡す)'}")
                                q_msg = question_poke_codex(qs_blocks, None if ap else hr_token, qfile=q_file)
                                if ap:
                                    q_msg += autopilot_question_extra(q_stage, question_rounds)
                                log("◆ " + c("claude", "質問ダイアログ検知")
                                    + f"（{question_rounds}/{a.question_rounds}回目・{len(qs_blocks)}問"
                                    + (f"・autopilot {q_stage}" if ap else "") + "）→ Codex に回答依頼")
                                sent = poke(panes["codex"], q_msg, confirm=codex_poke_confirm(), busy_wait=bw)
                                if not sent:
                                    print(c("warn", "│ ■ Codex への回答依頼を配達できず（poke失敗）。"
                                                    "状態遷移せず停止します（ダイアログはそのまま）。"), flush=True)
                                    print("\a", end="", flush=True)
                                    code = 4
                                    break
                                rg.arm(sent)
                                since = time.time(); state = "codex_question"; last_activity = time.time()
                    else:
                        if tracked["claude"]:
                            tracked["claude"] = refresh_claude_lock(tracked["claude"], cwd, panes["claude"])
                        if rg.noshow("claude"):
                            code = 4
                            break
                        wait_heartbeat("Claude")
                elif state == "codex_plan":
                    if tracked["codex"] is None:
                        tracked["codex"] = lock_codex(cwd, codex_seen, panes["codex"])
                    # 🔴 ロック直後・完了判定前に probe（P1-a: 全 state 共通）
                    if tracked["codex"] and sg.guard():
                        code = 7
                        break
                    done = codex_done_ts(tracked["codex"], since) if tracked["codex"] else None
                    done = rg.response_done("codex", tracked["codex"], done)
                    if done:
                        time.sleep(a.settle)
                        done = rg.response_done("codex", tracked["codex"],
                                             codex_done_ts(tracked["codex"], since)) or done
                        tstart = max(since, rg.probe_ts_cache) if rg.probe else since
                        texts = turn_texts("codex", tracked["codex"], tstart, done)
                        text = "\n".join(texts).strip()
                        # 承認判定は停止ワードと同じく sentinel の先頭行完全一致で行う。プランの
                        # 自動承認は不可逆な自動操作なので、否定文・引用・指示文中の言及
                        # （「[AIPAIR_PLAN_APPROVED]とは判断できません」等）を絶対に承認にしない。
                        # 操作は《今》画面にあるダイアログだけに対して行う。検知時の古い解析結果（plan_dialog）を
                        # 使い回すと、Codex の応答中にダイアログが消えた（人間が操作した等）後の通常コンポーザへ
                        # 数字や feedback を送りうる。今無ければ decide_plan_action が "no_dialog"＝画面に触れない。
                        dialog = detect_plan_dialog(panes["claude"])
                        if text:
                            dim(c("codex", "codex") + ": " + oneline(text))
                        # 承認判定（sentinel 先頭行完全一致・feedback 閾値・修正 vs 承認）は
                        # state_machine.decide_plan_action の純粋関数へ切り出した（P2-1・plan_flow）。
                        # ここは「決定 → 副作用（press/send/log/code）」の実行のみ。
                        decision = decide_plan_action(texts, a.plan_ok, dialog)
                        if ap and plan_stage == "force":
                            # autopilot 最終段: 修正要求でも付帯コメント付きで承認（必ず前へ進む）
                            forced = autopilot_flow.force_plan_decision(decision, dialog)
                            if forced is not decision:
                                log(c("warn", "◆ autopilot: プランレビューが収束しないため Codex の指摘を付帯コメントにして承認します"))
                            decision = forced
                        # 送信直前の再判定（Codex の応答中にペインで Claude が再起動した・schema で OFF になった等）。
                        # 画面を操作するアクションで不可なら、一切触れず停止する（exit 5・ダイアログはそのまま）。
                        if decision.action not in ("no_text", "no_dialog", "no_tell_option") and not allowed("plan"):
                            print(c("warn", "│ ■ プラン承認ダイアログへの送信直前の再判定で自動操作が不可"
                                            "（自動操作 OFF／版の再判定で不可）。画面には触れず停止します"
                                            "（ダイアログはそのまま・人間の判断が必要）。"), flush=True)
                            print("\a", end="", flush=True)
                            code = 5
                            break
                        if decision.action == "no_text":
                            log(c("warn", "◆ Codex のレビュー本文を取得できず。ダイアログ検知からやり直します。"))
                        elif decision.action == "no_dialog":
                            log(c("warn", "◆ プランダイアログが見当たりません（人間が操作した？）。通常の待機に戻ります。"))
                        elif decision.action == "approve_feedback":
                            log("◆ " + c("ok", "Codex がプラン承認（付帯コメントあり）")
                                + " → feedback付きで承認（shift+tab）")
                            if not plan_feedback_to_claude(dialog, decision.payload, approve=True,
                                                           watch=claude_watch()):
                                print(c("warn", "│ ■ feedback付き承認（Shift+Tab）の成立を確認できず。"
                                                "状態遷移せず停止します。"), flush=True)
                                print("\a", end="", flush=True)
                                code = 4
                                break
                            plan_rounds = 0
                        elif decision.action == "approve":
                            log("◆ " + c("ok", "Codex がプラン承認") + f" → 「{dialog['yes_label']}」を選択")
                            w = claude_watch()
                            press(panes["claude"], dialog["yes"])
                            if not approval_took_effect(panes["claude"],
                                                       confirm=(w.claude_resolved if w else None)):
                                print(c("warn", "│ ■ プラン承認キーの押下が効いていません（ダイアログ残存）。"
                                                "状態遷移せず停止します。"), flush=True)
                                print("\a", end="", flush=True)
                                code = 4
                                break
                            plan_rounds = 0
                        elif decision.action == "no_tell_option":
                            print(c("warn", "│ ■ 『Tell Claude what to change』の選択肢が見つからず"
                                            "修正依頼を送れません。停止します。"), flush=True)
                            print("\a", end="", flush=True)
                            code = 5
                            break
                        else:  # "changes"
                            log("◆ " + c("codex", "Codex が修正を要求")
                                + " → 「Tell Claude what to change」で送信")
                            if not plan_feedback_to_claude(dialog, decision.payload, approve=False,
                                                           watch=claude_watch()):
                                print(c("warn", "│ ■ プラン修正依頼の送信を確認できず（Enter失敗）。"
                                                "状態遷移せず停止します。"), flush=True)
                                print("\a", end="", flush=True)
                                code = 4
                                break
                        rg.clear()    # ダイアログ経由の配達に nonce は無い（帰属ゲート不使用）
                        since = time.time(); state = "claude"; last_activity = time.time()
                    else:
                        if tracked["codex"]:
                            tracked["codex"] = refresh_codex_lock(tracked["codex"], cwd, panes["codex"])
                        if rg.noshow("codex"):
                            code = 4
                            break
                        wait_heartbeat("Codex（プランレビュー）")
                elif state == "codex_question":
                    if tracked["codex"] is None:
                        tracked["codex"] = lock_codex(cwd, codex_seen, panes["codex"])
                    # 🔴 ロック直後・完了判定前に probe（P1-a: 全 state 共通）
                    if tracked["codex"] and sg.guard():
                        code = 7
                        break
                    done = codex_done_ts(tracked["codex"], since) if tracked["codex"] else None
                    done = rg.response_done("codex", tracked["codex"], done)
                    if done:
                        time.sleep(a.settle)
                        done = rg.response_done("codex", tracked["codex"],
                                             codex_done_ts(tracked["codex"], since)) or done
                        tstart = max(since, rg.probe_ts_cache) if rg.probe else since
                        texts = turn_texts("codex", tracked["codex"], tstart, done)
                        text = "\n".join(texts).strip()
                        # 配達直前に再検知する（Codex の回答中に人間が操作した可能性があるため）
                        qdlg = detect_question_dialog(panes["claude"])
                        if text:
                            dim(c("codex", "codex") + ": " + oneline(text))
                        # 停止判定 / banner / 終了結果は question_flow.handle_question_answer に集約
                        # （P2-5: state_machine へ分岐・banner を直書きしない）。run() は outcome を適用するだけ。
                        outcome = handle_question_answer(texts, qdlg, human_required_phrases,
                                                         qs_blocks, question_rounds, EXIT_BLOCKED)
                        if ap and outcome.kind == "human_required":
                            # autopilot: 人間は不在なので止めない。ダイアログ検知からやり直す（段が 1 つ上がり、
                            # 収束 → relay の安全側固定回答へ必ず進む）。回答は Claude へ送らない。
                            log(c("warn", "◆ autopilot: Codex が人間待ちを宣言 → 人間は不在のため段を上げて代理回答を再依頼します"))
                            q_file = discard_question_file(q_file)
                            rg.clear()
                            since = time.time(); state = "claude"; last_activity = time.time()
                            continue
                        answer = outcome.payload
                        if outcome.kind == "deliver":
                            # 全問回答の照合: 「N問目」が無い問があれば、その問だけ Codex に 1 回追加で聞く
                            answer = (q_acc + "\n\n" + outcome.payload) if q_acc else outcome.payload
                            missing = autopilot_flow.missing_answers(answer, len(qs_blocks))
                            if missing and not q_fill_asked:
                                log(c("warn", "◆ 回答に欠番（" + "・".join(f"{i}問目" for i in missing)
                                      + "）→ Codex にその問だけ追加回答を依頼"))
                                sent = poke(panes["codex"], question_fill_poke(missing, qs_blocks, q_file),
                                            confirm=codex_poke_confirm(), busy_wait=bw)
                                if not sent:
                                    print(c("warn", "│ ■ Codex への追加回答依頼を配達できず（poke失敗）。"
                                                    "状態遷移せず停止します（ダイアログはそのまま）。"), flush=True)
                                    print("\a", end="", flush=True)
                                    code = 4
                                    break
                                q_acc, q_fill_asked = answer, True
                                rg.arm(sent)
                                since = time.time(); last_activity = time.time()
                                continue
                            if missing:
                                log(c("warn", "◆ 追加依頼後も欠番あり → 安全側の選び方を注記して配達"))
                                answer += autopilot_flow.missing_note(missing)
                            if ap:
                                answer += autopilot_flow.AUTOPILOT_ANSWER_FOOTER
                        log(c(outcome.level, outcome.log))
                        if outcome.kind == "human_required":
                            # P1-2: Codex が「この質問は人間判断が必要」と宣言 → Claude へ回答を送らず
                            # exit 8（HUMAN_REQUIRED）で停止。ダイアログは開いたまま残し人間が回答する。
                            # task-list の [!] とは別経路（todo は一切変更しない）。
                            blocked_reason = QUESTION_HR_REASON
                            code = EXIT_BLOCKED
                            print_banner(outcome.banner)
                            break
                        if outcome.kind == "deliver":
                            # 送信直前の再判定（検知後にペインで Claude が再起動した等）。不可なら画面に一切触れず停止。
                            if not allowed("question"):
                                print(c("warn", "│ ■ 質問ダイアログへの回答送信直前の再判定で自動操作が不可"
                                                "（自動操作 OFF／版の再判定で不可）。画面には触れず停止します"
                                                "（ダイアログはそのまま・人間の判断が必要）。"), flush=True)
                                print("\a", end="", flush=True)
                                code = 5
                                break
                            if not question_answer_to_claude(qdlg, answer, watch=claude_watch()):
                                # ダイアログは chat 押下で既に閉じており、未送信のまま state を
                                # 進めると永久停止する（Codex レビュー指摘）→ 明示停止
                                print(c("warn", "│ ■ 質問回答の送信を確認できず（Enter失敗）。"
                                                "状態遷移せず停止します。回答はコンポーザに残っています。"), flush=True)
                                print("\a", end="", flush=True)
                                code = 4
                                break
                        # retry_detect / back_to_wait / deliver 成功 → claude state へ戻す
                        q_file = discard_question_file(q_file)
                        rg.clear()    # ダイアログ経由の配達に nonce は無い（帰属ゲート不使用）
                        since = time.time(); state = "claude"; last_activity = time.time()
                    else:
                        if tracked["codex"]:
                            tracked["codex"] = refresh_codex_lock(tracked["codex"], cwd, panes["codex"])
                        if rg.noshow("codex"):
                            code = 4
                            break
                        wait_heartbeat("Codex（質問回答）")
                else:  # codex
                    if tracked["codex"] is None:
                        tracked["codex"] = lock_codex(cwd, codex_seen, panes["codex"])
                    # 🔴 ロック直後・完了判定前に probe（P1-a）
                    if tracked["codex"] and sg.guard():
                        code = 7
                        break
                    done = codex_done_ts(tracked["codex"], since) if tracked["codex"] else None
                    done = rg.response_done("codex", tracked["codex"], done)
                    if done:
                        time.sleep(a.settle)
                        done = rg.response_done("codex", tracked["codex"],
                                             codex_done_ts(tracked["codex"], since)) or done
                        tstart = max(since, rg.probe_ts_cache) if rg.probe else since
                        texts = turn_texts("codex", tracked["codex"], tstart, done)
                        text = "\n".join(texts)
                        log("● " + c("codex", "Codex 次タスク指示 完了" if pending_kind == "next"
                                              else "Codex レビュー完了"))
                        if text:
                            dim(c("codex", "codex") + ": " + oneline(text))
                        msg_claude, back_text = poke_claude, text
                        # 既定モード: 停止ワードでループ終了。--gate があればその成功が条件。終わる前に Claude へ知らせる
                        if (not a.endless) and a.stop_side in ("codex", "both") and hit_stop(texts, stop_phrases):
                            ok_gate, gate_msg = gate_or_message(a, gate_state, cwd)
                            if ok_gate:
                                notify_loop_end(REVIEW_OK_POKE_CLAUDE, "合格", "合格は確定しているので exit 0 で終了します")
                                done_banner(rounds, "codex"); break
                            if gate_msg is None:
                                code = 6; break
                            msg_claude = back_text = gate_msg          # review passed, gate did not → back to Claude
                        # 通常のレビュー往復で合格が出なかった時: 人間待ちの宣言か、repo が進まない停滞なら止める。
                        # （合格＋ゲート失敗の差し戻しは Claude に直す点があるので数えない）
                        # 人間待ちの宣言は、合格の時と同じく止まる前に Claude へ知らせ、判断してほしい点を書き出させる
                        if (not a.endless) and msg_claude is poke_claude:
                            if (not ap) and human_required_phrases and hit_stop(texts, human_required_phrases):
                                blocked_reason = REVIEW_HR_REASON
                                code = EXIT_BLOCKED
                                notify_loop_end(REVIEW_HR_POKE_CLAUDE, "人間の判断待ち",
                                                f"人間の判断待ちとして exit {EXIT_BLOCKED} で終了します")
                                print_banner(review_hr_banner_lines("Codex", text, rounds, EXIT_BLOCKED)); break
                            if getattr(a, "stall_rounds", 0):
                                stall = advance_stall(stall, progress_fingerprint(cwd, ap))
                                if stall and stall[1] >= a.stall_rounds and not ap:
                                    blocked_reason = REVIEW_STALL_REASON
                                    code = EXIT_BLOCKED
                                    print_banner(review_stall_banner_lines(stall[1], rounds, EXIT_BLOCKED)); break
                                act = stall_step(stall) if ap else "forward"
                                if act == "repoked":
                                    continue
                                if act == "failed":
                                    print(c("warn", "│ ■ Codex への膠着打破の依頼を配達できず（poke失敗）。停止します。"), flush=True)
                                    print("\a", end="", flush=True); code = 4; break
                                if act == "force":
                                    print_banner(force_pass_banner_lines(text, rounds))
                                    stall = None
                                    ok_gate, gate_msg = gate_or_message(a, gate_state, cwd)
                                    if ok_gate:
                                        forced_pass = True
                                        done_banner(rounds, "codex"); break
                                    if gate_msg is None:
                                        code = 6; break
                                    msg_claude = back_text = gate_msg
                        # 連続モードの終端は task-list 分類が権威（メンテナーの決定 2026-08-24 §2）。Codex の終端
                        # sentinel（[AIPAIR_ALL_DONE]/[AIPAIR_HUMAN_REQUIRED]）は分類が一致した時だけ honor し、
                        # 着手可 [ ] が残る（READY）なら sentinel を無視して継続する（誤 sentinel で止めない）。
                        if a.endless:
                            # 判定・outcome 生成（終端 sentinel の honor/reject・no-progress・UNRESOLVED・
                            # reject 再poke 方針）は endless_flow.handle_endless_response へ集約（P2-5）。
                            # run() は outcome を《表示・exit code・poke・state 遷移》へ適用するだけ。
                            eo = handle_endless_response(
                                texts, all_done_phrases, human_required_phrases, pending_kind, np_state,
                                rounds, EXIT_BLOCKED, BLOCKED_HR_REASON, BLOCKED_NOPROGRESS_REASON,
                                classify_tasklist)
                            np_state = eo.np_state
                            if eo.log:
                                log(c("warn", eo.log))
                            if eo.kind == "all_done":
                                all_done_hit = True
                                done_banner(rounds, "codex", all_done=True); break
                            if ap and eo.kind == "no_progress":
                                # autopilot: 止めずに、停滞したタスクを `[!]` へ（1 回目は Claude に依頼、同じタスクで
                                # 2 回目は relay が task-list を直接保留化）→ 分類が進むのでループしない。
                                ident = eo.np_state[0]
                                np_state = None
                                if ident != UNRESOLVED and ident == np_escalated and tasklist.mark_blocked(
                                        a.task_list, cwd, ident,
                                        "autopilot: 進捗の無いまま繰り返し選ばれたため relay が保留化"):
                                    log(c("warn", f"◆ autopilot: relay が保留化しました → {ident.strip()}"))
                                    np_escalated = None
                                    sent = poke(panes["codex"], poke_codex_next,
                                                confirm=codex_poke_confirm(), busy_wait=bw)
                                    if not sent:
                                        print(c("warn", "│ ■ Codex への次タスク依頼を配達できず（poke失敗）。停止します。"),
                                              flush=True)
                                        print("\a", end="", flush=True); code = 4; break
                                    pending_kind = "next"
                                    rg.arm(sent)
                                    since = time.time(); state = "codex"; last_activity = time.time()
                                    continue
                                if ident == UNRESOLVED and np_escalated == UNRESOLVED:
                                    # どのタスクか同定できないまま 2 度目 → relay では保留化できない唯一の停止
                                    blocked_reason = eo.reason
                                    code = EXIT_BLOCKED
                                    print_banner(eo.banner); break
                                log(c("warn", "◆ autopilot: 停滞したタスクを `[!]` にするよう Claude に依頼"))
                                np_escalated = ident
                                msg_claude = autopilot_no_progress_poke_claude(
                                    None if ident == UNRESOLVED else ident,
                                    next_ask_phrases[0] if next_ask_phrases else "[AIPAIR_NEXT]")
                            elif eo.kind in ("human_required", "no_progress"):
                                blocked_reason = eo.reason
                                code = EXIT_BLOCKED
                                print_banner(eo.banner); break
                            if eo.kind == "reject_repoke":
                                # 誤 sentinel（分類 READY）: Claude へ送らず Codex に選択を再要求（未選択の
                                # タスクを着手させない）。poke 失敗は fail-closed で停止。
                                sent = poke(panes["codex"], poke_codex_next,
                                            confirm=codex_poke_confirm(), busy_wait=bw)
                                if not sent:
                                    print(c("warn", "│ ■ Codex への選択再要求を配達できず（poke失敗）。停止します。"),
                                          flush=True)
                                    print("\a", end="", flush=True); code = 4; break
                                pending_kind = "next"
                                rg.arm(sent)
                                since = time.time(); state = "codex"; last_activity = time.time()
                                continue
                            if eo.kind == "advance_next":
                                msg_claude = poke_claude_next
                            elif eo.kind == "review" and a.stop_side in ("codex", "both") and hit_stop(texts, stop_phrases):
                                stall = None
                                ok_gate, gate_msg = gate_or_message(a, gate_state, cwd)
                                if ok_gate:
                                    log("◆ " + c("ok", "Codex がレビュー合格") + " → Claude に次のタスクを促す")
                                    msg_claude = poke_claude_pass
                                elif gate_msg is None:
                                    code = 6; break
                                else:
                                    msg_claude = back_text = gate_msg
                            elif eo.kind == "review" and ap and getattr(a, "stall_rounds", 0):
                                # autopilot endless: タスク内のレビュー往復にも停滞の段を効かせる（通常モードと同じ）
                                stall = advance_stall(stall, progress_fingerprint(cwd, ap))
                                act = stall_step(stall)
                                if act == "repoked":
                                    continue
                                if act == "failed":
                                    print(c("warn", "│ ■ Codex への膠着打破の依頼を配達できず（poke失敗）。停止します。"), flush=True)
                                    print("\a", end="", flush=True); code = 4; break
                                if act == "force":
                                    print_banner(force_pass_banner_lines(text, rounds))
                                    stall = None
                                    ok_gate, gate_msg = gate_or_message(a, gate_state, cwd)
                                    if ok_gate:
                                        log("◆ autopilot: 強制合格 → Claude に次のタスクを促す")
                                        msg_claude = poke_claude_pass
                                    elif gate_msg is None:
                                        code = 6; break
                                    else:
                                        msg_claude = back_text = gate_msg
                        if max_rounds is not None and rounds >= max_rounds:
                            print(c("warn", f"│ ■ 最大 {max_rounds} 往復に到達。安全のため停止します。"), flush=True)
                            print("\a", end="", flush=True)
                            code = 3
                            break
                        # Claude がプラン承認ダイアログで停止中だと poke は物理的に届かない
                        # （ダイアログはリテラル入力をエコーしない）。その場合は Codex のレビューを
                        # 「Tell Claude what to change」経由で配達する（2026-07-20 実バグ:
                        # レビュー中に Claude がプランを提示 → poke 3連続失敗で relay 死亡）。
                        # 質問ダイアログ中も同様に poke は届かず、さらに poke の nonce（16進）の数字が
                        # 選択として解釈され画面が変わると「画面変化=配達成功」フォールバックが誤爆して
                        # Enter が飛ぶ（=選択肢を誤送信）リスクがある → ダイアログを断って（「Chat about this」か Esc）配達。
                        # 検知は自動操作の ON/OFF に関係なく行う: OFF（起動時から・版の再判定・schema）でも
                        # ダイアログ上へ poke に落とすと同じ誤送信が起きるため、その時は画面に触れず停止する。
                        dialog = detect_plan_dialog(panes["claude"])
                        qdlg = detect_question_dialog(panes["claude"])
                        back = decide_delivery_back(dialog, qdlg,
                                                    plan_allowed=bool(dialog) and allowed("plan"),
                                                    question_allowed=bool(qdlg) and allowed("question"))
                        delivered_back = True
                        new_probe = None
                        if back == "stop":
                            print(c("warn", f"│ ■ Claude が{'プラン承認' if dialog else '質問'}ダイアログで停止中ですが、"
                                            "ダイアログ経由でレビューを配達できません（自動操作 OFF／版の再判定で不可"
                                            "／「Tell Claude what to change」肢なし）。通常の poke はダイアログへ誤入力"
                                            "しうるため、画面には触れず停止します（ダイアログはそのまま・人間の判断が必要）。"),
                                  flush=True)
                            print("\a", end="", flush=True)
                            code = 5
                            break
                        if back == "plan_tell":
                            log("◆ " + c("claude", "Claude はプラン承認待ち")
                                + " → レビューを「Tell Claude what to change」経由で配達")
                            delivered_back = plan_feedback_to_claude(dialog, back_text, approve=False,
                                                                     watch=claude_watch())
                        elif back == "question_chat":
                            log("◆ " + c("claude", "Claude は質問ダイアログ表示中")
                                + " → ダイアログを断ってレビューを配達")
                            delivered_back = question_answer_to_claude(qdlg, back_text, watch=claude_watch())
                        else:  # back == "poke"（ダイアログ無し）
                            # Claude 宛: 画面バッジは信用しない（badge=False）。ログ未特定の
                            # 劣化時のみバッジにフォールバックし、その旨を可視化する
                            if tracked["claude"] is None:
                                dim("Claude ログ未特定 → 送信検証を画面バッジにフォールバック（信頼度低）")
                            new_probe = poke_claude_pane(msg_claude, confirm=claude_poke_confirm(),
                                                         badge=tracked["claude"] is None, busy_wait=bw)
                            if not new_probe:
                                print(c("warn", "│ ■ Claude への依頼を配達できず（poke失敗）。状態遷移せず停止します。"), flush=True)
                                print("\a", end="", flush=True)
                                code = 4
                                break
                        if not delivered_back:
                            print(c("warn", "│ ■ レビューの配達（Enter）を確認できず。状態遷移せず停止します。"
                                            "本文はコンポーザに残っています。"), flush=True)
                            print("\a", end="", flush=True)
                            code = 4
                            break
                        pending_kind = "review"
                        rg.arm(new_probe)
                        since = time.time(); state = "claude"; last_activity = time.time()
                    else:
                        if tracked["codex"]:
                            tracked["codex"] = refresh_codex_lock(tracked["codex"], cwd, panes["codex"])
                        if rg.noshow("codex"):
                            code = 4
                            break
                        wait_heartbeat("Codex")
                time.sleep(a.poll)
        except KeyboardInterrupt:
            discard_question_file(q_file)
            print("\n" + c("warn", f"│ ■ 中断しました（{rounds} 往復）。"), flush=True)
            set_pane_title(own, f"relay ■ 中断 / {rounds}往復")
            return 130
        discard_question_file(q_file)     # 回答前に停止した時も書き出しを残さない
        # 終了後もタイトルで結果が分かるようにする（走行中と区別がつかないと、
        # 何時間も前に終わった relay を「まだ回っている」と誤読する）
        reason = {0: "全タスク完了" if all_done_hit else ("強制合格" if forced_pass else "停止ワード"), 3: "キャップ到達",
                  4: "配達失敗", 5: "上限到達", 6: "停止ゲート失敗", 7: "schema不一致",
                  8: blocked_reason or BLOCKED_HR_REASON}.get(code, f"exit={code}")
        set_pane_title(own, f"relay ■ 終了({reason}) / {rounds}往復")
        return code
