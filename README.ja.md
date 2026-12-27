# ai-radar

> AI / LLM ニュースアグリゲーター（公開RSS + ローカルMCP + Discord webhook）

[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![Python](https://img.shields.io/badge/python-3.11%2B-blue.svg)](https://www.python.org/)

**ai-radar** は AI / LLM 領域の公式リリース、論文、ニュースレター、製品アップデートを
28 の有効なソース（英語 + 日本語）から自動収集し、以下 3 形式で配信します:

1. **公開 RSS フィード** — GitHub Pages でホスト
2. **ローカル MCP サーバー** — Claude Desktop / Claude Code から自然言語で問い合わせ
3. **Discord webhook** — 新着記事をカテゴリ別にプッシュ通知

姉妹プロジェクト [qa-radar](https://github.com/Y-Kanekoo/qa-radar) と同一の
`crawler / publisher / tagger / summarizer` コアを共有していますが、AI/LLM 用に
ソース・AI 12 タグ・ハイプフィルタ・信頼度 Tier を差し替えています。

英語版の README は [README.md](README.md) を参照してください。

## 開発状況

🚧 開発中（Phase 0〜4a・5 実装済み・DB スキーマ v6。Phase 6 は第1段階の利用開始済み。Phase 4.5 は未着手。2026-05-13 起動）。

| Phase | スコープ | 状態 |
|-------|---------|------|
| 0. 基盤 | Clone + RSS 11ソース + AI 12タグ + テスト緑化 + Discord 1ch | ✅ |
| 0.5. スクレイパー | +9 ソース（Atom 1 + HTML scraper 8: Sakana AI / Anthropic / HF Papers / Cursor / ELYZA / AI2 / Kimi / Luma / BFL） | ✅ |
| 1. 重複排除 5層 + カテゴリ別 webhook | URL正規化/`SequenceMatcher`/body_hash/引用元/時系列 + カテゴリ別 webhook | ✅ |
| 2. 信頼度Tier + ハイプフィルタ + LLM fallback | ソース Tier スコアリング、ハイプ検出、MCP によるタグ補完 | ✅ |
| 3. ベンチマーク + GitHub Trending | LMArena + MTEB + GitHub Trending（スクレイピング）+ DB v5 スナップショット | ✅ |
| 3.5. ベンチマーク拡充 | BigCodeBench + AlpacaEval 追加。Open LLM v2 / HELM は見送り | ✅ |
| 4a. リアクション収集 | Discord message_id 保存 + Bot API でリアクション収集 + DB v6 `reactions` テーブル（スコアへの反映は no-op で 1.0 固定） | ✅ |
| 4.5. パーソナライゼーション | リアクションからの Bayesian（Beta 事後分布）推薦、A/B test、Trending キーワード動的化 | ⏳ |
| 5. 日本語 + Podcast + Meta AI / Muse | +8 ソース（Zenn / Qiita / はてブ / Cognitive Revolution + Meta AI News / Muse Gadget SDK） | ✅ |
| 6. core 抽出 | [radar-core](https://github.com/Y-Kanekoo/radar-core) v0.1.0 を切り出し、第1段階で正規化・取得/解析データ型の利用開始 | 🚧 |

共有ライブラリ `radar-core` は v0.1.0 タグと lockfile のコミットで固定しています。
正規化処理と取得・解析のデータ型を共有化し、挙動差のある取得・解析本体と Discord 通知は ai-radar 側で維持します。
import 時の httpx/httpcore ログに対する Discord Webhook URL マスクは、意図したセキュリティ強化として適用しています。
差分と次の段階の候補は [段階的導入メモ](docs/radar-core.md) を参照してください。
PyPI へ公開する前には直接 git 参照の依存を置き換える必要があります（PyPI は直接 URL 依存を受け付けないため）。

## 集約ソース（28 ソース、Phase 0 + 0.5 + 5）

全28ソースが有効（RSS/Atom 20 + HTML scraper 8）。Phase 5 の日本語・Podcast 追加6本は
2026-10-31 に、Meta AI / Muse 公式一次情報2本（`meta-ai-news`・`muse-gadget-sdk-releases`）は
2026-12-13 に curl で HTTP 200、RSS/Atom のパース、robots.txt と公開規約を確認。
既存20本の確認日は2026-05-13のままです。`fetch_kind: rss` はAtom・RSS 1.0（RDF）を含みます。

| カテゴリ | ソース |
|---|---|
| **公式リリース（RSS）** | Hugging Face Blog, Google Research Blog, Microsoft AI News, Midjourney Updates, Sakana AI, Meta AI News |
| **公式リリース（scraper）** | Anthropic News, Kimi Blog (Moonshot), Luma AI News, Black Forest Labs |
| **論文（RSS）** | arXiv cs.LG |
| **論文（scraper）** | Hugging Face Papers (Daily), Allen AI Blog |
| **ニュースレター（RSS）** | TLDR AI, Ben's Bites, Latent Space |
| **ポッドキャスト（RSS、category: newsletter）** | The Cognitive Revolution |
| **ツール / Code Editor（RSS）** | Windsurf, Replit, Muse Gadget SDK Releases |
| **ツール / Code Editor（scraper）** | Cursor |
| **日本語（RSS/Atom）** | Stockmark, Zenn LLM, Zenn 生成AI, Qiita LLM, Qiita 生成AI, はてなブックマーク AI |
| **日本語（scraper）** | ELYZA News |

The Cognitive Revolution は既存の `newsletter` カテゴリ・Tier 3 とし、同カテゴリの
Discord webhook に配信します。記事リンクのないエピソードは音声 enclosure の URL を参照先に
使います。音声の取得・再配信は行いません。Zenn・Qiita は Tier 4、はてブは Tier 5 です。
トピック・タグの重複記事には既存のソース横断重複排除が適用されます。

URL・取得間隔・確認日・利用条件は [config/sources.yaml](config/sources.yaml)、
全28ソースの slug / 取得経路一覧・採用根拠・除外サイトは [docs/sources.md](docs/sources.md) を参照してください。

## AI 12タグ

`llm` / `agent` / `multimodal` / `rag` / `fine-tuning` / `benchmark` / `safety` /
`regulation` / `paper` / `release` / `tool` / `opinion`

[config/tag_rules.yaml](config/tag_rules.yaml) で定義しています。共起ルール、
ハイプキーワードフィルタ（Phase 2）、ソース固定タグに対応しています。

## 信頼度 Tier と配信スコア（Phase 2）

Discord 通知前に各記事へ配信スコアを計算します:

```
score = source_tier_score(tier) × time_decay(category, age) × user_interest
        × (1 - hype_penalty if is_hype else 1.0)
```

| Tier | ソース例 | 配信スコアの重み |
|---|---|---|
| 1 | Anthropic, Google Research | 1.0 |
| 2 | arXiv cs.LG, Kimi Blog | 0.8 |
| 3 | TLDR AI, Ben's Bites, Latent Space | 0.7 |
| 4 | Zenn, Qiita | 0.5 |
| 5 | はてなブックマーク AI | 0.3 |

Tier は配信優先度に使います。arXiv cs.LG はプレプリントリポジトリとして登録され、
設定上の査読状態は `review_status: unknown` です。

カテゴリ別の時間減衰 λ（`src/ai_radar/crawler/scoring.py`）: `release=0.5`（半減期 約1.4日）、
`newsletter=0.4` / `tool=0.4` / `trend=0.4`（約1.7日）、`benchmark=0.3` / `jp=0.3`（約2.3日）、
`podcast=0.2`（約3.5日）、`paper=0.05`（約13.9日）、既定値 `0.3`。配信閾値は `0.5` です。

通常実行では閾値未満の記事も通知済みとして記録し、再評価対象から外します。

## ハイプフィルタ（Phase 2）

Tier 4〜5 ソースの記事にハイプキーワード（`revolutionary`、`breakthrough`、`AGI achieved`、`革命的` 等）が
含まれると `is_hype=true` になります。Discord embed のタイトル先頭に **⚠️** が付き、スコアは半減します（`HYPE_PENALTY=0.5`）。

## アンチタグフィルタ（Phase 2）

タイトルまたは本文が `anti_tags`（hiring / careers / sponsored / 採用 等）に一致する記事は
クロール時にスキップされ、Discord にも RSS にも配信されません。

## MCP LLM フォールバック（Phase 2）

MCP ツール `get_untagged_articles(days, limit)` はタグ配列が空の記事を返します。
Claude Desktop / Claude Code から呼び出して手動でタグ候補を提案させられます:

```
@ai-radar 直近7日間の未タグ記事を取得して、AI 12タグから適切なタグ候補を提案して
```

この提案はクライアント側の Claude Desktop / Claude Code が MCP ツール結果をもとに生成します。
別途用意されているオプション要約ツールについては [MCP とオプションの API 要約](#mcp-とオプションの-api-要約) を参照してください。

## 重複排除 5層（Phase 1）

クロールした記事は保存前に 5 層でチェックされます。層 1〜3 は重複を除外し、層 4〜5 はクラスタ ID を付与します。

| 層 | 判定内容 | 閾値 | 実装 |
|---|---|---|---|
| ① URL 正規化 | 同一 `normalized_url`（utm/fbclid 除去、arXiv バージョン除去、末尾スラッシュ統一） | 完全一致 | `is_known_by_normalized_url` |
| ② タイトル類似度 | 24時間窓での `SequenceMatcher.ratio()` | ≥ 0.85 | `find_similar_title` |
| ③ 本文ハッシュ横断 | 別ソースに同一 `body_hash` が存在 | 完全一致 | `find_cross_source_duplicate` |
| ④ 引用元スレッド | 24時間窓のタイトル類似で同一 `thread_id` を付与 | ≥ 0.90 | `find_thread_id` |
| ⑤ 時系列クラスタ | 24時間窓のタイトル類似で同一 `cluster_id` を付与 | ≥ 0.80 | `find_cluster_id` |

各閾値は呼び出し引数で調整可能です。`normalized_url` / `thread_id` / `cluster_id` は v3 で追加され、v2 から自動マイグレーションされます。

## カテゴリ別 Discord webhook（Phase 1）

`scripts/notify_discord.py` は `source.category` ごとに記事を配信します。
カテゴリ別の環境変数でチャンネルごとに Webhook URL を設定するか、全カテゴリ共通の
フォールバックとして `DISCORD_WEBHOOK_URL` を設定します。

記事通知の 5 カテゴリは `release`、`paper`、`newsletter`、`tool`、`jp` です。
`benchmark` と `trend` はベンチマーク用ジョブ（`scripts/track_benchmarks.py`）が扱います。
`podcast` は予約済みの設定枠で、The Cognitive Revolution は `newsletter` を使います。

| 環境変数 | チャンネル例 | 対象カテゴリ |
|---|---|---|
| `AI_RADAR_DISCORD_WEBHOOK_RELEASE` | `#ai-radar-release` | Anthropic, HF Blog, Google Research, MS AI, Sakana, BFL, Luma, Kimi, Midjourney, Meta AI News |
| `AI_RADAR_DISCORD_WEBHOOK_PAPER` | `#ai-radar-paper` | arXiv cs.LG, HF Papers, AI2 |
| `AI_RADAR_DISCORD_WEBHOOK_NEWSLETTER` | `#ai-radar-newsletter` | TLDR AI, Ben's Bites, Latent Space, The Cognitive Revolution |
| `AI_RADAR_DISCORD_WEBHOOK_TOOL` | `#ai-radar-tool` | Windsurf, Replit, Cursor, Muse Gadget SDK Releases |
| `AI_RADAR_DISCORD_WEBHOOK_JP` | `#ai-radar-jp` | Stockmark, ELYZA, Zenn, Qiita, Hatena |
| `AI_RADAR_DISCORD_WEBHOOK_BENCHMARK` | `#ai-radar-benchmark` | `scripts/track_benchmarks.py` のベンチマーク差分（LMArena, MTEB, BigCodeBench, AlpacaEval; Phase 3 / 3.5） |
| `AI_RADAR_DISCORD_WEBHOOK_TREND` | `#ai-radar-trend` | `scripts/track_benchmarks.py` の GitHub Trending 差分（Phase 3） |
| `AI_RADAR_DISCORD_WEBHOOK_PODCAST` | `#ai-radar-podcast` | 予約枠（The Cognitive Revolution は `newsletter` を使用） |
| `DISCORD_WEBHOOK_URL` | （互換 / フォールバック） | 個別設定のない全カテゴリ |

解決優先順位: カテゴリ別環境変数 > `DISCORD_WEBHOOK_URL` フォールバック > skip。
各カテゴリは独立した通知履歴（`channel=discord_<category>`）を持つため、同一カテゴリへの二重送信を防ぎます。

GitHub Actions 上では **GitHub Actions secrets** として設定します（`crawl.yml` に記事カテゴリ、`benchmarks.yml` に `..._BENCHMARK` / `..._TREND`）。

通知結果と運用（Issue #8）: カテゴリ別・全体の結果はログと `GITHUB_STEP_SUMMARY` に出力します。
未設定（`unconfigured`）は exit 0 の意図的な skip として扱い、`empty` / `score_filtered` / `sent` / `failed` / `partial_failure` と区別します。
設定済みカテゴリと未設定カテゴリが混在すると全体結果が `partial_configuration` になります。
設定済み配信の送信失敗・DB 保存失敗は exit 2 です。HTTP 診断ログにはステータス・試行回数のみを出し、Webhook URL・レスポンス本文・生例外は出しません（`--verbose` 時も HTTP クライアントログを抑制）。

`crawl.yml` では通知ステップの **outcome** を保持したまま Pages ビルド・DB スナップショット公開（成功分の履歴を含む）・Pages デプロイを継続し、別の `notification-result` ジョブが通知失敗を workflow 全体の結果へ残します。
`skip_discord` を指定すると通知を明示スキップできます。`main` へのマージでは通知せず、既存の 09:00 / 15:00 / 21:00 JST 定期実行で評価されます。

配信成功が確認された記事のみ通知履歴に記録され、失敗分は次回リトライ対象に残ります。
score 閾値未満の記事は送信せず抑制履歴に記録します。Discord 受領後の DB 保存失敗・タイムアウト・スナップショット公開失敗時は再送重複があり得ます（トランザクション型の outbox/台帳は未導入）。
`--dry-run` は Webhook 未設定でも全カテゴリを確認でき、通常実行と同じマイグレーションを DB のメモリコピーにのみ適用し、HTTP 送信も元 DB への履歴保存・スキーマ変更も行いません。

## ベンチマークスナップショット（Phase 3 / 3.5）

Phase 3 でリーダーボードとトレンドリポジトリの *スナップショット + 差分* 基盤を導入しました。
別ワークフロー（`benchmarks.yml`、毎日 22:00 JST）が登録済み fetcher を実行し、
DB v5 の `benchmark_snapshots` テーブルへ JSON 保存して前回との差分を Discord へ通知します。

| ソース | Slug | データ取得元 | カテゴリ |
|---|---|---|---|
| LMArena (Chatbot Arena, text style-controlled) | `lmarena_text` | HF `lmarena-ai/leaderboard-dataset`（Datasets Server `rows` API） | `benchmark` |
| MTEB (registered models) | `mteb_models` | HF `mteb/results/paths.json` | `benchmark` |
| BigCodeBench (Complete) | `bigcodebench` | HF `bigcode/bigcodebench-results`（Datasets Server） | `benchmark` |
| AlpacaEval (length-controlled win rate) | `alpaca_eval` | `tatsu-lab/alpaca_eval` の GitHub raw CSV | `benchmark` |
| GitHub Trending (daily, AIキーワード絞り込み) | `github_trending_daily` | `github.com/trending` のスクレイピング（`llm` / `agent` / `gpt` / `rag` / `diffusion` 等） | `trend` |

差分カテゴリは 🆕 新規ランクイン / 📈 ランク上昇（≥2位） / 📉 ランク下落（≥2位） / ❌ 圏外 の 4 種です。CLI:

```bash
uv run --locked python scripts/track_benchmarks.py            # 全登録 fetcher
uv run --locked python scripts/track_benchmarks.py --source lmarena_text --dry-run
```

`Open LLM Leaderboard v2` と `HELM lite` は Phase 3.5 で再調査のうえ見送りました
（v2 候補データセットは 401 を返し、HELM は公開された生データ URL が確認できないため）。

## Discord リアクション収集（Phase 4a）

Phase 4a では Discord リアクションによるフィードバック基盤を接続しています:

1. `scripts/notify_discord.py` が `?wait=true` 付きで送信し、応答の `discord_message_id` / `discord_channel_id` を `article_notifications` に保存します。
2. 専用の Bot ユーザー（環境変数 `AI_RADAR_DISCORD_BOT_TOKEN`）が毎日 23:00 JST の定期実行（`scripts/collect_reactions.py`、`.github/workflows/collect-reactions.yml`）で `GET /channels/{cid}/messages/{mid}` からリアクションを取得します。
3. 集計した `reactions(emoji, user_count, collected_at)` 行を DB v6 の `reactions` テーブルへ保存します。

スコアリング層（`crawler/scoring.user_interest_for`）は配線済みですが、Phase 4.5 までは
**既定値 1.0 を固定で返す no-op** です。Phase 4.5 で 2〜4 週間分の蓄積データをもとに Beta 事後分布を適用予定です。

Bot トークンには対象チャンネルの **View Channels / Read Message History** 権限が必要です（Webhook 単体ではリアクションを読み取れません）。

> ⚠️ `?wait=true` により 1 件あたり ~1〜2 秒待機します。件数が多い時間帯にタイムアウトする場合は `--rate-delay`（既定 1.0 秒）を引き上げてください。

## MCP サーバーの利用

ローカル MCP サーバーは既定で 6 つのツールを公開し、Claude Desktop / Claude Code から呼び出せます:

- `search_articles(query, tags?, date_from?, date_to?, limit, offset)` — SQLite FTS5 + BM25 による全文検索
- `list_recent(days, source?, tag?, limit)` — 新着記事一覧
- `get_article(article_id, include_body)` — 記事詳細（既定 `include_body=False`）
- `list_sources()` — ソース別の記事数・最終取得日一覧
- `list_tags(min_count, limit)` — タグ別の出現件数一覧
- `get_untagged_articles(days, limit)` — Phase 2 LLM フォールバック補助（手動分類用の未タグ記事一覧）

MCP クライアント設定（`claude_desktop_config.json` または `.mcp.json`）への登録例:

```json
{
  "mcpServers": {
    "ai-radar": {
      "command": "uv",
      "args": ["--directory", "/path/to/ai-radar", "run", "python", "-m", "ai_radar"]
    }
  }
}
```

DB パス解決の優先順位: `AI_RADAR_DB_PATH` 環境変数 > リポジトリローカル `data/articles.db` > `~/Library/Caches/ai-radar/articles.db`（macOS / `platformdirs`）。

## MCP とオプションの API 要約

既定の MCP ツールはローカル DB を参照します。Claude Desktop / Claude Code は
ツールの結果を使って、対話的に要約やタグの提案を行えます。

qa-radar との互換性のため、`anthropic` SDK（オプションの `[ai]` extra で導入可能）が
インストール済みで `ANTHROPIC_API_KEY` が設定されていると、起動時に `summarize_article` が
登録されます。このツールを呼び出すと記事本文が Anthropic API に送られます。

## 機能別の検証範囲と未検証項目

既定の自動検証はすべて **完全オフライン**（外部課金 API なし、実 Discord 送信なし）で実行されます。
リポジトリ内で検証済みの範囲と、未検証（またはスタブ検証のみ）の範囲を以下に区別します:

| 機能・チャンネル | オフライン検証済み | 未検証 / 実環境受入が必要 |
|---|---|---|
| **ソース設定・スキーマ・文書整合** | `config/sources.yaml`（28有効ソース: RSS/Atom 20 + HTML scraper 8）、`config/tag_rules.yaml`（12タグ）、`config/blocked.yaml`、scraper / benchmark レジストリ、および `README.md` / `README.ja.md` / `docs/sources.md` の整合を unit テストで自動検証 | 外部 28 ソースおよびベンチマーク 5 エンドポイントの最新可用性・robots.txt/利用規約変更・レート制限挙動（`--integration` 実通信テストは既定のオフライン実行対象外） |
| **収集・重複排除・DB v6 保存** | `httpx.MockTransport` とソケット遮断により、fixture（RSS/Atom/RDF/HTML）からの収集、5層重複排除、アンチタグ除外、ハイプ検出、タグ付け、SQLite マイグレーションを unit / offline integration で検証 | 実サイトへの並行クロール負荷や配信元 HTML 構造の変更 |
| **公開 RSS / Atom・Pages HTML** | `scripts/build_pages.py` を unit / offline integration / CLI E2E smoke で実行し、`feed.atom` / `feed.xml` / `tags/<tag>.xml` / `index.html` / `sources.html` / `tags.html` の生成と著作権法47条の5（本文除外・スニペット境界）を検証 | GitHub Pages への実デプロイおよび GitHub Releases への DB スナップショット公開・復元 |
| **ローカル MCP サーバー** | unit テストおよびオフライン stdio E2E smoke で `python -m ai_radar` を起動し、既定 6 ツール（`search_articles`, `list_recent`, `get_article`, `list_sources`, `list_tags`, `get_untagged_articles`）の動作と `ANTHROPIC_API_KEY` 未設定時に `summarize_article` が登録されないことを検証 | Claude Desktop / Claude Code 実クライアントからの対話操作、およびオプション `summarize_article` による有料 Anthropic API 呼び出し |
| **Discord webhook 通知（記事・ベンチマーク）** | **スタブ検証のみ**: unit、`MockTransport` による offline integration、およびローカルループバック `fake_server` を用いた `scripts/notify_discord.py` の E2E smoke で、カテゴリ解決・スコア閾値・`?wait=true` の `message_id` 保存・429/リトライ・`--dry-run`・秘密値マスク・通知状態判定（`unconfigured` / `empty` / `score_filtered` / `sent` / `failed` / `partial_failure` / `partial_configuration` / `dry_run`）を検証 | **承認済み宛先への実 Discord 配信**および実 GitHub Actions secrets 設定（`AI_RADAR_DISCORD_WEBHOOK_*`, `DISCORD_WEBHOOK_URL`）。`crawl.yml` の Actions 成功だけでは全宛先への実配信証明にはならない |
| **Discord リアクション収集（Phase 4a）** | **unit / スタブ検証のみ**: Bot API 応答のパース、`reactions` テーブル保存、`AI_RADAR_DISCORD_BOT_TOKEN` 未設定時の exit 0 を検証 | 実 Bot トークンによる認証、チャンネル権限（View Channel / Read Message History）、および実リアクション取得 |

ローカルでのオフライン検証コマンド:

```bash
local-ci run .
uv run --locked pytest -m "not integration"
```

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

### 依存の再現性

プロジェクト依存はコミット済みの `uv.lock` からインストールします。ワークフローは実行前に manifest と lockfile のズレを拒否します。
検証済みの uv バージョンと更新手順は [依存更新ポリシー](CONTRIBUTING.md#dependency-updates) を参照してください。
CI の Python バージョンは 3.11 / 3.12 です。`pypi.yml` もビルド前に lockfile の整合を確認しますが、分離されたビルドバックエンドと `--with twine` 環境はプロジェクト lock の再現性保証の対象外です。
