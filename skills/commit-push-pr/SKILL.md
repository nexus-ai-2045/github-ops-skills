---
name: commit-push-pr
description: 変更を commit → push → PR 作成まで扱う。まず操作モードを commit-only / push / pr に分ける。「push して PR まで」「PR 出して」「commit push pr」と言われたら使用する。main への push / PR 作成は必ずユーザー確認を挟む。明示的に commit のみを依頼された場合は commit-only として、push/PR 用の確認や fetch を要求しない。PR 状況確認 (pr-status)、マージには使わない。
---

# /commit-push-pr

現在の変更を、明示された操作境界まで実行する。commit-only はローカルコミットで終了し、push と PR 作成は実行しない。

## 操作モード

依頼を最初に次のいずれかへ固定する。

- `commit-only`: 意図したパスだけを検査してローカルコミットする。明示的なコミット依頼がある場合、コミットメッセージの再確認は省略してよい。メッセージが曖昧な場合だけ確認する。
- `push`: 既存コミットを指定されたリモート・ブランチへ配送する。push直前に対象、OID、リモート、権限境界を確認する。
- `pr`: push済みの対象についてPRを作成する。PR本文・base・head・visibilityをread-backし、PR作成直前に確認する。

`commit-only` では、push/PR用のlive base fetch、GitHub CI確認、PR本文作成を必須にしない。ローカルhook、secret検査、ratchet、意図したパス限定、差分レビューは維持する。

モード別の進行（他モードの手順へ勝手に入らない）:

- `commit-only`: 手順 1（fetch なし初期化）→ 2〜7a（ローカル commit）→ 8。push / PR 作成はしない
- `push`: 手順 1（live-base fetch）→ 5 → 7b（push）。手順 2〜4 と 7a の `git commit` は飛ばす
- `pr`: 手順 1（live-base fetch）→ 5〜6 → 7c（PR 作成）。手順 2〜4・7a・7b は飛ばす

「commit して push して PR」など複数段の依頼は、各段を対応モードで順に実行し、次段へ進む前に境界を確認する。

## 手順

1. `git status` と、対象モードに入る差分全体で変更内容を確認
   - 一時 index に意図した path だけ stage して差分を取る。作業ツリーと本物の index は触らない
   - `INTENDED_PATHS` は承認済みの関連ファイルを明示する。未 staged・staged・未 trackedのうち
     そのpathだけを一時indexへ取り込み、無関係差分やcredential候補をレビュー対象・commit対象へ混ぜない
   - `REVIEWED_TREE` / `reviewed_head`（および `push` / `pr` の `LIVE_BASE`）は
     `$(git rev-parse --git-dir)/pr-self-review/` へ書く。手順 7 は承認を挟んだ別 shell で動くので、
     変数のままでは消える。`.git` 配下なので commit 対象にも `.gitignore` の対象にもならない
   - 素の `git diff` は未 staged だけ、`git diff "$DIFF_BASE"` は未 tracked を落とす。
     どちらも手順 7 が扱う範囲より狭く、新規 file が確認を素通りする

   ### 1a. `commit-only`（fetch なし。同じ review state を書く）

   現在の `HEAD` を基準に意図したパスだけを一時 index へ取り込み、fetch なしでレビューする。
   手順 7a が読む `reviewed_tree` / `reviewed_head` をここで必ず作る（作らないと fresh checkout で
   `cat: ... reviewed_tree: No such file or directory` になる。前回 run の stale も残さない）。

     ```bash
     set -Eeuo pipefail
     STATE="$(git rev-parse --git-dir)/pr-self-review"   # .git配下。commit対象に入らない
     mkdir -p "$STATE"
     rm -f "$STATE/reviewed_tree" "$STATE/reviewed_head" "$STATE/live_base"

     INTENDED_PATHS=(<approved path 1> <approved path 2> ...)
     if ((${#INTENDED_PATHS[@]} == 0)); then echo 'no intended paths'; exit 2; fi
     TMPIDX_DIR=$(mktemp -d)
     trap 'rm -rf "$TMPIDX_DIR"' EXIT
     TMPIDX="$TMPIDX_DIR/index"
     GIT_INDEX_FILE="$TMPIDX" git read-tree HEAD
     GIT_INDEX_FILE="$TMPIDX" git add -A -- "${INTENDED_PATHS[@]}"
     # commit-only の差分基準は現在の HEAD（配送用 base は使わない）
     GIT_INDEX_FILE="$TMPIDX" git diff --cached HEAD
     REVIEWED_TREE=$(GIT_INDEX_FILE="$TMPIDX" git write-tree)

     # 手順7aは別shellで動く。変数は消えるのでfileへ残す（live_base は書かない）
     printf '%s\n' "$REVIEWED_TREE" > "$STATE/reviewed_tree"
     printf '%s\n' "$(git rev-parse HEAD)" > "$STATE/reviewed_head"
     printf 'REVIEWED_TREE=%s DIFF_BASE=HEAD\n' "$REVIEWED_TREE"
     ```

   ### 1b. `push` / `pr`（live-base fetch）

   下記の live-base fetch を行い、配送対象の差分をレビューする。この fetch 用コードブロックは
   `push` / `pr` のときだけ実行する。

     ```bash
     set -Eeuo pipefail
     STATE="$(git rev-parse --git-dir)/pr-self-review"   # .git配下。commit対象に入らない
     mkdir -p "$STATE"

     # shallow cloneでは merge-base が祖先を見つけられない。先に深さを回復する
     if [ "$(git rev-parse --is-shallow-repository)" = true ]; then
       git fetch --unshallow origin <base> || git fetch --deepen=2147483647 origin <base>
     else
       git fetch origin <base>
     fi
     LIVE_BASE=$(git rev-parse FETCH_HEAD)
     DIFF_BASE=$(git merge-base FETCH_HEAD HEAD)

     INTENDED_PATHS=(<approved path 1> <approved path 2> ...)
     if ((${#INTENDED_PATHS[@]} == 0)); then echo 'no intended paths'; exit 2; fi
     TMPIDX_DIR=$(mktemp -d)
     trap 'rm -rf "$TMPIDX_DIR"' EXIT
     TMPIDX="$TMPIDX_DIR/index"
     GIT_INDEX_FILE="$TMPIDX" git read-tree HEAD
     GIT_INDEX_FILE="$TMPIDX" git add -A -- "${INTENDED_PATHS[@]}"
     GIT_INDEX_FILE="$TMPIDX" git diff --cached "$DIFF_BASE"
     REVIEWED_TREE=$(GIT_INDEX_FILE="$TMPIDX" git write-tree)

     # 手順7は別shellで動く。変数は消えるのでfileへ残す
     printf '%s\n' "$REVIEWED_TREE" > "$STATE/reviewed_tree"
     printf '%s\n' "$LIVE_BASE"     > "$STATE/live_base"
     printf '%s\n' "$(git rev-parse HEAD)" > "$STATE/reviewed_head"
     printf 'REVIEWED_TREE=%s DIFF_BASE=%s LIVE_BASE=%s\n' "$REVIEWED_TREE" "$DIFF_BASE" "$LIVE_BASE"
     ```

   - 初回 push（remote に `<base>` が無い / HEAD が unborn）はこの手順の対象外。
     `git fetch` が exit 128 で止まり、`read-tree HEAD` も通らない。
     その場合は **手順 1 をレビュー範囲の宣言だけに読み替える**:
     `DIFF_BASE` を空文字にし、`GIT_INDEX_FILE="$TMPIDX" git diff --cached` （base 指定なし）で
     全 file を差分として出し、同じセルフレビューを当てる。`LIVE_BASE` は記録せず、
     PR wrapper も使わない（初回 push に PR は存在しない）
   - `git fetch` を先に通してから `FETCH_HEAD` で解決する。`origin/<base>` の remote-tracking ref は
     古い・single-branch cloneに無い・force-push前を指す、のいずれもありうる。fetch が失敗したら
     `set -Eeuo pipefail` でここで止まる（古い値のままレビュー範囲を決めない）
2. （`commit-only` のみ）`git log --oneline -5` で最近のコミットスタイルを確認
3. （`commit-only` のみ）変更内容を分析してコミットメッセージをドラフト
   - repo固有のコミット規約があれば、その規約を優先する
   - 規約がなければ、日本語または英語から変更内容に合う言語を選ぶ
   - Conventional Commitsのtype/scope、コード識別子、API名は英語のままでよい
4. （`commit-only` のみ）コミットメッセージを決める。ユーザーが明示的にコミットを依頼済みで、メッセージも具体的なら再確認しない。依頼が「コミットして」だけでメッセージが未指定の場合は、短い案を提示して確認する。
5. skill と一緒に配布される `references/pr-self-review.md` のセルフレビューを、手順 1 で取った差分
   （`commit-only` は今回のローカルコミット範囲、`push` / `pr` はこれから配送する範囲。いずれも未 tracked の新規 file を含む）に当てる
   - 複数リポジトリのレビュー指摘を一般化した停止条件 R1〜R14 と、20 項目の確認表
   - 先に、同梱の `scripts/pr_review_preflight.py` で機械判定できる型（R6・R8）を、手順 1 の
     `REVIEWED_TREE`（承認した path だけの snapshot）の追加行に当てる。作業ツリーの無関係な変更や
     未 tracked file は見ない。読み順は確認表より前。機械で落ちる物は人の目で探さない

     ```bash
     set -Eeuo pipefail
     STATE="$(git rev-parse --git-dir)/pr-self-review"   # 手順1のshellは終了済み。fileから復元する
     REVIEWED_TREE=$(cat "$STATE/reviewed_tree")
     REVIEWED_HEAD=$(cat "$STATE/reviewed_head")
     if [ -f "$STATE/live_base" ]; then                  # push / pr
       PREFLIGHT_BASE=$(git merge-base "$(cat "$STATE/live_base")" "$REVIEWED_HEAD")
     else                                                # commit-only
       PREFLIGHT_BASE=$REVIEWED_HEAD
     fi
     # 一時の commit は push しない。名義の設定が無い環境でも作れるように仮の名前を渡す
     SNAPSHOT=$(git -c user.name=pr-review-preflight -c user.email=preflight@example.invalid \
       commit-tree "$REVIEWED_TREE" -p "$PREFLIGHT_BASE" -m pr-review-preflight)
     PREFLIGHT_DIR=$(mktemp -d)
     git worktree add --detach -q "$PREFLIGHT_DIR/tree" "$SNAPSHOT"
     status=0
     # <skill-dir> はこの SKILL.md のある場所
     python3 <skill-dir>/scripts/pr_review_preflight.py \
       --repo "$PREFLIGHT_DIR/tree" --base "$PREFLIGHT_BASE" || status=$?
     git worktree remove --force "$PREFLIGHT_DIR/tree"
     exit "$status"
     ```

     終了コード `1` は該当あり（直してから手順 1 をやり直す）、`2` は読めない・解析できない・git 失敗で、
     未確定を合格にしない R1 として停止する。初回 push（手順 1 の読み替え）は比較元が無いので、
     この検査は対象外として記録する。写しの正本は nexus_ai の `scripts/pr_review_preflight.py`。
     ここでは手で編集しない
   - 該当した項目は、直してから次へ進む。R1/R8/R11などの停止条件が `blocked` / `unknown`
     のままなら該当モードの操作を停止する。PR本文への事後説明は解除にならない。
     例外は、対象・影響・期限を明記した人間のリスク承認を commit・push より前に記録した場合だけ
     とする（mainへのpushには適用しない）
   - この file は生成物。手で編集しない (CI が本文 hash と配布コピー一致で検出する)
   - trusted gate workflow・検査器を変更する場合は、同じPRのhead側だけで承認しない。
     base側のprotected gate比較で停止し、別のtrusted changeとして隔離検証する
6. local検証とGitHub CIの対応を確認（`commit-only` ではGitHub CIの確認を省略し、ローカル検証と未実施項目だけを記録する。`push` はローカル検証と配送前確認に留め、PR作成用の CI 不足確認は `pr` で行う）
   - 実行したtest、build、lint、adapter検証を列挙する
   - `.github/workflows/`とGitHub上のworkflow/checkを読み取り専用で確認する
   - localだけで実行され、GitHub CIに対応するcheckがない項目を明示する
   - CIが不足している場合は、PR作成前に「CIを追加するか」を必ずユーザーへ確認する
   - workflow追加とrequired check設定は別操作として扱い、settingsを自動変更しない
   - `pr-self-review-trusted.yml` はbase側から候補を監査する advisory であり、PR head SHAに結び付く
     required checkではない。merge許可やrequired設定の証拠として扱わず、人間bootstrap判断を残す
   - 5 または 6 の修正を行ったら、手順 1 の完全差分を取り直し、セルフレビューを最初から再実行する
   - （`push` / `pr`）最終レビューで、`DIFF_BASE`（差分の共通祖先）と `LIVE_BASE`（fetch 後の `FETCH_HEAD`）を
     分けて記録する。PR wrapperの `--expected-base-sha` には `LIVE_BASE` を使う。あわせて branch、prospective diff、
     `git write-tree` の `REVIEWED_TREE` を記録する。
     照合は手順 7a が commit の前後で行う（値は `$(git rev-parse --git-dir)/pr-self-review/` 経由で渡す）。
     PRのbase SHAが変わった場合は、
     head SHAが同じでも旧レビューを再利用しない。再検査は手順 1 をやり直す
     （新しい base を fetch し直して `DIFF_BASE` / `LIVE_BASE` / `REVIEWED_TREE` を取り直し、
     セルフレビューを最初から実行する）。これは skill 同梱物だけで完結する。
     配布先に `.github/workflows/pr-self-review-trusted.yml` がある場合に限り、
     `workflow_dispatch` にPR番号を渡したbase側監査を追加で回してよい（必須ではない）
7. 承認されたら: **現在のモードの節だけ**を実行する（他節へ入らない）。

   ### 7a. `commit-only` のみ — ローカル commit

   - 手順 1 の `INTENDED_PATHS` と同じ path だけを `git add` でステージングする
   - `cc-commit.sh --only` を使う場合、ディレクトリを渡すと scope 外判定が配下 file を個別展開せず
     20 件で打ち切られるため、配下 file が無警告で reset され commit から漏れることがある
     （実測: 2026-09-18、dir 2 つで 20 file 漏れ・2 commit に分裂）。`--only` には常に
     `git status --porcelain` / `git ls-files` で展開した file path だけを渡す
   - **commit する前後の両方**で、tree が `REVIEWED_TREE` と一致することを確認する

     ```bash
     set -Eeuo pipefail
     STATE="$(git rev-parse --git-dir)/pr-self-review"
     REVIEWED_TREE=$(cat "$STATE/reviewed_tree")   # 手順1のshellは終了済み。fileから復元する
     case "$REVIEWED_TREE" in [0-9a-f][0-9a-f]*) ;; *) echo 'reviewed tree missing'; exit 2 ;; esac
     test "$(git rev-parse HEAD)" = "$(cat "$STATE/reviewed_head")" \
       || { echo 'HEAD moved since review'; exit 2; }

     # (1) commit 前: git add より前から index に残っていた無関係な stage 済み entry を検出
     test "$(git write-tree)" = "$REVIEWED_TREE" || { echo 'index differs from reviewed tree'; exit 2; }

     git commit ...

     # (2) commit 後: pre-commit hook が index を書き換えた場合はここで初めて分かる。
     #     検出だけでは未レビューの commit が残るので、必ず巻き戻す
     if [ "$(git rev-parse 'HEAD^{tree}')" != "$REVIEWED_TREE" ]; then
       git reset --soft HEAD@{1}
       echo 'a hook rewrote the tree; commit rolled back. re-review from step 1'
       exit 2
     fi
     rm -f "$STATE/reviewed_tree" "$STATE/reviewed_head" "$STATE/live_base"
     ```

     `REVIEWED_TREE` は手順 1 の shell 変数ではなく **file から読み直す**。承認を挟むため
     手順 7 は別 shell で動き、変数は消えている（空文字と比較して常に停止してしまう）
   - hook を `--no-verify` で無効化しない。ratchet や secret 検査を同時に外すことになる。
     hook に書き換えられたら **commit を巻き戻して手順 1 からやり直す** のが正しい復帰手順
   - commit が終わったら手順 8 へ進む。`commit-only` ではここで push / PR 作成へ進まない

   ### 7b. `push` のみ — 既存コミットの配送

   - `git commit` や新規ステージングはしない（入力は既存コミット）
   - 対象 OID・remote・branch・権限境界を push 直前に再確認する
   - `git rev-list --count origin/main..HEAD`（または配送先 tracking）で未push数をチェック
   - 未pushが1件以上 → 「未push {N}件。pushする？」とユーザーに確認（未解決の停止条件があれば確認前に停止）
   - 承認 → **canonical push wrapper があれば必ずそれを経由する**。運用側に push gate を
     置いている環境では、raw `git push` は branch と commit OID の束縛を伴わない直接
     呼出しとして既定 policy に落ち、code を含む変更が deny される。wrapper は current
     branch と OID を gate へ渡すため、同じ commit でも branch push が通る
     （実測: 同一 commit で raw push は scope policy deny、wrapper 経由は ALLOW）。
     - **発見方法**: ホーム直下の固定相対 path `$HOME/Projects/shared/scripts/cc-push-resolved.sh`
       を存在確認する（`skills/new-repo-bootstrap/scripts/bootstrap_repo.py` の
       `DEFAULT_PUSH_WRAPPER` と同じ契約。環境変数で経路を上書きする仕組みはない）。
       存在すれば wrapper あり、無ければ wrapper 無しと確定させ、
       「見つけられていない」可能性を疑って探し直さない
     - **呼び出し方**: `bash <wrapper> --repo <このリポジトリの作業ディレクトリ絶対 path> --branch <push する branch 名>`
       （`--repo` は push 対象の checkout、`--branch` は push する branch。値を省略しない）
     - **wrapper が無い場合**: raw push へ自動で落ちない。停止し、「canonical push wrapper が
       見つからない。push を手動で行うか、wrapper の場所を教えてほしい」と人間に確認してから、
       承認を得た上でのみ mainなら `git push origin main`、ブランチなら
       `git push -u origin <branch>` を使う
   - deny されたら手段を変えて再試行しない。canonical wrapper や既定経路が既に無いかを
     先に確認する（正規経路があるのに raw で当たって deny され、人間に手作業を振るのが
     典型的な失敗）
   - 拒否 → pushスキップして手順 8 へ
   - push失敗（オフライン等） → エラーを伝えて終了（次回に持ち越し）
   - identity 検査が `Invalid revision range <remote>..<local>` で落ちるときは、remote head が
     local に無い。該当 branch を fetch してから再実行する（別 session や GitHub 側の操作で
     同 branch が進んでいる）
   - push が終わったら手順 8 へ進む。`push` モードではここで PR 作成へ進まない

   ### 7c. `pr` のみ — push 済み対象の PR 作成

   - `git commit` / push はしない（入力は push 済みの head）
   - ブランチの場合、PR title/bodyを日本語でドラフトし、ユーザーへ提示して確認
   - PR title/bodyはUTF-8の一時ファイルへ保存し、shell展開を避けて次のgateを必ず実行する
     `github-ops-check-pr-japanese --title-file <title-file> --body-file <body-file> --json`
   - gateが`READY`のときだけ、現在の会話でPR作成承認を再確認する
   - 承認後、次のwrapperで`gh pr create --body-file`と作成後read-backを実行する
     `github-ops-create-pr --repo <owner/name> --base <base> --head <branch> --repo-root . --account-map <account-map> --expected-base-sha <base-sha> --expected-head-sha <head-sha> --expected-visibility PRIVATE --title-file <title-file> --body-file <body-file> --confirm --json`
   - wrapperが`UNKNOWN`または`BLOCKED`なら、PRを編集・再作成せず停止して報告する
8. 結果を返す

## 注意事項
- mainへのpushはユーザー確認を得てからOK
- .env, credentials.json 等のシークレットファイルはステージングしない
- コミットメッセージはユーザー確認後に実行
- ユーザー向け文書とPR title/bodyは日本語を既定にする
- PR body には **`## 概要` のような日本語 ATX 見出し（`#`〜`######` で始まる行）を最低 1 つ含める**。
  日本語 gate (`check_pr_metadata` / `body_has_japanese_heading`) は ATX 見出し行だけを見出しとして
  認識する。`概要\n====` のような Setext 見出しは見出しとして認識されず、本文中に日本語があっても
  gate は「日本語の見出しがありません」で落ちる（`test_japanese_setext_heading_does_not_replace_required_atx_heading`
  が固定している契約）。`## manifest hash` のような英語だけの見出ししか無い場合も同様に落ちる。
  落ちた後に body を直しても、失敗した run を rerun するだけでは通らない（run は作成時点の body を
  再検査する）。head を進めて check を作り直すか、body 修正後の新しい run で置き換える
- `check_pr_japanese.py`を通さない直接の`gh pr create`は実行しない
- wrapper内のidentity、期待visibility、権限、clean、local/remote head SHA、live base SHA preflightを省略しない
- visibilityは既定`PRIVATE`とし、公開repositoryでは人間承認後に限り`--expected-visibility PUBLIC`を明示する。visibility自体は変更しない
- PR作成後はtitle/body/base/headをread-backし、承認済み入力との一致を確認する
- `gh` CLIが使えない場合はgit push URLを表示して手動PR作成を案内
- 公開協業 repo は push 前に local-verify-before-pr と、名義を手元で確かめる私的メモ (memory) を確認
- **base 追随は「remote branch を fetch + merge で取り込む」のが第一手順。** GitHub の
  "Update branch" ボタンは base の merge commit を GitHub 名義で head に積む。これを
  ローカルで再現するには、`git fetch origin <branch>` で `origin/<branch>` を取り込み、
  ローカル feature branch へ `git merge origin/<branch>`（fast-forward で済めばそのまま）する。
  この merge commit は `origin/<branch>` の子孫になるため、`origin/<branch>..<local>` という
  identity 検査の revision range には、ローカルで加えた変更とローカル名義の解消 merge
  しか入らない（`r1..r2` は r1 から到達可能な commit を除外する、という git の revision-range
  の意味論どおり）。push も fast-forward のまま通り、identity gate は deny しない。
  - 追加 push の予定が残っている間は GitHub の "Update branch" ボタンは押さない
    （それは相当する取り込みを GitHub 側で行うだけで、上記のローカル取り込みで代替できる）
  - 通常はこの取り込み手順を先に試す。取り込み後も identity gate が deny する、あるいは
    conflict が解消できない等で **実際に失敗した場合に限り**、最後の手段として base から
    作り直した branch に載せ替えて PR を差し替える（force push で履歴を書き換えない）
  - 追随が最後の 1 手で、ローカル取り込みの必要がすでに無いなら "Update branch" で閉じてよい

## PR 作成 wrapper が BLOCKED になる典型と、正しい戻し方

`create_pr_with_japanese_gate.py` が `BLOCKED` を返したとき、**PR を編集・再作成せず停止する**のは
そのままでよい。ただし停止の原因は下の 5 件がほとんどで、いずれも設定変更なしで解消できる。
原因を確かめずに「PR を作れない」と人へ返さない (2026-09-06 に 3 session が同じ壁で止まった)。

| code | 原因 | 戻し方 |
|---|---|---|
| `account_map_invalid` | `--account-map` に Markdown 正本を渡した。frontmatter と本文で複数 YAML document になり parse に失敗する | machine-readable 投影 `Documents/references/github-account-repo-map.github-ops.yaml` を渡す。これは `shared/scripts/export_github_ops_account_map.py` が Markdown から生成し、`--check` で drift を検出できる |
| `active_login_mismatch` | global の active account が期待 identity と違う | **`gh auth switch` は使わない** (他 session の GitHub 作業を巻き込む)。当該コマンドのプロセスにだけ `export GH_TOKEN=$(gh auth token -u <expected_login>)` を渡す。token を画面や log へ出さない |
| `repository is not mapped` | 対象 repo が account map に未登録 | 台帳へ 1 行足す。**push_gate は owner 導出で通るのに wrapper は明示 entry を要求する**という非対称があり、未登録 repo では push は通って PR だけ作れない |
| visibility 不一致 | `--expected-visibility` が実際と違う | 先に `gh repo view <owner/name> --json visibility` で確認する。visibility 自体は変更しない |
| `worktree_not_clean` | untracked file (lockfile 等) が残っている | commit するか、PR 作成の間だけ退避して戻す。`.gitignore` を書き換えて回避しない |

`push_gate` 側の identity 混在 (`range_identity`) で止まった場合:

- 原因は多くの場合、`git merge` で作った merge commit が既定の個人名義になっていること
- `git -c user.name=... -c user.email=... commit --amend --no-edit --reset-author` で名義を揃えてから push する
- **push 済みの commit を amend しない**。force push が要る形になる。既に amend してしまったら
  `git reset --soft <push 済み sha>` で戻し、訂正を追加 commit として積む
