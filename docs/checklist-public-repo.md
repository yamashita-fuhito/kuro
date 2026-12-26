# 公開リポジトリ安全設定チェックリスト

順番は「公開範囲 → 課金と実行権限 → 秘密 → 監視」です。上から押してください。

| # | 場所 | 操作 | 理由 | 確認日 |
|---|---|---|---|---|
| 1 | アカウント Settings → Password and authentication | 2FAを有効化 | アカウント乗っ取り＝全公開リポジトリの改変 |  |
| 2 | リポジトリ Settings → General → 最下部 Danger Zone → Change visibility | Public にする | Actions分数が無制限になる |  |
| 3 | Settings → General → Features | Issues ON / Wiki・Discussions・Projects OFF | 入口を1つに絞る。荒らし面を減らす |  |
| 4 | Settings → General → Pull Requests | 「Automatically delete head branches」ON | ゴミを残さない |  |
| 5 | Settings → Actions → General → Actions permissions | Allow all actions のままでよい | ただしworkflow側でSHA固定する |  |
| 6 | Settings → Actions → General → Workflow permissions | Read repository contents permission を選択（Read and writeにしない） | 既定を最小にし、workflowが必要分だけ上げる |  |
| 7 | 同画面 → Fork pull request workflows | Require approval for all outside collaborators | 外部forkでクォータを焼かれない |  |
| 8 | 同画面 → 「Allow GitHub Actions to create and approve pull requests」 | OFF | 権限を増やさない |  |
| 9 | Settings → Secrets and variables → Actions | GEMINI_API_KEY を登録（値は控えておく） | コードに書かない |  |
| 10 | Settings → Code security | Secret scanning と Push protection をON | 誤コミットを入口で止める（公開リポジトリは無料） |  |
| 11 | Settings → Code security | Dependabot alerts をON | 依存の穴を検知 |  |
| 12 | Settings → Branches | ルールセットは作らない（当面） | botがmainへ直接pushするため。守るとRUNLOGが詰まる |  |
| 13 | Actions タブ → night-draft → Run workflow | 手動で1回だけ実行 | 初回疎通。ログにキー文字列が無いことを目視確認 |  |
| 14 | 依頼箱Issueにテスト依頼を1件コメント | 下書きが付くことを確認 | 実運用と同じ経路で確かめる |  |
| 15 | 上記テスト分を採用せず放置 | — | 初日から本番扱いにしない |  |

## 注意

- 10番を飛ばすと、.env を誤コミットした瞬間にキーが公開される。順番を守る。
- 公開した時点で、customer_terms.txt の顧客名は公開される。嫌なら中身を伏せ字にする。
- 3番でIssuesをONにした後、外部からのスパムIssueが来たら #7 の承認設定が効いているか確認する。
