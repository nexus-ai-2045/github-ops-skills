# Dependabotパッチ更新の自動マージ

Dependabotが作るパッチ更新のPRを、検査がすべて通った時だけ自動でスカッシュマージする再利用ワークフローです。
`.github/workflows/dependabot-patch-automerge.yml`が本体で、各リポジトリには呼び出し側だけを置きます。
AIの呼び出しはありません。

## 呼び出し側（各リポジトリで変える部分は `workflows` の一覧と固定するコミットだけ）

```yaml
name: Dependabotパッチ更新の自動マージ

on:
  workflow_run:
    workflows: ["そのリポジトリの検査のワークフロー名"]
    types: [completed]

permissions: {}

jobs:
  automerge:
    permissions:
      contents: write
      pull-requests: write
      checks: read
      statuses: read
    uses: nexus-ai-2045/github-ops-skills/.github/workflows/dependabot-patch-automerge.yml@<40桁のコミットSHA>
```

## マージする条件（すべて満たした時だけ）

1. 検査のワークフローが`success`で終わり、起動元がDependabotの`pull_request`である
2. 開いているPRが1件に特定でき、作者が`dependabot[bot]`で、下書きでない
3. mergeableで、衝突（`dirty`）が無い
4. コミットがDependabotの署名済み1件である
5. 更新がすべてパッチである（コミットのメタデータから判定。判定できなければマージしない）
6. 検査が1件以上あり、このワークフロー自身を除くすべてが成功・スキップ・中立のどれか

## 実行時間と止まり方

- 検査の完了を待たない。検査のワークフローが終わるたびに起動し、途中なら何もせず終わる
- Dependabot以外・失敗した実行ではジョブ自体が開始されず、実行時間を使わない
- 1回は十数秒（課金は1分単位で切り上げ）
- Actionsが課金や上限で動かない時は何も起きず、PRはそのまま残る

## 制約

- `GITHUB_TOKEN`によるマージは次のワークフローを起動しない。mainへのpushを合図にする検査は動かない
- 検査がGitHub Actions以外（外部のステータス）で、最後のActionsの完了より後に終わる場合は、マージされずに残る
- `dependabot/fetch-metadata`は`workflow_run`のペイロードで動かないため使わず、同じ元（コミットのメタデータ）を自前で解釈する
- このリポジトリの他のワークフローと異なり、書込み権限を使う
