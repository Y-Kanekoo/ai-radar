# ai-radar ソース一覧と利用規約状況

## TDR-001: 発見元・掲載先・査読状態・人気を分離する

- 日付: 2026-10-02
- 状態: 提案（実装・オフライン検証済み、マージ前レビュー待ち）
- 対象: `config/sources.yaml` と `SourceConfig` の出所情報

### 背景と決定

従来の Tier 2 の説明「査読」は arXiv と Kimi の登録実態と一致せず、
HF Papers の「コミュニティ投票で品質保証」も人気と品質を混同していた。
`tier` は既存の配信優先度として数値・スコア式を維持し、査読ラベルに使わない。
arXiv の掲載だけでは各論文の査読有無を判断できず、HF の投票も査読の証拠ではない。

任意の `provenance` mapping を追加する（旧 YAML と既存呼び出しは互換）。

| フィールド | 意味・既定値 |
|---|---|
| `source_type` | 発見元の種別。`unknown`（既定）/ `blog` / `preprint_repository` / `research_aggregator` / `journal` / `proceedings` / `newsletter` |
| `publication_venue` | 確認済み掲載先。不明は `null`。発見用サイト名では代用しない |
| `review_status` | `unknown`（既定）/ `not_peer_reviewed` / `peer_reviewed` |
| `review_evidence_url` | 根拠の HTTP(S) URL。不明は `null` |
| `popularity_signal` | `none`（既定）/ `community_upvotes`。品質証拠ではない |

`peer_reviewed` は掲載先と明示的な根拠URLがなければ拒否する。掲載先名・
記事タイトル・source type・Tier・投票数だけで昇格させない。
URL検証は形式のみで、内容の真偽や適用範囲の確認は設定者が行う。
不明値・不正な型・未知のキーは拒否し、誤記を黙って無視しない。

現在の arXiv は `preprint_repository`、HF Papers は `research_aggregator` とし、
双方の掲載先は `null`、査読状態は `unknown`。HF の人気指標だけを
`community_upvotes` と明示する。他のソースは未確認を表す既定値とする。

### 境界と互換性

これは**発見元について確認した情報**であり、個々の記事の査読判定ではない。
たとえば査読方針のある会議にも序文があり得る。ソースの査読状態や掲載先を
記事に暗黙継承しない。SQLite、MCP、RSS、Pages の記事スキーマを変更せず、
記事単位の査読済みバッジは生成しない。記事ごとの証拠保存・照合は将来の別設計とする。

ソースの追加/削除、有効状態、URL、カテゴリ、取得頻度、Tier とスコア式、
通知先、依存関係、権限は変更しない。HF parser の `body` 内の投票メタデータも
互換維持し、スコアには加えない。`version: 1` は任意フィールドの後方互換拡張で維持。

### 機能別の検証

- Unit: preprint / 確認済み掲載先 / 根拠不足 / 型・空値・誤記 / 人気と査読の分離 / 旧設定互換 / 既存重み
- Offline integration: 合成HTML（0・1・999999票）→ parser → 一時DB、合成会議feedの序文に査読情報を継承しない
- CLI: `scripts/run_crawl.py` の設定ロードと不正設定拒否。合成disabledソースのみ、socket接続禁止、一時DBのみ

```bash
uv run pytest tests/unit/test_source_provenance.py
uv run pytest tests/offline_integration/test_source_provenance_offline.py
uv run pytest tests/cli/test_source_provenance_cli.py
```

実サイト通信・通知送信・有料API・記事品質の検証を行うテストではない。
`tests/integration/` は既存の opt-in 実通信用なので、常時実行する合成テストとは分離した。

## 法的フレームワーク

本プロジェクトは日本国著作権法 **第47条の5（情報所在検索サービスの軽微利用）**
および **第32条（引用）** の範囲内で運用します。

**軽微利用の境界**:
- タイトル（事実情報、引用要件不要）
- スニペット（≤100字、本文の5〜10%以内）
- 元記事URL（必須、誘導目的）
- 出所明示（配信元名・著者名）
- 自動生成タグ（自社著作物）

## ソース一覧

全28ソースが有効（RSS/Atom 20 + HTML scraper 8）。正本は [`config/sources.yaml`](../config/sources.yaml) であり、英日 README（[README.md](../README.md)・[README.ja.md](../README.ja.md)）と同期しています。
旧 qa-radar 由来のソース（`playwright-releases` / `google-testing-blog` / `arxiv-cs-se` 等）は現行カタログに含みません。

> [!NOTE]
> この一覧は `config/sources.yaml` に基づく静的な設定照合結果です。全 URL の最新可用性、最新の利用規約、実 Discord 通知の到達を保証するものではありません。

| slug | 名称 | カテゴリ | 取得経路 | Tier | 言語 | 有効 |
|---|---|---|---|---|---|---|
| `huggingface-blog` | Hugging Face Blog | `release` | `rss` | 1 | `en` | `true` |
| `google-research-blog` | Google Research Blog | `release` | `rss` | 1 | `en` | `true` |
| `microsoft-ai-news` | Microsoft AI News (The Official Microsoft Blog) | `release` | `rss` | 1 | `en` | `true` |
| `arxiv-cs-lg` | arXiv cs.LG (Machine Learning) | `paper` | `rss` | 2 | `en` | `true` |
| `tldr-ai` | TLDR AI | `newsletter` | `rss` | 3 | `en` | `true` |
| `bens-bites` | Ben's Bites | `newsletter` | `rss` | 3 | `en` | `true` |
| `latent-space` | Latent Space (swyx) | `newsletter` | `rss` | 3 | `en` | `true` |
| `windsurf-blog` | Windsurf (旧 Codeium) Blog | `tool` | `rss` | 1 | `en` | `true` |
| `replit-blog` | Replit Blog | `tool` | `rss` | 1 | `en` | `true` |
| `midjourney-updates` | Midjourney Updates | `release` | `rss` | 1 | `en` | `true` |
| `stockmark-blog` | Stockmark テックブログ | `jp` | `rss` | 1 | `ja` | `true` |
| `sakana-ai` | Sakana AI Blog | `release` | `rss` | 1 | `en` | `true` |
| `anthropic-news` | Anthropic News | `release` | `scraper` | 1 | `en` | `true` |
| `hf-papers` | Hugging Face Papers (Daily) | `paper` | `scraper` | 1 | `en` | `true` |
| `cursor-blog` | Cursor Blog & Changelog | `tool` | `scraper` | 1 | `en` | `true` |
| `elyza-news` | ELYZA News | `jp` | `scraper` | 1 | `ja` | `true` |
| `ai2-blog` | Allen AI (AI2) Blog | `paper` | `scraper` | 1 | `en` | `true` |
| `kimi-blog` | Kimi (Moonshot AI) Blog | `release` | `scraper` | 2 | `en` | `true` |
| `luma-news` | Luma AI News | `release` | `scraper` | 1 | `en` | `true` |
| `bfl-news` | Black Forest Labs (FLUX) Blog | `release` | `scraper` | 1 | `en` | `true` |
| `zenn-llm` | Zenn LLM | `jp` | `rss` | 4 | `ja` | `true` |
| `zenn-generative-ai` | Zenn 生成AI | `jp` | `rss` | 4 | `ja` | `true` |
| `qiita-llm` | Qiita LLM | `jp` | `rss` | 4 | `ja` | `true` |
| `qiita-generative-ai` | Qiita 生成AI | `jp` | `rss` | 4 | `ja` | `true` |
| `hatena-ai` | はてなブックマーク AI | `jp` | `rss` | 5 | `ja` | `true` |
| `cognitive-revolution` | The Cognitive Revolution | `newsletter` | `rss` | 3 | `en` | `true` |
| `meta-ai-news` | Meta AI News (Meta Newsroom) | `release` | `rss` | 1 | `en` | `true` |
| `muse-gadget-sdk-releases` | Muse Gadget SDK Releases | `tool` | `rss` | 1 | `en` | `true` |

カテゴリ別・取得経路別の概要は [英語 README](../README.md#sources-28-total-phases-0--05--5) および [日本語 README](../README.ja.md#集約ソース28-ソースphase-0--05--5) を参照してください。

## Meta AI / Muse 公式一次情報ソースの採用根拠（2026-12-13 確認）

| slug | フィード URL | 形式 | 採用根拠と robots.txt / 規約上の留意点 |
|---|---|---|---|
| `meta-ai-news` | `https://about.fb.com/news/tag/ai/feed/` | RSS 2.0 | `https://about.fb.com/news/tag/ai/` の HTML に `<link rel="alternate" type="application/rss+xml">` で公式公開。`curl` で HTTP 200・RSS 2.0 を確認。`https://about.fb.com/robots.txt` は `User-agent: *` で当該フィードを禁止していない。タイトル・短い抜粋・出所リンクのみ扱う。 |
| `muse-gadget-sdk-releases` | `https://github.com/facebookincubator/muse-gadget-sdk/releases.atom` | Atom 1.0 | `https://gadgets.muse.ai/` から公式にリンクされる `facebookincubator/muse-gadget-sdk`（Apache-2.0）のリリース HTML に `<link rel="alternate" type="application/atom+xml">` で公式公開。`curl` で HTTP 200・Atom 1.0 を確認。`https://github.com/robots.txt` は検索エンジンの XML インデックス除外目的で `User-agent: *` 配下に `Disallow: /*.atom$` を含むが、現行の Python 標準 `urllib.robotparser` では許可扱いとなる（将来 RFC 9309 準拠パーサを導入する場合は GitHub Releases REST API への移行等を再検討する）。タイトル・短い抜粋・出所リンクのみ扱う。 |

## 調査のうえ登録対象外としたソース（除外理由）

以下の Meta / Muse 関連一次情報ページは、2026-12-13 の調査結果に基づき登録対象外としています。特に `robots.txt` で許可なき自動データ収集が禁止されているドメインに対しては、カスタムスクレイパーも実装しません。

| 対象 URL | 除外理由 |
|---|---|
| `https://muse.ai/blog` | `https://muse.ai/robots.txt` で許可なき自動データ収集を明示禁止（Meta Automated Data Collection Terms: `https://www.facebook.com/legal/automated_data_collection_terms`）。カスタムスクレイパー不可。 |
| `https://ai.meta.com/blog/` | `https://ai.meta.com/robots.txt` で許可なき自動データ収集を明示禁止（`http://www.facebook.com/apps/site_scraping_tos_terms.php`）。カスタムスクレイパー不可。 |
| `https://research.meta.ai/blog/` | 公式 RSS/Atom フィード不在のため除外。 |
| `https://dev.meta.ai/` | 公式 RSS/Atom フィード不在のため除外。 |
| `https://about.fb.com/ja/news/` | `https://about.fb.com/ja/feed/` が `https://www.meta.com/ja-jp/about/` の HTML へリダイレクトされ、有効な日本語 RSS/Atom フィードを提供していないため除外。 |

## 明示的にブロックしているソース

| ドメイン | 理由 |
|---|---|
| `jiji.com` | RSS規約で「プログラムによる再配信を禁止」明示 |

詳細は [`config/blocked.yaml`](../config/blocked.yaml) を参照。

## 削除依頼への対応

著者・配信元から削除依頼を受けた場合、7日以内に以下の対応を行います:

1. `config/sources.yaml` の `enabled: false` 化（即時）
2. DB から該当ソースの全記事を削除
3. 公開済み RSS / Pages から該当エントリを除外
4. `config/blocked.yaml` の `blocked_domains` に追加（再発防止）

依頼窓口: <https://github.com/Y-Kanekoo/ai-radar/issues> (`takedown` ラベル)
