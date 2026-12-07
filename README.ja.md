# ai-radar

> AI / LLM ニュースアグリゲーター（公開 RSS・Atom、ローカル MCP、Discord webhook）

[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![Python](https://img.shields.io/badge/python-3.11%2B-blue.svg)](https://www.python.org/)

**ai-radar** は AI / LLM 領域の公式リリース、論文、ニュースレター、製品アップデートを
英語・日本語の有効な 26 ソースから自動収集します。利用方法は 3 つあります。

1. **公開 RSS・Atom フィード**。GitHub Pages でメインの `feed.xml` と `feed.atom`、タグ別の Atom フィード `tags/<tag>.xml` を公開する構成です。タイトル・短い抜粋・元記事リンク・出所を掲載します。
2. **ローカル MCP サーバー**。Claude Desktop / Claude Code から stdio で接続し、ローカルの SQLite DB を検索します。
3. **Discord webhook**。記事 5 カテゴリと、ベンチマーク・GitHub Trending の差分 2 カテゴリを、設定済みのカテゴリ別 webhook または共通 webhook へ通知します。

姉妹プロジェクト [qa-radar](https://github.com/Y-Kanekoo/qa-radar) と同一の
`crawler / publisher / tagger / summarizer` コアを共有していますが、AI/LLM 用に
ソース・タグ・ハイプフィルタ・信頼度Tierを差し替えています。

## 開発状況

Phase 0〜4a と Phase 5 は実装済みで、現在の DB スキーマは v6 です。
Phase 4.5 は未実装です。Phase 6 は第 1 段階まで導入済みです。

| Phase | スコープ | 状態 |
|-------|---------|------|
| 0. 基盤 | Clone + RSS 11ソース + AI 12タグ + テスト緑化 + Discord 1ch | ✅ |
| 0.5. スクレイパー | 9 ソース追加（HTML スクレイパー 8 本、Atom 1 本） | ✅ |
| 1. 重複排除 5 層 + Discord 通知の振り分け | URL 正規化、Levenshtein、body_hash、引用スレッド、時系列クラスタ、カテゴリ別 webhook の解決 | ✅ |
| 2. 信頼度Tier + ハイプフィルタ + LLM fallback | Source tier scoring, hype detection, MCP tagging | ✅ |
| 3. ベンチマーク + GitHub Trending | LMArena + MTEB + GitHub Trending（スクレイピング）+ DB v5 スナップショット | ✅ |
| 3.5. ベンチマーク拡充 | BigCodeBench + AlpacaEval 追加。Open LLM v2 / HELM は見送り | ✅ |
| 4a. リアクション収集 | Discord message_id 保存 + Bot API でリアクション収集 + DB v6 `reactions` テーブル（スコアへの反映は no-op で 1.0 固定） | ✅ |
| 4.5. パーソナライゼーション | リアクションからの Bayesian（Beta 事後分布）推薦、A/B test、Trending キーワード動的化 | ⏳ |
| 5. 日本語 + Podcast | Zenn / Qiita / はてブ / Cognitive Revolution | ✅ |
| 6. core 抽出 | radar-core v0.1.0 を切り出し、第1段階で正規化・取得/解析データ型の利用開始 | 🚧 |

共有ライブラリ `radar-core` は v0.1.0 タグと lockfile のコミットで固定しています。
正規化処理と取得・解析のデータ型を共有化し、挙動差のある取得・解析本体と Discord 通知は維持します。
import 時の Webhook URL マスクは、意図したセキュリティ強化として適用します。
差分と次の段階の候補は [段階的導入メモ](docs/radar-core.md) を参照してください。

重複排除の判定条件は [英語 README](README.md#dedup-5-layer-phase-1) を参照してください。

## 集約ソース（26 ソース、Phase 0 + 0.5 + 5）

`config/sources.yaml` の有効 26 ソースは、RSS/Atom の直接取得 18 本と HTML
スクレイパー 8 本に分かれます。ベンチマーク・GitHub Trending の 5 取得元は別に登録されています。
Phase 5 の追加 6 本は 2026-10-31 に curl で HTTP 200 を確認し、RSS/Atom のパース、
robots.txt と公開規約も確認しました。
既存20本の確認日は2026-05-13のままです。`fetch_kind: rss` はAtom・RSS 1.0（RDF）を含みます。

| カテゴリ | ソース |
|---|---|
| **公式リリース（RSS）** | Hugging Face Blog, Google Research Blog, Microsoft AI News, Midjourney Updates, Sakana AI |
| **公式リリース（scraper）** | Anthropic News, Kimi Blog (Moonshot), Luma AI News, Black Forest Labs |
| **論文（RSS）** | arXiv cs.LG |
| **論文（scraper）** | Hugging Face Papers (Daily), Allen AI Blog |
| **ニュースレター（RSS）** | TLDR AI, Ben's Bites, Latent Space |
| **ポッドキャスト（RSS、category: newsletter）** | The Cognitive Revolution |
| **ツール / Code Editor（RSS）** | Windsurf, Replit |
| **ツール / Code Editor（scraper）** | Cursor |
| **日本語（RSS/Atom）** | Stockmark, Zenn LLM, Zenn 生成AI, Qiita LLM, Qiita 生成AI, はてなブックマーク AI |
| **日本語（scraper）** | ELYZA News |

Cognitive Revolution は既存の `newsletter` カテゴリ・Tier 3 です。配信条件を満たす
エピソードは newsletter 用 webhook または共通 webhook に通知します。
記事リンクのないエピソードは音声 enclosure の URL を参照先に使います。
音声の取得・再配信は行いません。Zenn・Qiita は Tier 4、はてブは Tier 5 です。
トピック・タグの重複記事には既存のソース横断重複排除が適用されます。

URL・取得間隔・確認日・利用条件は [config/sources.yaml](config/sources.yaml) を参照。

## AI 12タグ

`llm` / `agent` / `multimodal` / `rag` / `fine-tuning` / `benchmark` / `safety` /
`regulation` / `paper` / `release` / `tool` / `opinion`

[config/tag_rules.yaml](config/tag_rules.yaml) で定義。共起ルール、
ハイプキーワードフィルタ（Phase 2）、ソース固定タグに対応。

## ローカル MCP の設定

依存関係を導入したチェックアウトで、クライアント設定
（`claude_desktop_config.json` または `.mcp.json`）に以下を登録します。
収集済みの SQLite DB または GitHub Releases の `articles.db` が必要です。

```json
{
  "mcpServers": {
    "ai-radar": {
      "command": "uv",
      "args": ["--directory", "/path/to/ai-radar", "run", "--locked", "python", "-m", "ai_radar"]
    }
  }
}
```

DB は `AI_RADAR_DB_PATH`、チェックアウト内の `data/articles.db`、
OS の ai-radar キャッシュディレクトリ（macOS は `~/Library/Caches/ai-radar/articles.db`）
の順に解決します。既定で記事検索・一覧・詳細など 6 ツールを提供します。

## サブスク内完結方針

既定の構成では LLM API キーは不要です。MCP が返した記事データは、Claude Desktop /
Claude Code から契約中のサブスクリプションで要約できます。互換用の
`summarize_article` はオプションの `[ai]` extra と `ANTHROPIC_API_KEY` の
両方が利用可能なときに登録され、Anthropic API を呼び出します。

## 開発環境

Python 3.11+ と [uv](https://docs.astral.sh/uv/) が必要です。

```bash
git clone https://github.com/Y-Kanekoo/ai-radar.git
cd ai-radar
uv sync --locked --dev
uv run --locked pytest -v
uv run --locked ruff check .

# MCP サーバーをローカルで起動
uv run --locked python -m ai_radar
```

## ライセンス

MIT — [LICENSE](LICENSE) 参照。データ取扱いガイドラインは [NOTICE](NOTICE) を参照。

## Discord 通知の設定と運用

ローカル実行では環境変数、GitHub Actions では同名のリポジトリシークレットに webhook
URL を設定します。記事 5 カテゴリ（`RELEASE`、`PAPER`、`NEWSLETTER`、`TOOL`、`JP`）
は `crawl.yml`、差分 2 カテゴリ（`BENCHMARK`、`TREND`）は `benchmarks.yml` が扱います。
変数名は `AI_RADAR_DISCORD_WEBHOOK_<CATEGORY>` です。`PODCAST` は予約枠で、現在の
ポッドキャストは `NEWSLETTER` を使います。変数と配信内容の一覧は
[英語 README](README.md#discord-7-channel-webhook-phase-1) を参照してください。

カテゴリ別 webhook、共通の `DISCORD_WEBHOOK_URL` の順に参照します。両方未設定の場合は
exit 0 の運用保留で、正常な空結果や送信成功とは区別してログ・Actions summary に
記録します。設定済みの送信・保存失敗は exit 2 です。通知に失敗しても成功分の履歴を
含む DB 公開・Pages は継続し、別 job が workflow 全体に失敗を残します。
記事収集と通知は 09:00 / 15:00 / 21:00 JST、ベンチマーク・Trending の差分通知は
22:00 JST の定期実行です。両ワークフローは手動実行にも対応します。

記事通知は `uv run --locked python scripts/notify_discord.py --dry-run` で
webhook の設定や送信をせずに確認できます。マイグレーションは DB のメモリコピーに
対して行います。通常実行ではスコアが閾値未満の記事を抑制履歴に記録します。
Discord 受領後の保存失敗やタイムアウト、DB 公開失敗では再送重複があり得ます。

## 配信の検証範囲

| 機能 | ローカルでの検証 | 実環境での確認 |
|---|---|---|
| RSS / Atom | テスト用 DB からメイン・タグ別フィードを生成し、内容を確認する。 | GitHub Pages の公開 URL から取得できるか。 |
| MCP | テスト用 DB で stdio サーバーを起動し、問い合わせを実行する。 | 利用者の Claude Desktop / Claude Code から接続できるか。 |
| Discord | スタブで webhook の解決、通知結果、再試行を検証する。記事通知は `--dry-run` でプレビューできる。 | webhook の認証が通り、設定済みの各宛先に届くか。 |

実環境の確認は、公開先や通知先を用いた別の検証です。収集ワークフローが成功した場合も、
通知のスキップや対象なしがあり得ます。結果と件数は通知ステップのカテゴリ別サマリーで確認できます。
