# ai-radar

> AI/LLM news aggregator with public RSS and Atom feeds, a local MCP server, and Discord webhooks.

[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![Python](https://img.shields.io/badge/python-3.11%2B-blue.svg)](https://www.python.org/)

**ai-radar** collects articles, papers, and product releases from 26 enabled AI/LLM
sources in English and Japanese. There are three ways to access the results.

1. **Public RSS and Atom feeds** on GitHub Pages. The main feeds are `feed.xml` and `feed.atom`, with Atom feeds at `tags/<tag>.xml`. Entries include the title, a short excerpt, the original link, and attribution.
2. **Local MCP server** for querying a local SQLite database over stdio from Claude Desktop or Claude Code.
3. **Discord webhooks** for five article categories and two categories for benchmark and GitHub Trending changes. Each category uses its own webhook or the shared fallback when configured.

A sibling project of [qa-radar](https://github.com/Y-Kanekoo/qa-radar), built from
the same `crawler / publisher / tagger / summarizer` core but configured for AI/LLM
sources, 12 AI-specific tags, hype-filter, and trust-tier scoring.

For the Japanese readme, see [README.ja.md](README.ja.md).

## Status

Phases 0 through 4a and Phase 5 are implemented. The current database schema is v6.
Phase 4.5 is pending, and Phase 6 has reached stage 1.

| Phase | Scope | Status |
|-------|-------|--------|
| 0. Foundation | Clone + 11 RSS sources + 12 AI tags + tests green + 1ch Discord | ✅ |
| 0.5. Scrapers | 9 sources added (8 HTML scrapers and 1 Atom feed) | ✅ |
| 1. Dedup 5-layer + Discord routing | URL/Levenshtein/body_hash/thread/cluster + category webhook resolution | ✅ |
| 2. Trust-tier + hype-filter + LLM fallback | Source tier scoring, hype detection, MCP-based tagging | ✅ |
| 3. Benchmarks + GitHub Trending | LMArena + MTEB + GitHub Trending (scraping) + DB v5 snapshots | ✅ |
| 3.5. Benchmark expansion | BigCodeBench + AlpacaEval added. Open LLM v2 / HELM deferred. | ✅ |
| 4a. Reaction collector | Discord message_id capture + Bot API reaction collector + DB v6 `reactions` table (scoring hook is a no-op returning 1.0) | ✅ |
| 4.5. Personalization | Bayesian (Beta posterior) recommendation from reactions, A/B test, dynamic Trending keywords | ⏳ |
| 5. JP sources + Podcast | Zenn / Qiita / Hatena / Cognitive Revolution | ✅ |
| 6. Core extraction | Extracted [radar-core](https://github.com/Y-Kanekoo/radar-core) v0.1.0; stage 1 uses its normalization and fetch/parse data types | 🚧 |

The shared library `radar-core` is pinned to the v0.1.0 tag (and its commit in the lockfile).
Normalization and the fetch/parse data types are shared; fetch/parse logic with behavioral differences and Discord publishing stay in ai-radar for now.
radar-core masks Discord webhook URLs in httpx/httpcore logs at import time — an intended security hardening.
See the [staged adoption notes (Japanese)](docs/radar-core.md) for differences and next-stage candidates.
Before publishing to PyPI, the direct git dependency must be replaced (PyPI rejects direct URL dependencies).

## Sources (26 total, Phases 0 + 0.5 + 5)

The 26 enabled sources in `config/sources.yaml` comprise 18 direct RSS/Atom feeds
and 8 HTML scrapers. The five benchmark and GitHub Trending fetchers are registered
separately. On 2026-10-31 the six Phase 5 feeds returned HTTP 200, parsed as RSS/Atom,
and were reviewed against robots.txt and published terms. The original 20 sources retain their
2026-05-13 verification date. `fetch_kind: rss` includes Atom and RSS 1.0 (RDF).

| Category | Sources |
|---|---|
| **Release (RSS)** | Hugging Face Blog, Google Research Blog, Microsoft AI News, Midjourney Updates, Sakana AI |
| **Release (scraper)** | Anthropic News, Kimi Blog (Moonshot), Luma AI News, Black Forest Labs |
| **Paper (RSS)** | arXiv cs.LG |
| **Paper (scraper)** | Hugging Face Papers (Daily), Allen AI Blog |
| **Newsletter (RSS)** | TLDR AI, Ben's Bites, Latent Space |
| **Podcast (RSS, category: newsletter)** | The Cognitive Revolution |
| **Tool / Code Editor (RSS)** | Windsurf, Replit |
| **Tool / Code Editor (scraper)** | Cursor |
| **JP (RSS/Atom)** | Stockmark, Zenn LLM, Zenn 生成AI, Qiita LLM, Qiita 生成AI, Hatena Bookmark AI |
| **JP (scraper)** | ELYZA News |

The Cognitive Revolution uses the existing `newsletter` category and Tier 3.
Qualifying episodes use the newsletter webhook or the shared fallback. Episodes
link to their page URL when available and fall back to their audio enclosure URL.
Audio is never downloaded or republished. Zenn and Qiita use Tier 4, and Hatena uses Tier 5.
Overlapping topic/tag feeds use the existing cross-source deduplication.

See [config/sources.yaml](config/sources.yaml) for feed URLs, fetch limits,
verification dates, and license notes.

## Tags (12 AI-specific)

`llm` / `agent` / `multimodal` / `rag` / `fine-tuning` / `benchmark` / `safety` /
`regulation` / `paper` / `release` / `tool` / `opinion`

Configured in [config/tag_rules.yaml](config/tag_rules.yaml) with co-occurrence
rules, hype-keyword filter (Phase 2), and source-fixed tags.

## Trust-tier scoring (Phase 2)

Each article receives a delivery score before Discord notification:

```
score = source_tier_score(tier) × time_decay(category, age) × user_interest
        × (1 - hype_penalty if is_hype else 1.0)
```

| Tier | Source kind | Score weight |
|---|---|---|
| 1 | Examples include Anthropic and Google Research | 1.0 |
| 2 | Examples include arXiv cs.LG | 0.8 |
| 3 | Curation (TLDR AI, Ben's Bites, Latent Space) | 0.7 |
| 4 | Personal blog (Substack, Medium, HN) | 0.5 |
| 5 | SNS / aggregators / auto-translation | 0.3 |

Tier controls delivery priority. Peer-review status is recorded separately as provenance.

<!-- TODO(autonomous): pyproject.toml などの旧 Phase 番号、docs/sources.md の旧 QA 一覧、RSS と Pages に残る QA 向けの表示文言を別途同期する。 -->

Time decay λ for article categories is `0.5` for `release`, `0.05` for `paper`,
`0.4` for `newsletter` and `tool`, and `0.3` for `jp`. The delivery threshold is `0.5`.

Articles below threshold are marked as notified (skipped from re-evaluation).

## Hype filter (Phase 2)

Articles from Tier 4-5 sources with hype keywords (`revolutionary`, `breakthrough`,
`AGI achieved`, `革命的`, etc.) get `is_hype=true`. Discord embed titles are prefixed
with **⚠️** and the score is halved (`HYPE_PENALTY=0.5`).

## Anti-tag filter (Phase 2)

Articles whose title or body matches `anti_tags` (hiring / careers / sponsored / 採用 etc.)
are skipped during crawl, never reaching Discord or RSS.

## MCP LLM fallback (Phase 2)

`get_untagged_articles(days, limit)` MCP tool returns articles with empty tag arrays.
Use it from Claude Desktop / Code to manually request tag suggestions:

```
@ai-radar Get the untagged articles from the last 7 days and suggest tags
from the 12 AI taxonomy.
```

For this workflow, your MCP client uses Claude to suggest tags from the returned articles.

## Dedup 5-layer (Phase 1)

Each crawled article is checked against the existing corpus in 5 layers before
insertion. Layers 1–3 reject duplicates; layers 4–5 assign clustering IDs.

| Layer | Check | Threshold | Implementation |
|---|---|---|---|
| ① URL normalized | Same `normalized_url` (utm/fbclid stripped, arXiv version stripped, trailing slash unified) | exact match | `is_known_by_normalized_url` |
| ② Title similarity | `SequenceMatcher.ratio()` over 24 h window | ≥ 0.85 | `find_similar_title` |
| ③ Body hash cross-source | Same `body_hash` in another source | exact match | `find_cross_source_duplicate` |
| ④ Citation thread | Same `thread_id` via title similarity over 24 h window | ≥ 0.90 | `find_thread_id` |
| ⑤ Temporal cluster | Same `cluster_id` via title similarity over 24 h window | ≥ 0.80 | `find_cluster_id` |

Threshold defaults are tunable per call. DB stores `normalized_url`, `thread_id`,
`cluster_id` columns added in schema v3 (auto-migrated from v2).

## Discord 7-channel webhook (Phase 1)

`scripts/notify_discord.py` routes eligible articles by `source.category`.
`scripts/track_benchmarks.py` routes benchmark and Trending snapshot changes.
The seven categories with current data sources can share a webhook or target separate channels.

| Env var | Channel example | Content |
|---|---|---|
| `AI_RADAR_DISCORD_WEBHOOK_RELEASE` | `#ai-radar-release` | Anthropic, HF Blog, Google Research, MS AI, Sakana, BFL, Luma, Kimi, Midjourney |
| `AI_RADAR_DISCORD_WEBHOOK_PAPER` | `#ai-radar-paper` | arXiv cs.LG, HF Papers, AI2 |
| `AI_RADAR_DISCORD_WEBHOOK_NEWSLETTER` | `#ai-radar-newsletter` | TLDR AI, Ben's Bites, Latent Space, The Cognitive Revolution |
| `AI_RADAR_DISCORD_WEBHOOK_TOOL` | `#ai-radar-tool` | Windsurf, Replit, Cursor |
| `AI_RADAR_DISCORD_WEBHOOK_JP` | `#ai-radar-jp` | Stockmark, ELYZA, Zenn, Qiita, Hatena |
| `AI_RADAR_DISCORD_WEBHOOK_BENCHMARK` | `#ai-radar-benchmark` | Benchmark diffs from `scripts/track_benchmarks.py` (LMArena, MTEB, BigCodeBench, AlpacaEval; Phase 3 / 3.5) |
| `AI_RADAR_DISCORD_WEBHOOK_TREND` | `#ai-radar-trend` | GitHub Trending diffs from `scripts/track_benchmarks.py` (Phase 3) |
| `AI_RADAR_DISCORD_WEBHOOK_PODCAST` | `#ai-radar-podcast` | Reserved. The Cognitive Revolution uses `newsletter`. |
| `DISCORD_WEBHOOK_URL` | (legacy / fallback) | any category without a specific webhook |

Resolution order: per-category env > `DISCORD_WEBHOOK_URL` fallback > skip.
The article notifier uses `channel=discord_<category>` to exclude articles it has
already recorded for that category.

For local runs, set the corresponding environment variables. For GitHub Actions,
use repository secrets with the same names. Set the five article category secrets
for `crawl.yml` and the benchmark and trend secrets for `benchmarks.yml`.
Both workflows accept `DISCORD_WEBHOOK_URL` as a fallback.

Notification outcomes (Issue #8): category and aggregate results appear in logs and
`GITHUB_STEP_SUMMARY`. `unconfigured` is an intentional skip (exit 0), distinct from
`empty`, `score_filtered`, `sent`, `failed`, and `partial_failure`. An aggregate
`partial_configuration` identifies a mix of configured and missing categories;
per-category counts still show delivery results. A configured delivery or DB write
failure exits 2. HTTP diagnostics contain status/attempt only, never webhook URLs,
response bodies, or raw exceptions. `--verbose` also suppresses HTTP client logs.

The workflow preserves the notification step's **outcome**, continues building,
publishes the DB snapshot (including successful notification history), and deploys
Pages independently. A separate failure job makes notification failure visible in
the overall workflow result; it does not block publication. `skip_discord` skips
notification explicitly. Merging changes does not send notifications: the existing
09:00 / 15:00 / 21:00 JST schedule evaluates them on its next run.

Only confirmed deliveries enter delivery history; failed deliveries remain eligible
for retry. Existing score-filtered articles still enter suppression history without
being sent. A remote acceptance followed by a DB write failure, timeout, or failed
snapshot publication can cause duplicates on retry: delivery is not transactional
with Discord, and this change does not add an outbox/ledger. `--dry-run` previews all
categories without webhook configuration, uses an in-memory copy of the DB with the same schema migrations as normal execution,
and neither sends HTTP requests nor writes notification/suppression history to the DB.

## Benchmark snapshots (Phase 3)

Phase 3 introduces a *snapshot + diff* infrastructure for tracking leaderboards
and trending repositories. A separate GitHub Actions workflow (`benchmarks.yml`,
22:00 JST daily) fetches each registered source, stores the ranked entries as
JSON in DB v5's `benchmark_snapshots` table, computes a diff against the previous
snapshot, and posts changes to per-category Discord channels.

| Source | Slug | Data origin | Category |
|---|---|---|---|
| LMArena (Chatbot Arena, text style-controlled) | `lmarena_text` | HF `lmarena-ai/leaderboard-dataset` via Datasets Server `rows` API | `benchmark` |
| MTEB (registered models) | `mteb_models` | HF `mteb/results/paths.json` | `benchmark` |
| BigCodeBench (Complete) | `bigcodebench` | HF `bigcode/bigcodebench-results` via Datasets Server | `benchmark` |
| AlpacaEval (length-controlled win rate) | `alpaca_eval` | GitHub raw CSV from `tatsu-lab/alpaca_eval` | `benchmark` |
| GitHub Trending (daily, AI-keyword filtered) | `github_trending_daily` | scraping `github.com/trending` (AI keyword: `llm` / `agent` / `gpt` / `rag` / `diffusion` / etc.) | `trend` |

The diff bucket is one of: 🆕 new rank-in, 📈 rank up (≥2 positions), 📉 rank down
(≥2 positions), ❌ dropped. The CLI is:

```bash
uv run --locked python scripts/track_benchmarks.py            # all registered fetchers
uv run --locked python scripts/track_benchmarks.py --source lmarena_text --dry-run
```

`Open LLM Leaderboard v2` and `HELM lite` were investigated in Phase 3.5 but
deferred again: v2 candidate datasets (`HuggingFaceH4/open_llm_leaderboard_v2`,
`open-llm-leaderboard/contents-v2`) all return 401, suggesting deprecation /
consolidation; HELM has no documented public raw data URL.

## Discord reaction collector (Phase 4a)

Phase 4a wires the Discord reactions feedback loop *infrastructure*:

1. `scripts/notify_discord.py` now posts each item with `?wait=true` and stores
   `discord_message_id` / `discord_channel_id` into `article_notifications`.
2. A separate Bot user (env `AI_RADAR_DISCORD_BOT_TOKEN`) reads reactions via
   `GET /channels/{cid}/messages/{mid}` on a 23:00 JST daily cron
   (`scripts/collect_reactions.py`, `.github/workflows/collect-reactions.yml`).
3. Aggregated `reactions(emoji, user_count, collected_at)` rows are stored in
   the v6 `reactions` table for later scoring use.

The scoring layer (`crawler/scoring.user_interest_for`) currently returns `1.0`.
Using reactions to adjust delivery scores is planned for Phase 4.5.

The Bot user needs access to read message history in the article channels whose
reactions it collects. The collector uses Discord IDs stored with article notifications.

> ⚠️ `?wait=true` makes Discord block until the message is delivered (~1–2s per
> request) instead of fire-and-forget (~50ms). If `notify_discord.py` hits
> timeouts during peak batches, raise `--rate-delay` (default 1.0s) accordingly.

## MCP server usage

The local MCP server exposes six tools by default.

- `search_articles(query, tags?, date_from?, date_to?, limit, offset)` — full-text search via SQLite FTS5+BM25
- `list_recent(days, source?, tag?, limit)` — recent articles
- `get_article(article_id, include_body)` — article details
- `list_sources()` — aggregated sources with counts
- `list_tags(min_count, limit)` — tag occurrence counts
- `get_untagged_articles(days, limit)` — Phase 2 LLM-fallback helper (untagged articles for manual classification)

From a checkout with dependencies installed, register it in your MCP client config
(`claude_desktop_config.json` or `.mcp.json`). The server needs an existing
SQLite database. Use a crawled database or the `articles.db` snapshot from GitHub Releases.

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

The server checks `AI_RADAR_DB_PATH` first, then `data/articles.db` in the checkout,
then the platform's ai-radar cache directory (`~/Library/Caches/ai-radar/articles.db` on macOS).

## Delivery verification

| Feature | Local verification | Production checks |
|---|---|---|
| RSS / Atom | Generate and inspect the main and tag feeds from a fixture database. | Live feed availability on GitHub Pages. |
| MCP | Start the stdio server with a fixture database and query it. | Connection from the user's Claude Desktop or Claude Code installation. |
| Discord | Exercise webhook resolution, notification results, and retry behavior with stubs. Use `--dry-run` to preview article delivery locally. | Webhook credentials and receipt at each configured destination. |

Production checks require a separate run against the deployed services. A
successful crawl workflow can include skipped or empty notifications. The
notification step summary reports the outcome and counts by category.

## Development setup

Requires Python 3.11+ and [uv](https://docs.astral.sh/uv/).

```bash
git clone https://github.com/Y-Kanekoo/ai-radar.git
cd ai-radar
uv sync --locked --dev
uv run --locked pytest -v
uv run --locked ruff check .

# Start the MCP server locally for manual testing
uv run --locked python -m ai_radar
```

## Subscription-only policy

The default setup requires no LLM API key. You can ask Claude Desktop or Claude
Code to summarize article data returned by MCP within your subscription.
The legacy `summarize_article` tool is registered only when both the optional
`[ai]` extra and `ANTHROPIC_API_KEY` are available. That tool calls the Anthropic API.

## License

MIT — see [LICENSE](LICENSE). For data handling guidelines, see [NOTICE](NOTICE).

### Dependency reproducibility

Project dependencies are installed from the committed `uv.lock`; workflows
reject manifest/lock drift before executing project commands. See
[dependency update policy](CONTRIBUTING.md#dependency-updates) for the tested
uv version and update process. Python minor versions remain 3.11/3.12 in CI.
The PyPI workflow checks lock freshness before building, but its isolated build
backend and the extra `--with twine` environment are outside the project lock's
reproducibility guarantee. This change does not upgrade dependencies or Python,
change notification schedules, or validate real provider credentials/delivery.
