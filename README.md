# aipair — Claude Code × Codex CLI, side by side in tmux

> **Overview (English).** `aipair` launches **Claude Code** and **OpenAI Codex CLI** in the same working
> directory as two tmux panes, plus a third "bridge" pane that merges both transcripts live. Each agent can
> read the other's conversation (`peer`), and an optional relay (`aipair loop`) makes them review each other's
> work autonomously until a stop phrase appears. A one-shot installer and a Claude Code skill
> (`/aipair-setup`) set everything up interactively, including tmux.
>
> **Quick start** — `main` is the **development** line (newest changes, ahead of the latest release);
> the **stable** version is the latest release tag (`v0.1.0`). Pick one to clone, then run the same installer.
> ```bash
> git clone https://github.com/inoutvillage/aipair && cd aipair            # development (main)
> #  stable release instead:  git clone --branch v0.1.0 https://github.com/inoutvillage/aipair && cd aipair
> ./aipair-install.sh --check          # diagnose: OS, tmux >= 3.1, python3 >= 3.8, claude, codex, PATH …
> ./aipair-install.sh                  # install to ~/.local/bin (+ notice blocks, skills, smoke test)
> #   add --install-tmux to let it install tmux (uses sudo unless root / brew)
> #   or, inside this directory:  claude  →  /aipair-setup   (interactive, asks before anything that needs sudo)
> cd /path/to/your/project && aipair   # claude ┃ codex / bridge  (normal permission prompts)
> #   aipair loop --unsafe                # unattended review loop (needs permission-bypass)
> ```
> Requirements: tmux ≥ 3.1, python3 ≥ 3.8 (stdlib only), `claude`, `codex`, a UTF-8 locale.
> ⚠ **Safe by default.** Plain `aipair` starts each agent with its **normal permission prompts**.
> Permission-bypass (`claude --dangerously-skip-permissions`, `codex --dangerously-bypass-approvals-and-sandbox`)
> is opt-in via `--unsafe` (or `AIPAIR_UNSAFE=1`), and **`aipair loop` requires it** (the relay can't answer
> prompts). `AIPAIR_CLAUDE_FLAGS` / `AIPAIR_CODEX_FLAGS` set the flags for interactive launch (empty = none),
> but under `aipair loop` the bypass flags are always present and **cannot be removed** (yours are appended). Tested on Linux
> (WSL2 / AlmaLinux, Ubuntu and Arch containers); **macOS is untested**. The rest of this README is in Japanese.

---

`aipair` 一発で **Claude Code** と **Codex CLI** を同じ作業ディレクトリに並べて tmux 起動し、
互いの会話ログを参照しあえるようにするツール一式。下段の「bridge」ペインで両者の会話を
時系列マージしてライブ表示するので、人間も会話の流れを俯瞰できる。

```
┌───────────────┬───────────────┐
│    claude     │     codex     │   ← 2エージェント（同じ cwd）
├───────────────┴───────────────┤
│  bridge: peer-log both --watch │   ← 両者の会話をマージしてライブ表示（人間用）
└───────────────────────────────┘
```

すべてグローバル（`~/.local/bin`）に置き、ログは作業ディレクトリ単位で扱うので、
**どのプロジェクトでも同じコマンドが動く。**

---

## 目次

1. [必要環境](#必要環境)
2. [インストール](#インストール)（`aipair-install.sh` ／ `/aipair-setup` スキル）
3. [構成ファイル](#構成ファイル)
4. [使い方](#使い方)
5. [自走ループ（相互レビュー）](#自走ループ相互レビュー)
6. [仕組み](#仕組み)
7. [トラブルシュート](#トラブルシュート)
8. [カスタマイズ](#カスタマイズ)
9. [テスト・CI](#テストci)
10. [制約・既知の限界](#制約既知の限界)
11. [セキュリティ](#セキュリティ)
12. [ライセンス](#ライセンス)

---

## 必要環境

| 必要 | 最小 | 検証済みバージョン（2026-12-04 実測） | 備考 |
|---|---|---|---|
| `tmux` | **≥ 3.1** | 3.2a | `split-window -l 30%`（割合指定）が 3.1 から。Ubuntu 20.04 の 3.0a は不可 |
| `python3` | **≥ 3.8** | 3.9.25 | `peer-log` / `aipair-relay` の本体。**標準ライブラリのみ**（pip 不要） |
| `claude` | — | 2.1.336 | Claude Code CLI（`npm install -g @anthropic-ai/claude-code`、要ログイン） |
| `codex` | — | 0.174.0 | OpenAI Codex CLI（`npm install -g @openai/codex`、要ログイン） |
| ロケール | UTF-8 | `en_US.UTF-8` | 停止ワード（日本語）や罫線を扱うため。非 UTF-8 だとインストーラが `[warn]` |

- 検証した OS: **WSL2（AlmaLinux 9.7 / dnf）**、**Ubuntu 24.04 コンテナ（apt）**、**Arch Linux コンテナ（pacman）**。
  **macOS（brew）は実機未検証**（GNU 固有のコマンドは使っていないが、動作保証はしない）。
- Windows ネイティブ（非 WSL）は対象外。

---

## インストール

### 方法 A: `aipair-install.sh`（冪等・非対話）

**Stable か Development かを選んで clone する。** `main` は **開発版（development）** で、最新の修正・機能が入るが**未リリース**（最新タグより先）。**安定版（stable）が必要なら最新リリースタグ**（現在 `v0.1.0`）を clone する。どちらも同じ `aipair-install.sh` で導入する（インストーラの手順は同一）。リリースは git タグ `v<version>`、変更履歴は [CHANGELOG.md](CHANGELOG.md)。

```bash
git clone https://github.com/inoutvillage/aipair && cd aipair    # 開発版（development, main）: 最新の変更
#   安定版（stable）なら:  git clone --branch v0.1.0 https://github.com/inoutvillage/aipair && cd aipair
./aipair-install.sh --check                 # 診断のみ（無変更）。KEY=VALUE で状態を出力
./aipair-install.sh                         # 導入（sudo は一切使わない。tmux が無ければ案内して exit 3）
./aipair-install.sh --install-tmux          # tmux の導入を明示的に許可（root なら sudo 無し、非 root は sudo <pkg> install tmux）
./aipair-install.sh --vscode-tasks <dir>    # 併せて <dir>/.vscode/tasks.json を配置（既存があれば上書きしない）
./aipair-install.sh --no-global-instructions # グローバル AI 指示への注入をスキップ（AIPAIR_NO_GLOBAL_INSTRUCTIONS=1 でも可）
```

やること（各ステップを `[ok]` / `[skip]` / `[warn]` / `[fail]` の 1 行で必ず出力。無言で飛ばす経路はない）:

1. OS / パッケージマネージャ（`dnf` / `apt` / `pacman` / `brew`）の判定
2. `tmux` の有無と版（≥ 3.1）。無ければ導入コマンドを表示して **exit 3**（`--install-tmux` 時のみ導入）
3. `python3`（≥ 3.8）/ `claude` / `codex` の有無。欠けていれば導入手順を案内して **exit 3**
4. ロケールが UTF-8 でなければ `[warn]`
5. `bin/` の CLI 一式（`aipair` / `peer` / `aipair-relay` / `peer-log` と、共有コードの `aipairlib/` パッケージ）を **`~/.local/bin` にコピー**（差分があるときだけ上書き。上書き前に `*.bak-<timestamp>` を残す）＋ `chmod +x`。
   配置後に `aipair-relay --help` 等が動くことを確認（同一ディレクトリ依存の検証）
6. スキル 2 つを `~/.claude/skills/aipair-setup/` `~/.claude/skills/aipair-relay/` にコピー（同じ退避ルール）
7. `~/.local/bin` が PATH に無ければ、追記すべき 1 行を表示して `[warn]`（rc ファイルは**書き換えない**）
8. **周知ブロック**を `~/.claude/CLAUDE.md` と `~/.codex/AGENTS.md` に入れる（下記）。**`--no-global-instructions`（または `AIPAIR_NO_GLOBAL_INSTRUCTIONS=1`）で注入をスキップ**できる（既存ブロックは非破壊で残す）
9. （任意）`--vscode-tasks <dir>`
10. **疎通確認**: 一時ディレクトリで `aipair` を起動（`--version` フラグで TUI は立てない）→ tmux セッションと 3 ペインができることを確認 → 停止

#### 周知ブロック（`~/.claude/CLAUDE.md` / `~/.codex/AGENTS.md`）

両エージェントに「`peer` で相手のログを読める」ことを教える英語のブロックを、
`<!-- aipair:start -->` 〜 `<!-- aipair:end -->` で囲んで**末尾に追記**する（正本: `templates/claude-md-block.md` / `templates/codex-agents-block.md`）。

- **再実行は既存ブロックを置換**する（二重追記しない）。同じ内容なら `[skip]`（ファイルに触らない）
- 書き換え前に `<file>.aipair-bak-<timestamp>` を作る
- 書き込み後に「ブロックを除いた残りが元ファイルとバイト一致」を検証し、一致しなければバックアップから復元して `[fail]`
- マーカーが片方しか無い／複数組ある場合は壊れた状態に重ねず `[fail]` で停止（手で直してから再実行）
- ファイルが無ければ新規作成（`~/.codex/` も作る）

#### 終了コード

| code | 意味 |
|---|---|
| 0 | 成功（`[warn]` を含むことがある） |
| 1 | 失敗（理由は stderr。ファイル配置・ブロック書き込み・疎通確認のいずれか） |
| 2 | 引数エラー |
| 3 | 依存不足で中断（導入手順を表示済み。何も配置していない）。`--check` も依存不足なら 3 を返す（出力は全部出す） |

### 方法 B: `/aipair-setup` スキル（対話形式）

clone 直後のディレクトリで `claude` を起動し、`/aipair-setup` と打つ（または「aipair をセットアップして」）。
スキルは `aipair-install.sh --check` で診断 → 表で報告 → **不足分だけ**を 1 件ずつ承認を取って導入 → 疎通確認の結果を報告する。
**sudo が要る操作（tmux 導入）は、実行するコマンドを原文で提示してから承認を取る**。`~/.claude/CLAUDE.md` や rc ファイルをスキルが直接編集することはない（すべてインストーラ経由）。
claude / codex / python3 が無い場合は導入手順を案内して終了する（スキルが代わりに入れない）。

### WSL2 の場合

Windows の VS Code（Remote-WSL でない、Windows フォルダとして開く運用）から起動するには、
`templates/vscode-tasks.json` をプロジェクトの `.vscode/tasks.json` に置く（`--vscode-tasks <dir>` で配置できる）。
タスクは `"command": "wsl.exe -e bash -ic '…'"` ＋ `"options": { "cwd": "${workspaceFolder}" }` の形で、
**wsl.exe が起動元の作業フォルダ（Windows パス）を WSL の作業ディレクトリに変換**するため、無修正で他プロジェクトに流用できる
（空白・日本語を含むパスでも可）。
（`type:shell` は **PowerShell 経由**で実行されるため、`$(wslpath …)` のような入れ子引用符・`$()`・バックスラッシュ Windows パスは PowerShell に壊される。
この形はそれらを一切使わず回避する。）Linux ネイティブ / macOS で VS Code から使う場合は `wsl.exe -e bash -ic` の部分を `bash -ic` に書き換える。

`args` を使わず `command` 1 本の文字列にしているのは、**`.vscode/tasks.json` を読み込む他のエディタ（Zed など）でも同じコマンドが走るようにするため**。
Zed は `command` と `args` を引用符なしで連結して PowerShell に渡すので、`args` に `"aipair loop --unsafe"` と書くと bash には `aipair` だけが渡り、
**エラーにならずに別の動作をする**（例: 停止タスクが起動 / 再アタッチになる）。タスクを足す時も同じ形で書き、
内側のコマンドに `'` `"` `$` を含めない（含める場合は PowerShell の引用規則に合わせる）。

---

## 構成ファイル

| パス | 役割 |
|---|---|
| `~/.local/bin/aipair` | tmux 3 ペイン起動ランチャ（サブコマンドあり） |
| `~/.local/bin/aipair-codex` | Codex ペインで codex を起動する薄いラッパー（codex 0.158+ で `--no-daemon` を付ける。下の「仕組み」） |
| `~/.local/bin/peer-log` | 指定 cwd の Claude/Codex セッションを抽出・整形・ライブ追従（既定は最新。aipair 起動時は環境の pin でそのペアのセッションに固定） |
| `~/.local/bin/peer` | `$AI_PEER` を見て *相手* のログを表示する短縮版（aipair 起動時は起動したペアの相手セッションに固定＝同じ cwd に別セッションがいても混線しない） |
| `~/.local/bin/aipair-relay` | 自走ループの Watcher（ターン完了を検知 → 相手ペインへ自動ポーク） |
| `~/.local/bin/aipair-relay-here` | 走行中のペアに relay を 1 本だけ点火する（どのペインからでも） |
| `~/.local/bin/aipairlib/` | 共有コードの Python パッケージ（`relay` / `peerlog` / `corelib` / `loglib` / `tmuxlib` / `deliverylib` / `dialoglib` / `logs`）。`aipair-relay`・`peer-log` はこれを import する薄い entrypoint（#7） |
| `~/.claude/skills/aipair-setup/` | 対話型セットアップ（Claude Code スキル） |
| `~/.claude/skills/aipair-relay/` | Claude から relay をオンデマンド点火するスキル |
| `~/.claude/CLAUDE.md` | 末尾に周知ブロック。Claude に `peer` の使い方を周知（全セッションで読まれる） |
| `~/.codex/AGENTS.md` | Codex に同様に周知（グローバル読込） |
| `<project>/.vscode/tasks.json` | VS Code「Tasks: Run Task」から起動（WSL2 向けテンプレ。Zed も同じファイルを読む）。**無修正で全プロジェクト共通** |

🔒 **配置先は `~/.local/bin` 固定**: `aipair-relay-here` が `$HOME/.local/bin/aipair-relay` を参照し、
`aipair-relay`・`peer-log` は薄い entrypoint で、**同じディレクトリの `aipairlib/` パッケージ**（`relay`／`peerlog`／`corelib`／`loglib`／`tmuxlib`／`deliverylib`／`dialoglib`／共有 `logs`）を通常 import する（#7 で `SourceFileLoader`＋属性注入から通常 package へ移行）。
個別に symlink を張ったり別ディレクトリへ分散させたりしないこと（インストーラはコピーで一括配置する）。

---

## 使い方

### 1. コマンドラインから

```bash
aipair                 # カレントディレクトリで起動（既存セッションがあれば再アタッチ）
aipair <dir>           # 指定ディレクトリで起動
aipair loop   [dir]    # 相互レビューの自走ループ（→「自走ループ」節）
aipair attach [dir]    # アタッチのみ（未起動ならエラー）
aipair status [dir]    # claude/codex/bridge の各ペインと稼働/idle を表示
aipair stop   [dir]    # セッション停止
aipair name   [dir]    # tmux セッション名を表示
```

セッション名は `aipair-<ディレクトリ名>-<正規化パスの sha1 先頭 12 桁>`（例: `…/my-project` → `aipair-my-project-1a2b3c4d5e6f`。正規化 = symlink 解決 + 大小文字を区別しない FS（WSL の `/mnt/*`。macOS の APFS も同じ扱いだが未検証）ではディスク上の綴りに統一。`/mnt/d/Work` と `/mnt/d/work` は同じ名前になる）。同名のセッションが**別ディレクトリ**のものだった場合（hash collision）は attach / stop せずエラー終了する。同名ディレクトリが別の場所にあっても衝突しない。 起動時に claude/codex/bridge の**ペイン id をセッションオプション**（`@aipair-claude-pane` / `@aipair-codex-pane` / `@aipair-bridge-pane`）へ保存し、relay と `aipair status` はタイトルやコマンド名の推測ではなくこの記録でペインを特定する（Codex は `node` として動きタイトルも上書きされるため）。旧形式 `aipair-my-project`（ハッシュ無し）で動いている既存セッションは、**同じディレクトリのもの**に限り `attach` / `stop` / `name` が自動で引き継ぐ。

**安全側が既定**: 素の `aipair` は各エージェントを**通常の許可プロンプト付き**で起動する。
権限バイパス（`claude --dangerously-skip-permissions` ／ `codex --dangerously-bypass-approvals-and-sandbox`）は
`--unsafe`（または `AIPAIR_UNSAFE=1`）で opt-in。**`aipair loop` は必須**（relay が許可プロンプトに答えられないため）。
起動フラグは `AIPAIR_CLAUDE_FLAGS` / `AIPAIR_CODEX_FLAGS` で指定（対話起動は全体差し替え・空でフラグ無し／**`aipair loop` は危険フラグ除去不能で指定分は追記**。下の「カスタマイズ」）。

> ⚠️ **`--unsafe` 使用時の注意**: `--unsafe`（および必須の `aipair loop`）では、両エージェントが
> **許可確認なしでコマンド実行・ファイル編集**を行う。信頼できる作業ディレクトリでだけ使うこと。
> 素の `aipair`（既定）は通常の許可プロンプト付きなので、この注意は当てはまらない。

#### 起動時の選択（会話の再開・Remote Control）

`aipair` / `aipair loop` が**新しくペアを作る時**は、端末で次を聞いてから起動する（Enter は `[ ]` 内の既定＝今までと同じ起動）。

```text
aipair: 起動のしかたを選んでください（Enter で [ ] 内の既定）
  Claude: 1) 新しい会話  2) 最新の会話を再開（10/09 17:40） [1]:
  Codex:  1) 新しい会話  2) 最新の会話を再開（10/09 17:37） [1]:
  Remote Control（Claude）: 1) オフ  2) オン（名前は自動）  3) オン（名前を入力） [1]:
```

- **最新の会話** = そのディレクトリの会話のうち最終更新が一番新しいもの（履歴を選ぶ機能ではない）。非対話のもの（`claude -p` / `codex exec`）と、**今ほかのプロセスが使っている会話**は除く（後者は `/proc` のある環境だけ）。再開できる会話が無い側は聞かずに新しい会話で起動する。
- 再開は Claude が `claude --resume <id>`、Codex が `codex resume <id>`（`aipair-codex` 経由なので `--no-daemon` も付く）。どちらも同じログに追記されるので、`peer` と relay はそのまま追跡する。
- Remote Control は Claude を `--remote-control [名前]` 付きで起動する（claude.ai へのログインが必要。Codex には無い機能）。`-` で始まる名前は使えない。
- 聞くのは**標準入力と標準エラーが端末の時だけ**。再アタッチ・`AIPAIR_DRY_RUN`・端末の無い起動では聞かず、下の環境変数（未設定なら 新しい会話 / 新しい会話 / オフ）で決まる。環境変数で決めた項目は聞かない。入力が途中で終わったら（Ctrl-D）何も作らずに中止する。

### 2. VS Code / Cursor / Antigravity から（WSL2）

`Ctrl+Shift+P` →「**Tasks: Run Task**」→ タスクを選択。
メインタスクは既定ビルドなので `Ctrl+Shift+B` でも一発起動できる（テンプレ: `templates/vscode-tasks.json`）。

| タスク | 動作 |
|---|---|
| 🤝 起動 / 再アタッチ | `aipair`（claude ┃ codex ／ 下段 bridge） |
| 🔁 相互レビュー・ループ | `aipair loop`（自走。Codex が `[AIPAIR_REVIEW_OK]` で停止） |
| ⚡ relay 強制再点火（版無視） | `aipair-relay-here --endless --max-rounds 100 --allow-untested-dialogs`（**起動済みペア**へ endless で張り直す。tmux 外（VS Code）でも cwd から対象ペアを自動解決＝`aipair name <cwd>` へ委譲し `@aipair-dir` で逆検証。CLI 版差でも `--allow-untested-dialogs` でプラン/質問の自動操作を継続＝未検証版では誤操作リスクあり） |
| 🔄 relay 再点火（非endless・版無視） | `aipair-relay-here --no-endless --allow-untested-dialogs`（**起動済みペア**へ**非 endless**（単発・stop ワードで終了）で張り直す。プラン/質問リレーを版差でも継続。endless が要らない単発レビュー向け） |
| 📜 統合ログ（bridge）だけ表示 | `peer-log both --watch`（アタッチせず会話を俯瞰） |
| 🛑 停止 | `aipair stop` |
| 🤖 claude 単体 / 🤖 codex 単体 | tmux 無しで片方だけ（`peer` 参照可） |

### 3. 相手のログを読む（各エージェントが叩く）

```bash
peer                       # 相手の最近の会話（aipair が AI_PEER を claude↔codex に設定）
peer --watch               # 相手をライブ追従
peer-log codex             # 明示指定（claude / codex / both）
peer-log both              # 両者を時系列マージ
peer-log codex --last 60   # 履歴を多めに（既定 40 件）
peer-log claude --tools    # ツール操作（Bash 実行など）も含める
peer-log codex --full      # セッション全体
```

`peer-log` の主なオプション: `--dir DIR`（既定 cwd）・`--last N`・`--full`・`--tools`・`--watch`・`--no-color`。

> **ペア相手への固定**: `aipair` は起動時に相手セッションを pin する。
> - **Claude は厳密**: 固定の `--session-id <uuid>` で起動し、ログは `<uuid>.jsonl` に確定する。
>   同じ作業ディレクトリで別の Claude が動いていても、`peer` はそのペアの Claude だけを読む。
> - **Codex はプロセス実体で固定**（Codex に session-id 指定フラグが無いため）: aipair は Codex ペインを
>   記録し、`peer` は**そのペインのプロセスが「今まさに開いている」rollout ファイル**を `/proc` から解決
>   して読む（fd = 実体そのものなので、同じ cwd で別 Codex が何個動いていても混線しない・厳密）。
>   `/proc` や tmux が無い環境（例: macOS）やプロセス特定前は、**起動時刻（高精度 epoch）以降に開かれた
>   最古の rollout**へ自動フォールバックする（起動前の別 Codex は除外。この経路の残る曖昧さは「起動直後の
>   同一 cwd での並行起動」のみ）。
> - pin は環境変数 `AIPAIR_CLAUDE_SESSION` / `AIPAIR_CODEX_SINCE` で運ぶ（通常は自動。明示指定は検証され、
>   UUID / 数値でなければ起動を拒否＝不正値でのセッション混線を防ぐ）。下の表参照。
> - aipair 外で素の `peer-log` を使う場合は pin が無いので従来どおり「その cwd の最新セッション」を読む。

---

## 自走ループ（相互レビュー）

`aipair loop` で Claude と Codex が**交互に自動で会話**します（Watcher = `aipair-relay`）。

1. 起動後、**Claude ペインに最初の依頼を入力**（例「○○を実装して」）
2. Claude が実装完了（`end_turn`）→ relay が Codex に自動ポーク「`peer` で読んでレビューして」
   - Claude が**サブエージェントの完了待ち**でターンを終えた時は、まだ完了と数えない（「[サブエージェントの完了待ち](#サブエージェントの完了待ち)」）
3. Codex がレビュー完了（`task_complete`）→ relay が Claude に自動ポーク「`peer` で読んで修正して」
4. 2–3 を繰り返し、**Codex の最終回答が先頭行に停止 sentinel `[AIPAIR_REVIEW_OK]` を単独で出したら自動停止**（最大 20 往復で打ち切り）
   - 判定はターンの**最終メッセージの先頭行が sentinel と完全一致**した時のみ（ターン途中の進捗ナレーションは見ない。
     制御信号は専用 sentinel に分離し、否定文・引用・文中言及での誤停止を防ぐ）
   - 止まる前に relay は **Claude に「レビュー合格・ループ終了」を知らせ**、Claude は「レビューOKを受け取ったのでタスクを完了します」と
     返して終わる（Claude の画面だけ見ていても、Codex がまだレビュー中か、もう終わったかが分かる）。Claude がダイアログを表示中の時は
     画面に触れずに知らせを省き、知らせを届けられなかった時もその旨を relay ペインに表示する。どちらの場合も合格は確定なので exit 0
5. **人間の判断待ちで止まる**: 残る指摘が人間の判断事項（仕様・方針の選択、ユーザーが裁定済みの事項、本番操作・課金など）で
   コード修正では解決しない時は、Claude / Codex のどちらかが先頭行に `[AIPAIR_HUMAN_REQUIRED]` を単独で出し、relay は **exit 8**
   で停止する（判断を伝えてから `aipair-relay-here` で再点火）。Codex が出した時は、止まる前に relay が **Claude に
   「残りは人間の判断事項・ループ終了」を知らせ**、Claude は人間に判断してほしい点を箇条書きにまとめて終わる（ダイアログ表示中・
   届けられなかった時の扱いは合格の時と同じで、どちらも exit 8 のまま。Claude が出した時は Claude 自身が分かっているので知らせない）。合図が出なくても、**合格が出ないまま repo（HEAD と作業ツリー）が
   `--stall-rounds`（既定 3）往復続けて変わらなければ exit 8（進捗なし）**で止まる（git 管理外の dir では働かない。`0` で無効）。
   以前は「ユーザー判断待ち・修正なし」↔「未修正」が合格も停止もできず、上限往復まで空回りしていた

**Claude への返答の言語の指示**: relay が Claude に送る文面の末尾には、「あなたが書く文は、ツール呼び出しの合間の一言も含めて
すべて日本語で。Codex の発言が英語でもつられない。コード・コマンド・識別子・ファイルパス・引用は原文のままでよい。1 行目の合図は
その行に合図だけを書く」という一文が付きます。対象は Claude 宛ての全文面です（レビュー指摘・合格や人間の判断待ちの知らせ・
停止ゲートの差し戻し・連続モードと完全自走モードの依頼・プランの修正依頼と付帯コメント・質問への回答・`--poke-claude` で
差し替えた文面）。Codex 宛ての文面には付けません。ダイアログ経由（プランの修正依頼・質問への回答）は貼り付けの上限
4000 字を超える時、本文の側を切って一文を残します。プランを本文なしでそのまま承認する時は送る文面が無いので付きません。
付けないようにするには `--no-reply-lang` か `AIPAIR_NO_REPLY_LANG=1`（下の表）。
relay から始まった Claude のターンは、`peer` で読む Codex の英語につられて、人が打ったターンより英語になりやすかったため
（実ログで締めの返答の英語率 13% 対 5%、ツール呼び出しの合間の一言 52〜69% 対 35%）。

### 日本語の既定値と変更方法

停止・状態遷移の合図は自然言語から分離した専用 **sentinel**（`[AIPAIR_REVIEW_OK]` / `[AIPAIR_NEXT]` / `[AIPAIR_ALL_DONE]` / `[AIPAIR_HUMAN_REQUIRED]` / `[AIPAIR_PLAN_APPROVED]`）で、**最終回答の先頭行に単独で置かれた時だけ**成立する。変えるには env（または relay のフラグ）で上書きする（**優先順位: CLI フラグ > 環境変数 > 既定値**）:

| 環境変数 | 既定 | 意味 |
|---|---|---|
| `AIPAIR_STOP` | `[AIPAIR_REVIEW_OK]` | 停止 sentinel（`\|\|` 区切りで複数可）。**最終回答の先頭行に単独で置かれた時のみ成立**（否定文・引用・文中言及では不成立）。例: `AIPAIR_STOP="LGTM\|\|[AIPAIR_REVIEW_OK]"` |
| `AIPAIR_STOP_SIDE` | `codex` | どちらの発言で止めるか（`codex` / `claude` / `both`） |
| `AIPAIR_START_SIDE` | `claude` | relay が**最初に完了を待つ相手**（`claude` / `codex`）。`codex` は Codex の完了を先に待ち、その結果を Claude へ渡して通常の往復に入る（**役割交換ではない**）。`aipair loop`（`--start-side codex` でも可）と `aipair-relay-here` が読む。**起動ごとの指定で保存はされない**（再点火でも指定し直す） |
| `AIPAIR_MAX_ROUNDS` | `20`（autopilot では未設定＝上限なし） | 最大往復数（暴走防止）。`--autopilot` では明示した時だけ効く |
| `AIPAIR_ENDLESS` | （未設定＝off） | `1` で連続モード（→ 次節） |
| `AIPAIR_AUTOPILOT` | （未設定＝off） | `1`（または `aipair loop --autopilot`）で完全自走モード: 人間の判断待ちで止めず Codex が代理判断（→「完全自走モード」） |
| `AIPAIR_TASK_LIST` | `tasks/todo.md` | 連続モードの次タスクの根拠ファイル |
| `AIPAIR_NEXT_ASK` | `[AIPAIR_NEXT]` | 連続モード: Claude の手持ちが尽きた合図 sentinel（先頭行に単独で） |
| `AIPAIR_ALL_DONE` | `[AIPAIR_ALL_DONE]` | 連続モード: Codex の終端 sentinel（分類 ALL_DONE 時のみ・exit 0。先頭行に単独で） |
| `AIPAIR_HUMAN_REQUIRED` | `[AIPAIR_HUMAN_REQUIRED]` | 人間待ちの sentinel（先頭行に単独で・exit 8）。通常のレビュー往復: Claude / Codex のどちらかが「残りは人間の判断事項」と宣言。連続モード: 人間対応の `[!]` のみ残存を Codex が宣言する終端（分類 BLOCKED 時のみ） |
| `AIPAIR_UNSAFE` | （未設定＝安全） | `1`/`--unsafe` で権限バイパス起動（`aipair loop` は必須）。既定は通常の許可プロンプト |
| `AIPAIR_CLAUDE_FLAGS` / `AIPAIR_CODEX_FLAGS` | （安全＝無し／`--unsafe`＝`--dangerously-…`） | 起動フラグ。明示指定は最優先。**ペイン内のシェルが解釈するシェル断片**（`"--model opus"` は 2 引数、`'--append-system-prompt "a b"'` の引用符も有効）。空文字でフラグ無し。**ただし `aipair loop` では危険フラグが必ず付与される**（空/カスタム指定にも追記。relay が許可プロンプトに答えられないため） |
| `AIPAIR_CLAUDE_RESUME` / `AIPAIR_CODEX_RESUME` | （未設定＝端末なら質問・それ以外は `new`） | `new`＝新しい会話、`last`＝そのディレクトリの最新の会話を再開（→「起動時の選択」）。`last` で再開できる会話が無ければ警告して新しい会話。他の値は exit 2。`AIPAIR_CLAUDE_SESSION` / `AIPAIR_CODEX_SINCE` を自分で指定しつつ `last` は exit 2 |
| `AIPAIR_REMOTE_CONTROL` / `AIPAIR_REMOTE_CONTROL_NAME` | （未設定＝端末なら質問・それ以外は `off`） | `on` で Claude を `--remote-control` 付きで起動。名前は `AIPAIR_REMOTE_CONTROL_NAME`（未設定＝Claude が付ける名前。`on` の時だけ指定可・`-` で始まる名前は不可）。他の値は exit 2 |
| `AIPAIR_DRY_RUN` | （未設定＝off） | `1` で各ペインに打ち込む起動行を表示するだけで何も起動しない（設定確認・テスト用）。真偽値の読み方は `AIPAIR_ENDLESS` と同じ |
| `AIPAIR_GATE` | （未設定＝無し） | **停止ゲート**: 停止ワード検出後に実行するシェルコマンド（例 `npm test`）。成功した時だけ停止／次タスクへ。失敗は出力を添えて Claude に差し戻す（→ 下の「停止ゲート」） |
| `AIPAIR_GATE_TIMEOUT` / `AIPAIR_GATE_ROUNDS` | `600` / `3` | ゲートのタイムアウト秒／差し戻しの上限回数（到達で relay は exit 6） |
| `AIPAIR_ALLOW_UNTESTED_DIALOGS` | （未設定＝off） | `1` で、claude/codex が検証済み版と違っても**プラン承認・質問リレーの自動操作を続ける**（既定は不一致なら自動 OFF。→「版ゲート」） |
| `AIPAIR_CLAUDE_SESSION` | （自動＝新規 uuid） | `peer` を起動ペアの Claude に固定する内部 pin。この id で `claude --session-id` を起動し、ログ `<id>.jsonl` を一意に指す（厳密固定）。明示指定は**UUID でなければ起動拒否**、peer-log 側も不正値なら fail-closed。通常は不要 |
| `AIPAIR_CODEX_SINCE` | （自動＝起動時の高精度 epoch） | Codex pin の**フォールバック**（主経路は `/proc` によるプロセス実体固定。上記「ペア相手への固定」参照）。`/proc`・tmux が無い環境やプロセス特定前に、この epoch 以降に開かれた最古の cwd 一致 rollout を読む。明示指定は**数値（非 nan/inf/負）でなければ起動拒否**、peer-log 側も不正値なら fail-closed。通常は不要 |
| `AIPAIR_NO_VERSION_GATE` | （未設定＝off） | `1` で起動時の版チェック自体をしない |
| `AIPAIR_ALLOW_UNTESTED_SCHEMA` | （未設定＝off） | `1` で、**ログ JSONL の schema がコア relay の依存キーと食い違って**も継続（fail-open・ダイアログ自動操作は OFF）。**既定は不一致なら fail-closed で停止（exit 7）**＋警告。→「schema ゲート」 |
| `AIPAIR_NO_SCHEMA_PROBE` | （未設定＝off） | `1` で起動時・実行時の **JSONL schema feature-probe** をしない |
| `AIPAIR_NO_REPLY_LANG` | （未設定＝付ける） | `1` で、Claude へ送る文面の末尾に**返答の言語（日本語）の指示**を付けない（→ 上の「Claude への返答の言語の指示」）。`--no-reply-lang` と同じ |

`AIPAIR_*_FLAGS` 以外の値は**そのまま 1 引数**として relay に渡る（`'`・空白・`$`・`;` を含んでも壊れない。launcher がシングルクォートで包む）。
不正値（`AIPAIR_MAX_ROUNDS=abc` / `0` / 負数、`AIPAIR_STOP_SIDE=typo`・`AIPAIR_START_SIDE=typo`）は**既定へ落とさず exit 2** で即エラー。
`AIPAIR_ENDLESS` / `AIPAIR_DRY_RUN` は `0` / `false` / `no` / `off`（大小文字・前後空白は無視）で明示的に off。環境に残っている時、その 1 本だけ通常モードに戻すには `--no-endless`。

**3 つの起動経路すべてで効きます**（効くのは**その起動時に読める値**だけ。aipair が設定を保存することはない）:

| 起動 | 効き方 |
|---|---|
| `AIPAIR_MAX_ROUNDS=100 aipair loop <dir>` | ランチャーがフラグへ展開し、relay のコマンドにも値を固定する。ペインのシェルに env が残るのは**この `aipair loop` が tmux サーバーを起動した場合だけ**（既に動いているサーバーでは、ペインが持つのはサーバーを起動した時の env） |
| relay ペインから直接 `aipair-relay --adopt …` | relay 本体が**そのペインのシェルの** env を読む（`aipair loop` 時の値とは限らない＝上の条件次第。フラグで明示するのが確実） |
| 任意のペインから `aipair-relay-here` | `aipair-relay-here` が**呼び出し側の** env をフラグへ展開して渡す（下記の理由で必須） |

> **再点火では設定を指定し直す**（例: Codex 先攻）。`aipair loop` の `--start-side codex` / `AIPAIR_START_SIDE=codex` は
> その起動の relay にだけ効き、後の `aipair-relay-here` には保存されない（呼び出したペインに env が残っていればそれが
> 読まれるが、上の条件次第なので当てにしない）。`aipair-relay-here --start-side codex` と毎回指定し、`--print` で確認する。

> 🔴 **`aipair-relay-here` を Claude/Codex ペインから呼ぶ場合**、relay は bridge ペインへ
> `send-keys` で**コマンド文字列として**投入されるため、呼び出し側シェルの env は relay に届きません。
> そこで `aipair-relay-here` が env を**明示フラグへ展開**します。実際に何が渡るかは `--print` で確認できます。

- 起動バナーに `env 由来の既定値: …` を表示します（黙って効かせない）。
- **relay ペインのタイトルが実際の設定を名乗ります**（relay 本体が自分で書き換える。起動経路によらず正しい）。
  終了後も結果が残るので、何時間も前に終わった relay を「まだ回っている」と誤読しません。

  | 状態 | タイトル |
  |---|---|
  | 通常モード | `relay ● 1タスク / max 20 / 停止 [AIPAIR_REVIEW_OK] / Ctrl-C で停止` |
  | 連続モード | `relay ● endless / max 100 / 終端 DONE/HUMAN / Ctrl-C で停止` |
  | 完全自走モード | `relay ● autopilot 1タスク / max ∞ / …`（endless と併用なら `autopilot endless / …`） |
  | 終了後 | `relay ■ 終了(全タスク完了) / 3往復` ／ `■ 終了(人間対応待ち)` ／ `■ 終了(キャップ到達)` ／ `■ 終了(配達失敗)` ／ `■ 終了(停止ゲート失敗)` ／ `■ 中断` |

### 連続モード（endless）— 全タスクが尽きるまで止めない

既定は「1 タスク＝1 ループ」で、Codex が `[AIPAIR_REVIEW_OK]` を先頭行に出したら終わります。
**`AIPAIR_ENDLESS=1 aipair loop`**（または `aipair-relay --endless`）にすると、
停止ワードを**「このタスクのレビュー合格」**として扱い、ループを止めずに次のタスクへ進みます。

```
Claude 実装 ──▶ Codex レビュー
  ├ 指摘あり      → Claude が修正（従来どおり）
  └ [AIPAIR_REVIEW_OK] → Claude へ「合格。tasks/todo.md の次の1件へ」
                      └ 未チェック項目なし → Claude [AIPAIR_NEXT]
                           └─▶ Codex へ「リストから次を1件指示して」
                                 ├ 次タスク提示 → Claude 実装へ戻る
                                 ├ [AIPAIR_ALL_DONE]（分類 ALL_DONE＝残ゼロ）→ ■ 全完了・exit 0
                                 └ [AIPAIR_HUMAN_REQUIRED]（分類 BLOCKED＝`[!]` のみ）→ ■ 人間対応待ち・exit 8
```

- **終端は2つ**: 全タスク完了（Codex の `[AIPAIR_ALL_DONE]`・exit 0）と、実行可能タスクが尽き人間対応の `[!]` だけ
  残る **HUMAN_REQUIRED**（`[AIPAIR_HUMAN_REQUIRED]`・exit 8）。いずれも **relay の `tasks/todo.md` 分類
  （READY/BLOCKED/ALL_DONE）が一致した時のみ成立**します（分類が READY のまま＝着手可 `- [ ]` が残るなら、
  sentinel を無視して継続）。`--max-rounds` は暴走防止の
  キャップとして残るので、連続モードでは大きめ（例 `AIPAIR_MAX_ROUNDS=100`）にしてください。
- **次タスクの根拠は `tasks/todo.md` の未チェック項目に限定**され、リスト外の新規提案を禁じる文面を
  Codex に送ります（放っておくと「改善案」が無限に湧いてスコープが膨らむため）。パスは `AIPAIR_TASK_LIST` で変更可。
- **タスクリストの記法（endless relay が厳密に読む）**: `- [ ]`=着手可、`- [x]`=完了、`- [!]`=**保留（人間対応・外部依存で
  AI だけでは進められない。直下に `blocker:` 理由）**。`[!]` は着手可に数えず、着手可 `- [ ]` が尽きて `- [!]` だけ残ると
  **HUMAN_REQUIRED として停止（exit 8）**し人間の対応を待ちます（無限往復させない）。認識記法は `[ ]`/`[x]`/`[X]`/`[!]` のみ
  で、未知記法・`blocker:` 欠落・**認識 checkbox が 0 件（`README.md` 等の誤指定・空ファイル・見出し/散文のみ）**は
  設定不備として fail-closed（**exit 2**）。`- [x]`/`- [X]` だけが 1 件以上なら ALL_DONE（exit 0）。
- 合図の判定は既定モードと同じ **最終メッセージの先頭行の sentinel 完全一致**です。4 つの合図
  （`[AIPAIR_REVIEW_OK]` ／ `[AIPAIR_NEXT]` ／ `[AIPAIR_ALL_DONE]` ／ `[AIPAIR_HUMAN_REQUIRED]`）はいずれも先頭行に
  単独で置かれた時だけ効きます。`[AIPAIR_ALL_DONE]` / `[AIPAIR_HUMAN_REQUIRED]` は **relay の task-list 分類が
  それぞれ ALL_DONE / BLOCKED に一致した時のみ**成立します（不一致＝着手可が残るなら無視して継続）。
  窓内に偶発的に書かれると誤検知しますが、いずれも**早く止まる/次に進む方向**に倒れます。

### 完全自走モード（autopilot）— 人間の判断待ちで止めない

**`aipair loop --unsafe --autopilot`**（または `AIPAIR_AUTOPILOT=1`・`aipair-relay-here --autopilot`）にすると、
relay は人間の判断待ちで止まらず、**Codex が人間（依頼者）の代理として答えて**最後まで走り切ります。連続モード
（`--endless`）と併用できます（「1 回指示したら todo が尽きるまで止まらない」）。

- **人間待ちの sentinel を案内しない**。Claude / Codex が `[AIPAIR_HUMAN_REQUIRED]` を出しても停止せず、Codex に代理判断させる。
  Codex へのレビュー依頼には「Claude の発言に含まれる人間への質問・確認は、すべて列挙して 1 つずつ代理で回答」を入れる。
- **取り返しのつかない操作は実行させない**: 本番デプロイ・課金・公開 push・データ削除などは、ステージング・dry-run・
  実行を見送る等の**元に戻せる選択肢を選んで先へ進める**（人間の確認は待たない）。
- **秘密情報は推測・入力させない**: API キー・パスワード・トークン等が要る作業は、秘密を要しない選択肢（スキップ・後回し・
  モック）で代替して保留として残し、次へ進む。
- **上限で止めず《収束の段》で必ず前へ進める**（無限ループの防止）:

  | 現象 | 段 |
  |---|---|
  | プランレビュー（`--plan-rounds` 既定 5） | 5 回までは通常 → 6 回目は「致命的でなければ承認し、残りは付帯コメントに」 → 7 回目以降は relay が **Codex の指摘を付帯コメントにして承認** |
  | 質問リレー（`--question-rounds` 既定 5） | 5 回までは通常 → 6 回目は「全問決め切り、以後は質問せず進めるよう Claude に明記」 → 7 回目以降は relay が**安全側の固定回答**（元に戻せる選択肢を優先・全肢が不可逆なら実行しない／dry-run・それ以外は Recommended、無ければ 1 番）を配達 |
  | レビュー停滞（`--stall-rounds` 既定 3） | 合格が出ないまま repo が 3 往復不変 → Codex に**膠着打破**（具体的な差分指示か、許容して合格か）→ その指示を Claude へ → まだ不変なら Codex に**合格を最終依頼** → それでも出なければ relay が**強制合格**（残課題＝Codex の最後の指摘を banner とログに残す。exit 0・タイトル「強制合格」） |
  | 連続モードの no-progress（同一タスクが進捗なく 3 回選択） | Claude にそのタスクを `- [!]`＋`blocker:` にするよう依頼 → 同じタスクで再発したら relay が task-list を直接 `[!]` 化して Codex に次を選ばせる |
  | 質問が自動中継上限（3000 字）を超える | 全文を `~/.cache/aipair/questions/` に所有者だけが読める権限（0600）で書き出し、Codex にはそのパスを渡す（truncate しない）。回答後に削除 |

- `--max-rounds` は**明示した時だけ**効く（既定は上限なし）。
- 残る停止は**技術的に安全に操作できない**時だけ: poke 配達失敗（4）・ダイアログを安全に操作できない／版の不一致で自動操作 OFF（5）・
  停止ゲートの連続失敗（6）・ログ schema 不一致（7）・連続モードで AI では実行不能な `[!]` だけが残った正当な終端（8）。
  連続モードの no-progress で**どのタスクか同定できないまま 2 度続いた**場合だけは relay が保留化できないので 8 で止まる。
- 使うのは**ユーザーが明示的に選んだ時だけ**（Claude / Codex が勝手に付けない）。

### relay の再点火（`aipair-relay-here`）

relay が終了して往復が止まった後、新しい仕事があれば **`aipair-relay-here`**（ペア内の claude / codex / bridge
どのペインからでも）で relay を 1 本だけ再点火できる（`--adopt` で既存ペアに乗る。bridge が busy なら二重起動を避けて exit 2）。
Claude からは `aipair-relay` スキルでも同じことができる。**オンデマンド専用＝自動再起動はしない**（`[AIPAIR_REVIEW_OK]` の直後に
無条件で再点火すると、Codex がまた即 `[AIPAIR_REVIEW_OK]` → 延々ループになるため）。
`--adopt` が追う Claude の記録は、Claude ペインで動いている claude の《今の》会話（`~/.claude/sessions/<pid>.json`。`peer` と同じ）で、
どのプロジェクトの dir にあっても拾う。Claude を `--dir` と別の場所（例: worktree ではなく元のリポジトリ）で動かしていても、
`--claude-log` は要らない。今の会話が分からない時（`/proc` が無い等）だけ、`--dir` の記録を画面と照合し、最後は mtime 最新に落ちる。

```bash
aipair-relay-here --print [rounds N] [stop "フレーズ"] [stop-side codex|claude|both]   # ドライラン（組み立てたコマンドを表示）
aipair-relay-here [rounds N] [stop "フレーズ"] [stop-side codex|claude|both]           # 本番
aipair-relay-here -- --endless --max-rounds 100                                        # relay 本体のフラグを素通し
aipair-relay-here --start-side codex                                                   # Codex の完了待ちから始める（役割交換ではない）
```

点火は **起動を確認してから成功を返す**（送るだけで成功を返すと無言の空振りを見逃す。2026-09-12 実障害: bridge の
入力行に打ちかけの文字が残っていて launch 行と連結し `command not found`、relay は立たないのに exit 0 だった）:

- 送信前に bridge ペインの copy-mode を解除し、**打ちかけの入力行を破棄**する（残っていると launch 行と連結して別コマンドになる）
- **送信直前にもう一度** bridge が idle シェルであることを確認する（その間に別 relay が起動していたら、**何も送らずに**中止）
- 送信後、relay のバナー（`┌─ aipair-relay`）が**新しく 1 つ増える**まで待つ（上限 `AIPAIR_IGNITE_TIMEOUT`・既定 8 秒。
  古いバナーが画面に残っていても件数比較なので誤検知しない）
- 確認できない／起動直後に終了した場合は、**bridge ペインの末尾を添えて exit 2**（relay-here の失敗は前提不備と同じ 2。
  relay 本体の exit code 表とは別物）

### プラン承認ダイアログの自動処理（プランレビュー）

Claude がプランモードで **「Would you like to proceed?」の承認待ち**になると、
ターンが完了しないため従来はループが止まっていた。relay はこのダイアログを検知して自動処理する:

1. ダイアログからプランファイルのパス（`~/.claude/plans/*.md`）を読み取り、**Codex にレビュー依頼**
2. Codex の返答で分岐:
   - **修正要求** → 「Tell Claude what to change」を選択し、レビュー本文をペーストして **Enter**（Claude がプラン修正 → 再度ダイアログ → 繰り返し）
   - **承認**（先頭行に `[AIPAIR_PLAN_APPROVED]` を単独で）→ 先頭の「Yes…」（claude 2.1.247 以降の検証済み版では「Yes, and use auto mode」。旧 UI の「Yes, and bypass permissions」が出る版ではそちらを優先）を選択して実装開始
   - **承認＋付帯コメント** → feedback をペーストして **shift+tab**（feedback 付き承認）
3. プランレビューは 1 プランにつき最大 5 回（`--plan-rounds`）。超過時はベルを鳴らして人間に委ねる

### 質問ダイアログの自動処理（質問リレー）

Claude が **AskUserQuestion（選択式の質問ダイアログ）** で停止すると、従来はターン完了を
検知できずループが停止し、poke もセレクタ UI に食われて届かなかった。relay はこれを検知して自動処理する:

1. **検知**: 画面の底のフッター（`Enter to select …`、claude 2.1.341 以降は `… enter to select · esc to cancel`）＋
   番号付き選択肢＋回答の送り口（「Chat about this」の肢。それが無い 2.1.341 以降は自由入力の「Type something」の肢で見分ける）
2. **全質問のスクレイプ**: →キーでタブを走査し 1 問ずつ画面から収集
   （未回答の tool_use はセッション jsonl に書かれないため、画面が唯一の完全ソース。→ は選択を確定しない非破壊キー）
3. **Codex へ 1 往復で依頼**: 全質問を poke に畳んで送信（「N 問目: 選択肢 M（ラベル）」形式で回答指示）
4. **ダイアログを断って配達**: 「Chat about this」を押す（〜2.1.336）か、その肢が無い 2.1.341 以降は Esc を押すと、
   ダイアログは「declined」として解決しコンポーザへ戻る → Codex の回答本文を後追いメッセージとしてペースト送信。
   Claude は回答を読んで続行する。Esc は押す直前にダイアログがまだ出ているかを画面で確かめ直し、消えていれば
   （人が答えた等）何も送らない（動いている Claude を Esc で止めないため）
5. **全問回答の照合**: 回答に「N問目」が無い問があれば、その問だけ Codex に 1 回追加で聞き、先の回答とまとめて配達する
   （それでも欠けたら、その問は「元に戻せる安全な選択肢を優先 → Recommended」で決めるよう注記して配達）
6. 連続上限 `--question-rounds` 回（Claude のターン完了でリセット）。超過・poke 失敗はベルを鳴らして停止し人間に委ねる
   （`--autopilot` では停止せず収束の段へ）

Codex のレビュー配達時（通常ループ）も、Claude が質問ダイアログ表示中なら poke ではなく
ダイアログを断ってから配達する（poke の nonce 数字が選択として誤解釈されるリスクの根本遮断）。

| relay オプション | 既定 | 意味 |
|---|---|---|
| `--plan-rounds N` | `5` | プランレビューの上限回数 |
| `--plan-ok WORD` | `[AIPAIR_PLAN_APPROVED]` | Codex のプラン承認 sentinel（先頭行完全一致でのみ承認 / env `AIPAIR_PLAN_OK`） |
| `--no-plan-review` | — | プランダイアログ処理を無効化（従来動作） |
| `--question-rounds N` | `5` | 質問リレーの連続上限（ターン完了でリセット） |
| `--no-question-relay` | — | 質問ダイアログ処理を無効化（従来動作） |
| `--claude-log PATH` | 自動 | 既存の Claude セッション jsonl を明示指定（relay を途中再起動する時に） |
| `--codex-log PATH` | 自動 | 既存の Codex rollout jsonl を明示指定（同上） |
| `--busy-wait SEC` | `90` | poke 前に相手ペインのアイドルを待つ上限秒 |
| `--subagent-wait SEC` | `3600` | Claude がサブエージェントの完了待ちで終えたターンを完了と数えずに待つ上限（サブエージェントの起動からの秒数）。`0` で無効（従来動作） |

> relay は起動時点より**後に生まれた**セッションログに自動ロックする設計のため、
> ループ稼働中に relay だけ再起動する場合は `--claude-log` / `--codex-log` で既存ログを指定すること。

- **ポーク方式**: 本文は各自 `peer` で読むので長文・多行でも壊れない。
- 注入は **本文をブラケットペースト → 確認用の nonce（`relay-id:…`）だけリテラル入力 → nonce の画面表示を確認 → 画面静止待ち → `Enter` → 送信確認**（ログへの追記。Codex 宛は実行中バッジも可）。長文を `send-keys -l` で打つと取り込みバーストに後続の Enter が吸われて未送信になり、「text+Enter」を一発で送ると TUI が改行として解釈するため。nonce が画面に出なければ Enter は送らない。
- **停止**: relay ペイン（下段）で `Ctrl-C`、または「🛑 停止」タスク。

**Codex 先攻**（`aipair loop --unsafe --start-side codex` または `AIPAIR_START_SIDE=codex aipair loop --unsafe`。
再点火でも毎回 `aipair-relay-here --start-side codex` と指定する。`aipair loop` 時の指定は保存されない）: relay が**最初に待つ相手を Codex にするだけ**で、**役割交換ではない**。
人間が Codex に最初の依頼を入れ、その完了を relay が Claude へ `poke_claude` で渡し、以後は通常どおり
「Claude の完了 → Codex へレビュー依頼 → …」と往復する。既定は Claude 先攻。

`aipair-relay` を直接呼べば `--poke-claude` / `--poke-codex`（ポーク文面）・`--start-side`（先攻）も変更可（`aipair-relay --help`）。

> ⚠️ **2 エージェントが自走するためトークン消費が大きい**。最大往復上限と `Ctrl-C` 即停止を常に意識してください。
> `aipair loop` はループが許可プロンプトで止まらないよう **`--unsafe`（または `AIPAIR_UNSAFE=1`）が必須**で、危険フラグ（`--dangerously-…`）付きで起動します。付けずに `aipair loop` すると起動を拒否します。

### サブエージェントの完了待ち

Claude Code のサブエージェント（Agent ツール・Workflow）はバックグラウンドで走る。Claude は起動した後
「結果を待ちます」と `end_turn` でターンを終え、完了通知（`<task-notification>`）が届くと自分で再開する。
この `end_turn` を完了と数えると、まだ何も出来ていない時点で Codex にレビューを頼むことになる
（Codex は「レビューする対象がありません」と返し、往復が 1 回無駄になる）。

relay は、**起動されたサブエージェントが決着するまで、Claude のターンを完了と数えない**。

- **決着** = 完了通知（成功・失敗・停止のどれでも）が Claude に配達され、その後に Claude が動いた時。通知が
  キューに入っただけでは決着にしない（届いてから Claude が再開するまで数秒〜数十秒あり、その間のログ上の
  最新発言は「待ちます」のままだから）。
- **報告の返却（hand-back）も配達に数える**（Claude Code 2.1.332〜）。サブエージェントの最終報告は、別の
  Claude からのメッセージとして完了通知より先に届く。完了通知は Claude が報告を読んでターンを終えた後に書かれ、
  それに Claude は応えないので、返却を数えないと上限まで待ってしまう。途中で送ってくるメッセージは数えない。
- 待っている間、relay は `Claude はサブエージェント N 件の完了待ち → …` と 1 回表示する。
- **上限** `--subagent-wait`（既定 3600 秒）: 起動からこの秒数を過ぎたサブエージェントは待たない（警告を出して
  従来どおり Codex へ渡す）。完了通知が来ない事故でも relay が止まり続けないため。`0` でこの判定ごと無効。
- 数えるのは **relay の起動より後に起動した分だけ**。それより前のもの（落ちた Claude が残した未完了、relay を
  途中から起こした時に既に走っていたもの）は数えない＝従来どおりの判定になる。プラン承認・質問回答を挟んでも、
  その前に起動した分は待ちから外れない。
- 完了を検知してから渡すまでの短い間（`--settle`）に Claude が再開していた時は、渡さずに監視へ戻る。
- **バックグラウンドの Bash（`run_in_background`）は対象外**。開発サーバのように終わらないものがあり、完了を
  待つと毎ターン上限まで止まるため。Claude がバックグラウンドのコマンドの完了待ちでターンを終えた場合は、
  従来どおりその時点で Codex へ渡る。
- ログの形は claude 2.1.266〜2.1.296 の実ログ（非同期起動 125 件）で確認した: 起動は tool_result 行の
  `toolUseResult.status == "async_launched"` ＋ `agentId` / `taskId`（再開は `resumedAgentId`）、配達は
  `origin.kind == "task-notification"` の user 行／`queued_command` の attachment 行／`queue-operation` の
  `remove` 行。この形が変わると待ちが効かなくなる（従来動作に戻る）か、上限まで待つ。

### relay の exit code（orchestrator 向け）

| code | 意味 |
|---|---|
| 0 | 停止 sentinel 検知（正常完了）。連続モードでは分類 ALL_DONE ＋ Codex の `[AIPAIR_ALL_DONE]` 宣言（起動時点で ALL_DONE なら 1 度も駆動せず即時 exit 0） |
| 2 | 起動エラー（session/pane 不明等）・env の不正値 |
| 3 | 最大往復キャップ到達（`--autopilot` では `--max-rounds` を明示した時だけ） |
| 4 | poke 配達失敗 |
| 5 | プランレビュー/質問リレーの上限到達（`--autopilot` では起きない）・選択肢欠落・操作できないダイアログで停止（自動操作 OFF／版の再判定で不可。画面は触らない） |
| 6 | 停止ゲート（`--gate`）が `--gate-rounds` 回失敗 |
| 7 | ログ JSONL schema がコア relay の依存キーと不一致（**fail-closed**。`--allow-untested-schema` で継続） |
| 8 | **人間の判断待ち・進捗なし**。通常のレビュー往復: Claude / Codex が `[AIPAIR_HUMAN_REQUIRED]` を宣言／合格が出ないまま repo が `--stall-rounds` 往復変わらない。連続モード: 実行可能タスクが尽き人間対応の `[!]` のみ残存（HUMAN_REQUIRED）／同一タスクで進捗停止（no-progress）。max-rounds とは別扱い。人間対応後に再開 |
| 130 | Ctrl-C 中断 |

---

### 版ゲート／schema ゲート（自動・claude/codex のバージョンとログ形状）

プラン承認ダイアログや選択式質問の**自動操作は、CLI の画面（TUI）を文字列で読んで数字キーを送る**方式なので、
Claude Code / Codex CLI の版が変わると壊れうる。そこで relay は**ペインで実際に動いている CLI の版**を判定する
（npm の自動更新はディスク上のファイルを差し替えるだけで、動いている TUI は起動時の版のまま。PATH の `--version` では
読んでいない版を判定してしまう）。

- **Linux / WSL**: ペインの CLI プロセスを `/proc` から特定し、その実体（`/proc/<pid>/exe`。更新で削除済みでも可）に
  `--version` を問う。起動時に判定するほか、**Claude のダイアログに触れる直前に毎回ペインの claude を再判定**する
  （検知後にペインで再起動された場合も捕まえる）。プロセスを特定できない・版を確かめられない時は **PATH を信用せず操作しない**。
- **`/proc` の無い環境（macOS 等）**: 実行中の版は分からないため、従来どおり PATH の `claude --version` / `codex --version`。
- 起動ログには版の出どころ（ペインで実行中 / PATH）と、ディスク上の版が違う時はその版も表示する。

**検証済み版（上の「必要環境」表）と一致しない、または確かめられない**場合は、

- **プラン承認・質問リレーの自動操作だけを OFF**（起動ログ／実行ログに理由を表示）
- **poke による往復・transcript の読み取りは通常どおり継続**（＝ペアの相互レビューは動く）
- ただし Claude がダイアログで止まっている時に、レビューを**通常の poke でダイアログへ打ち込むことはしない**
  （数字が選択肢として解釈されうるため）。画面に触れず exit 5 で停止する

とする。ダイアログで止まった時は人間が対応する。判断が変わったら:

```bash
aipair-relay --allow-untested-dialogs      # 版が違っても自動操作を続ける（AIPAIR_ALLOW_UNTESTED_DIALOGS=1）
aipair-relay --no-version-gate             # 版チェック自体をしない（AIPAIR_NO_VERSION_GATE=1）
```

検証済み版を上げたら `bin/aipairlib/corelib.py` の `TESTED_VERSIONS` と README「必要環境」表を**両方**更新すること（テスト `tests/doc-sync.py` が両者の一致を強制する）。

#### schema ゲート（自動・ログの JSONL 形状）

版文字列の一致だけでは足りない。relay の**コア（ターン完了検知・応答帰属）は CLI のログ（Claude の
`<uuid>.jsonl` ／ Codex の `rollout-*.jsonl`）を「キー」で読む**：Claude は `type=="assistant"` +
`message.stop_reason` + `timestamp` + `uuid`/`parentUuid`、Codex は `type=="event_msg"` +
`payload.type`（`task_started`/`task_complete`）+ `timestamp`。CLI 更新で版文字列が「検証済み」のままでも
これらのキーが移動すると、ターン検出が**黙って**壊れる（完了を一生検知しない等）。

そこで relay は版ゲートに加え、**実ログの feature-probe** を行う（`--no-schema-probe` で無効化）:

- **ok** … 期待するキー形状が実際に在る（起動ログに `ログschema OK`）
- **unverified** … まだ判定材料が無い（起動直後・空/生まれたてのログ）＝**ブロックしない**
- **mismatch** … その種のレコードは在るのに relay が読むサブフィールドが**欠けている**＝ドリフト確定 →
  **既定は fail-closed で停止（exit 7）**（実行ログで大きく警告＋ベル）。ミスパースしたログで権限バイパス下の
  エージェントを駆動し続けるのは安全でないため。`--allow-untested-schema` 明示時のみ **fail-open** で継続
  （その場合も schema 依存の強いダイアログ自動操作は OFF）

`aipair loop` は起動時点でログがまだ無いため、判定は**実行時**（ピンしたログに最初のターンが出た時）に行い、
エージェントごとに一度だけ latch する（誤検知を避けるため、キー欠落という**積極的な証拠がある時だけ** mismatch）。
判断が変わったら:

```bash
aipair-relay --allow-untested-schema       # schema 不一致でも継続=fail-open（既定は fail-closed で exit 7・AIPAIR_ALLOW_UNTESTED_SCHEMA=1）
aipair-relay --no-schema-probe             # schema probe 自体をしない（AIPAIR_NO_SCHEMA_PROBE=1）
```

- Codex の**応答帰属**は user アイテムの `turn_id`（`internal_chat_message_metadata_passthrough`）で行う。turn_id が欠落すると帰属が確定できないため、**自律運転の応答帰属ゲートは fail-closed**（位置推定は queue 投入時に先行タスクを誤帰属し得るので、停止/承認判定に使わず待機＝人間判断にする）。位置フォールバックは診断/表示用途のopt-in（`codex_response_complete(..., allow_position_fallback=True)`）としてのみ残り、relay の自律判定では使われない。

- Claude Code 2.1.300 以降のログにある `api-request-blob` 行（API に送ったメッセージの写し）は会話の行ではないので、
  probe の対象外（relay と peer-log も `type` で会話の行だけを読む）。写しの `tool_result` や `role: assistant` を
  キーの移動と取り違えて止まらないように、この名前の行だけを除く。

probe の実装は純関数 `schema_probe`（`bin/aipairlib/corelib.py`）で、`tests/relay-parsers.py` の `SchemaProbe` が
claude/codex の ok・unverified・各ドリフトを被覆している。

### 停止ゲート（任意・`--gate`）

既定の停止条件は「Codex が本文冒頭に停止ワードを書く」= **エージェントの自己申告**で、品質を機械的に保証するものではない。
`--gate` を指定すると、停止ワードを検知した時点で **指定コマンドを作業ディレクトリで実行し、exit 0 の時だけ**停止（連続モードでは次タスクへ）する。

```bash
AIPAIR_GATE='npm test && npx tsc --noEmit' aipair loop      # env（tmux が引き継ぐので relay が読む）
aipair-relay --gate 'pytest -q' --gate-rounds 2              # フラグ
```

- 失敗時: 出力の末尾（40 行・1500 字まで、1 行に畳む）を添えて **Claude に差し戻し**、Codex には送らない。Claude が直して再びレビュー → 合格 → ゲート、の順で回る
- `--gate-rounds`（既定 3）回失敗したら人間の判断が必要として relay は **exit 6** で停止する
- `--gate-timeout`（既定 600 秒）超過は失敗扱い
- ゲートは `--stop-side` が claude / codex / both のどれでも、停止ワードを検知した側で走る。未指定なら従来どおり（挙動変更なし）

## 仕組み

- **ログの所在**
  - Claude: `~/.claude/projects/<cwd の非英数字を '-' に置換>/<sessionId>.jsonl`
  - Codex : `~/.codex/sessions/YYYY/MM/DD/rollout-*.jsonl`（先頭行 `session_meta.payload.cwd` で cwd 判定）
    - cwd は symlink を解決した文字列で比べ、大文字小文字だけが違う時は、その 2 つが同じディレクトリかをその都度
      ディスクに聞く（`samefile`）。Codex は会話によって cwd を全部小文字で記録することがあり（`/mnt/d/Work` を
      `/mnt/d/work`）、大文字小文字を区別しない FS（WSL の `/mnt/*`・macOS の APFS 既定）で文字列の一致だけを見ると、
      同じディレクトリの rollout を別物として見失う。区別する FS では、大文字小文字だけが違う別々のディレクトリは
      別々のまま。
- **peer-log** … 指定 cwd の最新セッション JSONL を見つけ、user/assistant の本文だけを抽出整形。
  Codex がセッション冒頭に注入する AGENTS.md 本文などのメタは除外。
- **bridge（`--watch`）** … 両ログを追記監視し、新着メッセージをタイムスタンプ順にマージして流す。
- **相互参照の周知** … `aipair` が各ペインに `AI_SELF` / `AI_PEER` を設定。さらに
  `~/.claude/CLAUDE.md` と `~/.codex/AGENTS.md` の周知ブロックで「`peer` で相手ログを読める」と教えているので、
  両エージェントは必要時に自発的に相手を参照できる（読み取り専用。相手への送信は relay か人間が行う）。
- **ターン完了の検知**（relay）… Claude: 最新の `assistant` エントリの `stop_reason != "tool_use"`。Codex: 最新の `task_*` イベントが `task_complete`。
  Claude がサブエージェントの完了待ちで終えたターンは完了に数えない（「[サブエージェントの完了待ち](#サブエージェントの完了待ち)」）。
- **Codex は `aipair-codex` 経由で `--no-daemon` 付きで起動する**（その codex が対応していれば）… codex 0.158 以降は既定で
  全 TUI を 1 つの共有バックグラウンドサーバ経由で動かし、ログを持つのもコマンドを実行するのもそのサーバ（環境変数は最初に起動した
  ペインのもの）になる。すると relay がペアの Codex のログを特定できず、Codex の `peer` も別のペアを読んでしまうため、ペアの Codex は
  サーバを使わせない。`aipair-codex` はペインのシェルが `AIPAIR_CODEX_FLAGS` を展開し終えた後の引数を見て、`--no-daemon` が
  無い時だけ付けてから codex に置き換わる（codex は重複指定を拒否する）。この修正より前に起動したペアは、Codex を起動し直すまで共有サーバのまま。

---

## tmux チートシート

| 操作 | キー |
|---|---|
| ペイン移動 | `Ctrl-b` → 矢印 / `Ctrl-b o` |
| ペインをズーム（全画面トグル） | `Ctrl-b z` |
| デタッチ（裏に残す） | `Ctrl-b d` |
| マウス | 有効（クリックでペイン選択・スクロール可） |

---

## トラブルシュート

- **`aipair: command not found`** → `~/.local/bin` が PATH にあるか確認（インストーラが `[warn]` で追記行を表示する）。新しいシェルを開く。
  VS Code タスクは `bash -ic`（インタラクティブ）なので `.bashrc` が読まれて解決する。
- **タスクが一覧に出ない** → `Ctrl+Shift+P` →「Reload Window」。
- **`(no codex session found for …)`** → そのディレクトリで Codex をまだ起動していない／cwd 不一致。
  `aipair` で両方を同じ cwd から起動すれば一致する。
- **色が出ない／文字化け** → パイプ経由では色を自動オフ。端末では自動オン。`--no-color` で常時オフ。文字化けはロケールを UTF-8 に。
- **停止できない** → `aipair name` で実際のセッション名を確認し、`tmux kill-session -t <name>`。
- **`tmux: split-window: size … invalid`（3.0 系）** → tmux が古い。≥ 3.1 に更新する（インストーラは版を見て `[fail]` にする）。
- **インストーラが `[fail] … damaged aipair block`** → `~/.claude/CLAUDE.md` / `~/.codex/AGENTS.md` の `<!-- aipair:start -->` / `<!-- aipair:end -->` が 1 組になるよう手で直してから再実行（壊れた状態には上書きしない設計）。
- **インストーラの smoke が失敗** → `tmux ls` で別ユーザー／別ソケット（`TMUX_TMPDIR`）を見ていないか確認。`aipair-aipair-smoke-*` という名前のセッションが残っていれば `tmux kill-session` で消してよい。
- **codex / claude が「ログインしていない」** → 各 CLI を一度単体で起動してログインしてから `aipair`。

---

## カスタマイズ

- **コマンド名を変える**: `~/.local/bin/aipair` をリネーム（PATH 上にあれば何でも可。他の 5 本はリネームしない）。
- **bridge の高さ / 左右比**: `aipair` 内の `split-window -l 17%`（下段の高さ）と `-l 28%`（codex の幅）を編集。
  - この比率になるのは**起動時**。`aipair` は分割の直前に、ウィンドウを起動元の端末の大きさ（tmux のステータス行を除く）へ合わせてから分割する
    （tmux の版や、同じ tmux サーバにつながっている他の端末の大きさに左右されない）。行数・列数は tmux が端数を切り捨てる（例: 184x46 の端末で bridge 7 行 / codex 51 列）。
  - **起動後に端末の大きさを変えると、比率は保たれない**（tmux は増減分を各ペインに配分する）。合わせ直すにはペインの境界をドラッグするか、`aipair stop` → `aipair` で起動し直す。
  - 端末が無い起動（cron・CI・標準入力が端末でない場合）は大きさを取れないので、tmux の既定の大きさのまま分割する。
- **bridge の初期表示件数**: `aipair` 内の `peer-log both --watch --last 15` の数値。
- **起動フラグ / 安全モード**: 既定（安全）は**フラグ無し＝通常の許可プロンプト**。`--unsafe` か `AIPAIR_UNSAFE=1` を付けると
  `claude --dangerously-skip-permissions` / `codex --dangerously-bypass-approvals-and-sandbox` で起動する（`aipair loop` は必須）。
  env で指定: `AIPAIR_CLAUDE_FLAGS` / `AIPAIR_CODEX_FLAGS`。**対話起動（`aipair` / `--unsafe`）は全体を差し替え**（空文字でフラグ無し＝危険フラグも外せる）。**`aipair loop` では危険フラグが必ず付与され除去不能**で、指定分は追加フラグとして足されるだけ（空指定でも危険フラグは残る）。
  例: `AIPAIR_CLAUDE_FLAGS="--model opus" aipair` ／ 危険フラグ付きの対話起動は `aipair --unsafe`。
  （VS Code の「🤖 単体起動」タスクは `tasks.json` に直書きしているのでそちらを編集。）
- **停止ワード・合図**: 上の「日本語の既定値と変更方法」。

---

## テスト・CI

```bash
bash tests/run-all.sh        # shebang で判別した全 bash/python3 スクリプトの bash -n / compile / shellcheck（入っていれば）+ tests/ 以下すべて
```

| テスト | 対象 | 方式 |
|---|---|---|
| `tests/session-name.sh` | `aipair name` / `stop` / 実起動のセッション名解決（衝突・旧名引き継ぎ・大小文字・collision） | 専用ソケット `tmux -L` の隔離サーバー。本番ペアには触れない |
| `tests/pane-layout.py` | 起動直後のペイン比率（端末 2 サイズ・他の端末が接続中・ステータス行 0 / 2 行・tmux 内からの起動・端末なし・起動後の端末サイズ変更への追従） | 専用ソケット `tmux -L` の隔離サーバーに、大きさを指定した擬似端末から実起動して `list-panes` を読む |
| `tests/launch-cmds.sh` | 各ペインに打ち込む起動行（クォート・`AIPAIR_*` の真偽値・シェル断片のフラグ） | `AIPAIR_DRY_RUN=1` の出力を実際にシェルで評価し、シムが受け取った argv を比較 |
| `tests/codex-follow.py` | Codex rollout の探索・追従・増分インデックス | 一時ディレクトリの fixture。`~/.codex` は読まない |
| `tests/relay-parsers.py` | 停止ワード判定・env 解析・ペイン特定・プラン/質問ダイアログ検出・ターン完了検出・transcript パーサ | `tmux` / 画面キャプチャをモック |

GitHub Actions（`.github/workflows/ci.yml`）が push / PR ごとに同じ `tests/run-all.sh` を **3 lane の matrix**（`fail-fast: false`）で回す。ubuntu-latest（26.04）には setup-python の 3.8 が無いので、対応下限 Python の lane だけ ubuntu-24.04 で回し、ほかは ubuntu-latest:

| lane | Python | tmux |
|---|---|---|
| 対応下限 Python | **3.8**（`aipair-install.sh` の要件） | distro（ubuntu-24.04 の apt, 3.4 系） |
| 現行 Python | 3.13 | distro（ubuntu-latest の apt, 26.04 は 3.6 系） |
| 対応下限 tmux | 3.13 | **3.1**（`split-window -l 30%` の下限）を **release tarball からソースビルド**（SHA-256 pin・展開前に検証、`tmux -V` が厳密に `tmux 3.1` かも assertion） |

`run-all.sh` は shebang で判別するので、relay・`aipairlib` パッケージの各モジュール・peer-log・`.py` テスト、および shell テストが `python3` として起動する全経路がその lane の Python で走る。`session-name.sh` は実 tmux が < 3.2 なら `#{session_path}` 依存の採用/衝突ケースを skip（3.1 では安全な非採用に縮退。`[10]` の 3.1 シミュレーションが被覆）。shellcheck は全 lane で apt 導入。

### nightly（実 CLI・`.github/workflows/nightly.yml`）

ci.yml は claude/codex を**モック**する（速く hermetic だが実 CLI の変化に盲目）。そこで nightly は**実 claude/codex を npm 導入**して 2 つの独立 job で回す（どちらが壊れたか切り分けるため）:

| job | 版 | secrets | 目的 |
|---|---|---|---|
| `upstream-latest-smoke` | **最新** claude/codex | 不要 | 上流 CLI が今日壊れていないか（install・`--version`・aipair の実起動形・3 pane 起動）。赤 = 上流の変化 |
| `authenticated-e2e` | **`TESTED_VERSIONS` に pin** | ANTHROPIC/OPENAI（無ければ E2E は self-skip） | aipair 自身の round-trip 回帰。既知良好版で赤 = aipair の退行。3シグナル（claude が nonce を完全一致で返す／codex が実応答＝poke turn の非空 last_agent_message／relay が claude へ poke 返し）で fail-closed |

pin 版は `corelib.TESTED_VERSIONS` を実行時に読むのでコード/README とドリフトしない。**round-trip（poke→返信→relay 返し）は aipair の実運用そのもの（サブスク認証の Claude Code × Codex CLI を実機で並走）で実証される**。`authenticated-e2e` は **API キー認証で headless に回す opt-in の回帰 job**（secrets があれば走る／無ければ self-skip）であって**リリースの必須ゲートではない**（サブスク認証＝実利用経路とは別経路のため）。
TUI 本体（Claude Code / Codex CLI の実画面）は CI では動かせないため、ダイアログ検出などは**画面キャプチャの fixture** で固定している。実 UI が変わった時は fixture ごと更新すること。

## 制約・既知の限界

- **1 つの canonical CWD につき aipair セッションは 1 つ**。セッション名は正規化パス由来（`aipair-<ディレクトリ名>-<sha1>`、上記「使い方」参照）なので、同じディレクトリで `aipair` を再実行しても**既存ペアに attach するだけ**——2 つ目の独立ペアは起動しない。同一リポジトリを**並行して**回したい時は **`git worktree` で作業ディレクトリを分ける**（worktree ごとに別 CWD → 別セッション名 → 別ペア。`peer` の帰属も CWD 単位で分離される）。
- 配置先 `~/.local/bin` 固定（上記）。`--prefix` のような指定はない。
- 停止ワード・連続モードの合図・relay ペインのタイトルは日本語が既定（env で変更可。タイトルは固定）。
- `aipair` は起動後に必ず attach する（`--no-attach` は無い）。非 TTY から呼ぶと attach だけ失敗するがセッションは作られる（インストーラの疎通確認はこれを利用）。
- Claude Code / Codex CLI の画面文字列（「Would you like to proceed?」「Chat about this」等）に依存する機能（プランレビュー・質問リレー）は、両 CLI の UI 変更で動かなくなりうる。検証済み版は「必要環境」の表を参照。
- macOS は未検証。Windows ネイティブは対象外。

---

## セキュリティ

aipair は `aipair loop` で **権限バイパスした2つの AI CLI を tmux 上で自走**させます。**サンドボックスは提供しません**——エージェントはあなたの権限でコマンド実行・ファイル編集・git 操作を行います。要点:

- **信頼できるリポジトリ・タスクにだけ `--unsafe` / `aipair loop` を使う。** 信頼できない内容（他人の repo・issue 本文・依存物の README 等）はプロンプトインジェクション経由で任意コード実行になり得ます。使い捨て環境（コンテナ／VM／専用ユーザー）で回してください。
- **ペア稼働中に秘密を貼らない。** `peer`/relay は相手のトランスクリプト（全履歴）を読み、その出力は**相手エージェントのツール結果として相手のクラウドへ送られ得ます**（Claude 側履歴が OpenAI へ、Codex 側履歴が Anthropic へ——**クロスプロバイダー境界**）。aipair のプロセス自体は送信しませんが、突き合わせ設計上この情報フローは不可避です。
- **push は要レビュー運用に。** バイパスモードではエージェントが自律 push し得ます。
- 既定の対話起動（`aipair`）は許可プロンプトを維持します。`aipair loop` は `--unsafe` 必須で、付けないと起動を拒否します。

攻撃対象面・境界・緩和策の詳細と**脆弱性の報告方法**は [`SECURITY.md`](SECURITY.md) を参照（公開 issue ではなく GitHub の private vulnerability reporting を使ってください）。

---

## 版・リリース

現在の版は `aipair --version`（`aipair-relay --version` も同じ）で確認できる。版の source of truth は
`bin/aipairlib/__version__`（**リリース間の main は `X.Y.Z-dev.N`**＝開発版。main のチェックアウトがリリース版を名乗らないようにするため。suffix を外すのはリリースコミットだけ）、リリースは git タグ `v<version>` とその GitHub Release（`v*` タグの push で
`.github/workflows/release.yml` が tag==`__version__` を検証して発行）。変更履歴は [CHANGELOG.md](CHANGELOG.md)、
手順は [RELEASING.md](RELEASING.md)。`tests/doc-sync.py` が `__version__`・CHANGELOG の最上位の版セクション（発行前は `## [X.Y.Z] — unreleased`／発行後は `## [Unreleased]` の下の dated 版。日付は tag push 前の release commit で付与）・
`--version` 出力の一致を強制する（版ゲートの `TESTED_VERSIONS`＝検証済み claude/codex 版とは別物）。

## ライセンス

MIT License — Copyright (c) 2026 InOutVillage. 詳細は [`LICENSE`](LICENSE)。
