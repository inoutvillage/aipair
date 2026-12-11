"""aipair-dialoglib — Claude の選択ダイアログ（プラン承認 / AskUserQuestion）の検出と応答
（D3 relay 分割・案A 増分5 = A5）。ダイアログ定数/正規表現もここに集約。relay を import しない
（relay への循環なし）。tmux/画面・ログ整形・ロガーは sibling package モジュールから通常 import し、
配達（press/paste_text/submit_enter）は dialog<->delivery 循環のため module import＋call-time 参照。
tests/relay-parsers.py で被覆。
"""
import glob
import os
import re
import subprocess
import time

from .logs import dim
from .loglib import make_fragment
from .tmuxlib import capture_pane, tmux
from . import deliverylib   # dialog <-> delivery cycle: import the module, use deliverylib.X at call-time

# ダイアログ経由（プランの修正依頼・質問への回答）で貼り付ける本文の上限。末尾に返答の言語の指示を足す側
# （review_protocol.with_claude_note）も同じ上限で本文を切り、指示が切り落とされないようにする。
DIALOG_PASTE_LIMIT = 4000


def dialog_on_screen(pane):
    """Claude の選択ダイアログ（プラン承認/AskUserQuestion）が表示中か。
    Enter 再打鍵の直前ガード専用 — 1回目の Enter が実は送信に成功していて、
    高速ターンがもうダイアログを出している場合、盲目の再打鍵は選択肢を
    誤確定するため（Codex ペインではどちらのマーカーも出ないので常に False）。"""
    try:
        cap = capture_pane(pane)
    except subprocess.CalledProcessError:
        return False
    return PLAN_QUESTION in cap or _footer_index(cap.splitlines()) is not None


# --- plan-approval dialog handling ------------------------------------------ #
PLAN_QUESTION = "Would you like to proceed?"


def newest_plan():
    files = glob.glob(os.path.expanduser("~/.claude/plans/*.md"))
    return max(files, key=os.path.getmtime) if files else None


def detect_plan_dialog(pane):
    """Parse Claude's plan-approval dialog from the pane, if currently shown.

    Option numbers are read from the screen (they vary across versions), so we
    match by label text. Returns {"tell", "yes", "yes_label", "plan"} or None.
    """
    try:
        out = capture_pane(pane)
    except subprocess.CalledProcessError:
        return None
    lines = out.splitlines()
    qi = next((i for i, l in enumerate(lines) if PLAN_QUESTION in l), None)
    if qi is None:
        return None
    tell = yes = yes_label = None
    for line in lines[qi + 1:]:
        m = re.match(r"\s*(?:❯\s*)?(\d+)\.\s+(.+?)\s*$", line)
        if not m:
            continue
        num, label = m.group(1), m.group(2)
        low = label.lower()
        if tell is None and "tell claude what to change" in low:
            tell = num
        if low.startswith("yes") and (yes is None or "bypass" in low):
            yes, yes_label = num, label
    if not (tell or yes):
        return None
    m = re.search(r"[^\s·]*\.claude/plans/[^\s]+\.md", out)
    plan = os.path.expanduser(m.group(0)) if m else newest_plan()
    return {"tell": tell, "yes": yes, "yes_label": yes_label, "plan": plan}


def send_plan_feedback(pane, dialog, text, approve, watch=None):
    """'Tell Claude what to change' → paste review → Enter (revise the plan)
    or shift+tab (approve with this feedback).
    watch: Claude ログの LogWatch。**本文送信（Enter/BTab）の直前にチェックポイントを
    置き直し**、それ以降の追記だけで成立を判定する（Codex レビュー指摘: tell 押下等の
    先行操作が書く行を証拠に数えない）。実測（過去ログ）では tell 経路の tool_result は
    `the user said:\\n<本文>` と送信後の本文を含む＝書かれるのは Enter 時点なので、
    成立条件は「tool_result 追記（解決）」または「本文断片の入力行追記」。
    None のときは画面バッジにフォールバック（ログ未特定時のみ・信頼度低）。"""
    deliverylib.press(pane, dialog["tell"])
    time.sleep(0.8)
    deliverylib.paste_text(pane, text[:DIALOG_PASTE_LIMIT])
    time.sleep(0.5)
    confirm = None
    if watch is not None:
        watch.reset()
        frag = make_fragment(text)
        confirm = lambda: watch.claude_resolved() or watch.claude_input(frag)
    if approve:
        # feedback付き承認は Shift+Tab。直前の paste バーストに吸収されると未承認の
        # まま relay が claude 待ちへ進み永久停止するため、ログ上の解決で成立を確認する
        # （Codex レビュー指摘）。BTab は通常コンポーザでは権限モード切替のため、
        # Enter と違い盲目の再打鍵は不可 — 失敗時は False を返して呼び出し元に
        # 停止させ、人に委ねる。
        deliverylib.press(pane, "BTab")
        deadline = time.time() + 7
        while time.time() < deadline:
            if confirm is not None:
                if confirm():
                    return True
            else:
                try:
                    cap = tmux("capture-pane", "-p", "-t", pane, capture=True).stdout
                except subprocess.CalledProcessError:
                    cap = ""
                if "esc to interrupt" in cap.lower():
                    return True
            time.sleep(0.5)
        dim("Shift+Tab 後に承認の成立を確認できず（吸収された可能性）")
        return False
    return deliverylib.submit_enter(pane, confirm=confirm, badge=confirm is None)


# --- AskUserQuestion dialog handling ----------------------------------------- #
# 画面の形は claude の版で変わる（どちらも実画面で確かめた）:
#   〜2.1.336: 見出し「☐ 好きな色」/ 選択肢 … 「3. Type something.」/ 罫線 /「4. Chat about this」/
#             最下行のフッター「Enter to select · ↑/↓ to navigate · Esc to cancel」。複数問のタブバーは
#             「← ☐ 好きな色  ☐ 好きな季節  ✔ Submit →」。
#   2.1.341〜: 見出し「Ask · 好きな色」/ 選択肢 … 「3. Type something else」/ フッター
#             「↑/↓ to navigate · enter to select · esc to cancel」（複数問は「←/→ to switch」が入る）。
#             「Chat about this」は無い。フッターの下に入力欄の上の罫線（右端にセッション名）が 1 行残る。
#             複数問のタブバーは「Ask  好きな色   好きな季節   Submit」で ☐/☒ が無く、今のタブは反転表示だけ。
# 「Type something」の自由入力の肢は両方の版にあり、許可のダイアログには無いので、質問ダイアログの目印に使う。
QUESTION_CHAT_LABEL = "chat about this"
QUESTION_TYPE_LABEL = "type something"
QUESTION_FOOTER = "Enter to select"   # 〜2.1.336 のフッターの書き出し（relay が名前を再公開している）
# 「Chat about this」が無い版で質問を断るキー。Esc でダイアログは「Declined to answer Claude's questions」として
# 閉じ、ログにはツールの拒否と「[Request interrupted by user for tool use]」が残って入力欄に戻る（2.1.345 で実測）。
# 回答はその後のユーザーメッセージとして送る＝「Chat about this」の時と同じ流れ。
QUESTION_DECLINE_KEY = "Escape"
QUESTION_DECLINE_WAIT = 5.0   # Esc の後、ダイアログが閉じるのを待つ上限（秒）


_OPT_RE = re.compile(r"\s*(?:❯\s*)?(?:[☐☒✔]\s*)?(\d+)\.\s+(.+?)\s*$")


_SEP_RE = re.compile(r"^\s*─{4,}\s*$")
_BORDER_RE = re.compile(r"^\s*─{4,}")   # 罫線（右端にセッション名などの文字が入ることがある）


def _footer_index(lines):
    """質問ダイアログのフッター行の位置（lines の添字）。末尾の空行と罫線を飛ばした最後の行がフッターの時だけ
    返し、それ以外は None。フッターはダイアログが出ている間だけ画面の底にあり、ふだんの画面は入力欄や状態の
    行で終わるので、会話に貼られたダイアログ風の文字では反応しない。"""
    i = len(lines) - 1
    while i >= 0 and (not lines[i].strip() or _BORDER_RE.match(lines[i])):
        i -= 1
    if i < 0:
        return None
    low = lines[i].strip().lower()
    if low.startswith(QUESTION_FOOTER.lower()) or ("enter to select" in low and "esc to cancel" in low):
        return i
    return None


def _question_options(lines, upto):
    """lines[:upto] の番号付きの行を (添字, 番号, 種類) で返す。種類は chat / type / option。"""
    out = []
    for i in range(upto):
        m = _OPT_RE.match(lines[i])
        if not m:
            continue
        low = m.group(2).lower()
        kind = "chat" if QUESTION_CHAT_LABEL in low else "type" if QUESTION_TYPE_LABEL in low else "option"
        out.append((i, m.group(1), kind))
    return out


def detect_question_dialog(pane):
    """Parse Claude's AskUserQuestion (選択式質問) dialog from the pane, if shown.

    目印: 画面の底のフッター（_footer_index）＋ 番号付きの選択肢が 1 つ以上 ＋ 回答の送り口。送り口は版で違う:
      - 「Chat about this」の肢がある版（〜2.1.336）→ {"chat": "<その番号>"}（番号は選択肢の数で動くので画面から読む）
      - 無い版（2.1.341〜）は「Type something」の肢で質問ダイアログと見分け → {"chat": None, "decline": "Escape"}
        （send_question_answer が Esc で断ってから回答を送る）
    プランのダイアログが出ている時は None。Returns dict or None.
    """
    try:
        out = capture_pane(pane)
    except subprocess.CalledProcessError:
        return None
    if PLAN_QUESTION in out:
        return None
    lines = out.splitlines()
    fi = _footer_index(lines)
    if fi is None:
        return None
    opts = _question_options(lines, fi)
    chat = next((num for _i, num, kind in opts if kind == "chat"), None)
    has_type = any(kind == "type" for _i, _n, kind in opts)
    has_opt = any(kind == "option" for _i, _n, kind in opts)
    if chat and has_opt:
        return {"chat": chat}
    if has_type and has_opt:
        return {"chat": None, "decline": QUESTION_DECLINE_KEY}
    return None


# タブバーの始まりの行。単問の見出し「Ask · 好きな色」はバーではない（「Ask」の後が空白 2 つ以上の時だけ）
_TAB_BAR_START_RE = re.compile(r"\s*(?:←|Ask\s{2,}\S)")


def _tab_bar(lines, upto):
    """複数問のタブバーの行の範囲 (始まり, 終わり) を lines[:upto]（最初の選択肢より上）から探す。無ければ None。
    バーは「Submit」で終わる行まで（〜2.1.336 は「✔ Submit →」）。幅の狭い画面では 2 行以上に折り返すので
    （実画面: 幅 60 で「Ask  見出し1   見出し2   見出し3」/「 見出し4   Submit」）、始まりの行（「Ask」か「←」で
    始まる。_TAB_BAR_START_RE）を少し上までさかのぼって探す。"""
    for j in range(upto - 1, -1, -1):
        s = lines[j].strip()
        if not s.rstrip("→ ").endswith("Submit") or _OPT_RE.match(lines[j]):
            continue
        for i in range(j, max(j - 4, -1), -1):
            if _TAB_BAR_START_RE.match(lines[i]):
                return i, j
        return (j, j) if any(ch in s for ch in "☐☒✔") else None
    return None


def _tab_total(out):
    """複数問のタブバーから総問数を読む（単問・読めない時は 1）。"""
    lines = out.splitlines()
    fi = _footer_index(lines)
    opts = _question_options(lines, len(lines) if fi is None else fi)
    span = _tab_bar(lines, opts[0][0]) if opts else None
    if span is None:
        return 1
    bar = "   ".join(l.strip() for l in lines[span[0]:span[1] + 1])   # 折り返しの継ぎ目も見出しの区切りにする
    if any(ch in bar for ch in "☐☒"):
        return bar.count("☐") + bar.count("☒")
    return max(len(re.split(r"\s{2,}", bar)[1:-1]), 1)        # 「Ask  見出し1   見出し2   Submit」


def _question_block(out):
    """キャプチャ画面から現在表示中の質問ブロック（質問文＋選択肢）を1行テキストで抽出。
    質問のタブでない画面（複数問の最後の「Submit answers / Cancel」の確認画面など）は None。"""
    lines = out.splitlines()
    footer_i = _footer_index(lines)
    if footer_i is None:
        return None
    opts = _question_options(lines, footer_i)
    if not any(kind in ("chat", "type") for _i, _n, kind in opts):
        return None
    opt_is = [i for i, _n, _k in opts]
    chat_i = next((i for i, _n, kind in opts if kind == "chat"), footer_i)
    # タブバーの直後から。単問でバーが無ければ質問文の直前の罫線から
    span = _tab_bar(lines, min(opt_is[0], chat_i))
    if span is not None:
        start = span[1] + 1
    else:
        seps = [i for i in range(opt_is[0]) if _SEP_RE.match(lines[i])]
        start = (seps[-1] + 1) if seps else max(0, opt_is[0] - 4)
    block = [l for l in lines[start:chat_i]
             if l.strip() and not _SEP_RE.match(l)
             and QUESTION_TYPE_LABEL not in l.lower() and l.strip() != "Submit"]
    text = " ".join(" ".join(l.split()) for l in block).strip()
    return text or None


def scrape_questions(pane):
    """タブ移動（→）で呼び出し1回分の全質問ブロックを画面から収集する。

    未回答の AskUserQuestion tool_use はセッション jsonl に書かれない（回答後に
    初めて追記される — 2026-07-23 実測）ため、全質問の完全ソースは画面のみ。
    画面には現在の1問しか出ないが、タブバーが総問数を示し（_tab_total）、→ は選択を
    確定しない非破壊キーなので、1問ずつ送って読む。単問（タブバー無し）は移動なし。"""
    blocks = []
    stagnant = 0
    for _ in range(12):  # 最大4問 + 再読リトライ分の安全マージン
        try:
            out = capture_pane(pane)
        except subprocess.CalledProcessError:
            break
        block = _question_block(out)
        if block and block not in blocks:
            blocks.append(block)
            stagnant = 0
            if len(blocks) >= _tab_total(out):
                break
            # 新しいタブを読めた時だけ → を押す。stale 画面で重ね押しすると
            # タブを飛ばして質問を取りこぼすため、切替待ちは押さずに再読する
            deliverylib.press(pane, "Right")
            time.sleep(0.6)
        else:
            stagnant += 1
            if stagnant >= 4:
                break
            time.sleep(0.5)
    return blocks


def send_question_answer(pane, qdlg, text, watch=None):
    """質問ダイアログを断って入力欄に戻し → 回答本文をペースト → Enter。

    断り方は detect_question_dialog が読んだ版ごとの送り口:
      - 「Chat about this」の番号を押す（〜2.1.336。実測 2026-07-23: ダイアログは即座に「User declined to
        answer questions」として解決しコンポーザへ戻る）
      - Esc を押す（2.1.341〜。「Declined to answer Claude's questions」で閉じてコンポーザへ戻る）。
        Esc は、ダイアログが消えた後の動いている Claude に届くと、その作業を止めてしまう。人がダイアログに
        答えた等で消えていないかを押す直前に画面で確かめ直し、消えていれば何も押さずに False を返す。
        押した後は、ダイアログが閉じたのを確かめてからペーストする（閉じなければ False）。人が自由入力の欄に
        打ちかけている間はフッターが「enter to submit」に変わり、ダイアログとして検出されないので Esc は押さない。
    回答は後追いのユーザーメッセージとしてペースト送信する（Claude は回答を読んで続行する）。
    操作列は send_plan_feedback と同型。"""
    if qdlg.get("chat"):
        deliverylib.press(pane, qdlg["chat"])
    else:
        if not detect_question_dialog(pane):
            dim("質問ダイアログが画面から消えている（人が答えた等）→ 動いている Claude を止めないよう、"
                "Esc も回答も送らずに中止")
            return False
        deliverylib.press(pane, qdlg.get("decline") or QUESTION_DECLINE_KEY)
        # 閉じないまま（未知の状態）ペーストすると、回答の数字が選択肢として打たれる → 閉じたのを確かめてから送る
        deadline = time.time() + QUESTION_DECLINE_WAIT
        while detect_question_dialog(pane):
            if time.time() > deadline:
                dim("Esc を押しても質問ダイアログが閉じない → 回答はペーストせずに中止")
                return False
            time.sleep(0.3)
    time.sleep(0.8)
    # chat 押下で decline の tool_result が先に書かれる（実測）ため、チェックポイントを
    # ここで置き直し、以降の「本文の入力行」（user 文字列 or queue-operation）だけを
    # Enter の証拠にする。None のときは画面バッジにフォールバック（信頼度低）。
    confirm = None
    if watch is not None:
        watch.reset()
        frag = make_fragment(text)
        confirm = lambda: watch.claude_input(frag)
    deliverylib.paste_text(pane, text[:DIALOG_PASTE_LIMIT])
    time.sleep(0.5)
    return deliverylib.submit_enter(pane, confirm=confirm, badge=confirm is None)
