# ai-radar

> AI/LLM news aggregator with public RSS feed, local MCP server, and Discord webhook.

[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![Python](https://img.shields.io/badge/python-3.11%2B-blue.svg)](https://www.python.org/)

**ai-radar** collects articles, papers, and product releases from 28 enabled AI/LLM
sources (English + Japanese) and serves them through three channels:

1. **Public RSS feed** — hosted on GitHub Pages
2. **Local MCP server** — query the corpus from Claude Desktop / Claude Code
3. **Discord webhook** — push notifications per category

A sibling project of [qa-radar](https://github.com/Y-Kanekoo/qa-radar), built from
the same `crawler / publisher / tagger / summarizer` core but configured for AI/LLM
sources, 12 AI-specific tags, hype-filter, and trust-tier scoring.

For the Japanese readme, see [README.ja.md](README.ja.md).

## Status

🚧 Under active development (Phases 0–4a and 5 implemented — DB schema v6; Phase 6 stage 1 adopted; Phase 4.5 pending. Launched 2026-05-13).

| Phase | Scope | Status |
|-------|-------|--------|
| 0. Foundation | Clone + 11 RSS sources + 12 AI tags + tests green + 1ch Discord | ✅ |
| 0.5. Scrapers | +9 sources (1 Atom + 8 HTML scrapers: Sakana AI, Anthropic, HF Papers, Cursor, ELYZA, AI2, Kimi, Luma, BFL) | ✅ |
| 1. Dedup 5-layer + category webhooks | URL/`SequenceMatcher`/body_hash/thread/cluster + category webhooks | ✅ |
| 2. Trust-tier + hype-filter + LLM fallback | Source tier scoring, hype detection, MCP-based tagging | ✅ |
| 3. Benchmarks + GitHub Trending | LMArena + MTEB + GitHub Trending (scraping) + DB v5 snapshots | ✅ |
| 3.5. Benchmark expansion | BigCodeBench + AlpacaEval added. Open LLM v2 / HELM deferred. | ✅ |
| 4a. Reaction collector | Discord message_id capture + Bot API reaction collector + DB v6 `reactions` table (scoring hook is a no-op returning 1.0) | ✅ |
| 4.5. Personalization | Bayesian (Beta posterior) recommendation from reactions, A/B test, dynamic Trending keywords | ⏳ |
| 5. JP sources + Podcast + Meta AI / Muse | +8 sources (Zenn / Qiita / Hatena / Cognitive Revolution + Meta AI News / Muse Gadget SDK) | ✅ |
| 6. Core extraction | Extracted [radar-core](https://github.com/Y-Kanekoo/radar-core) v0.1.0; stage 1 uses its normalization and fetch/parse data types | 🚧 |

The shared library `radar-core` is pinned to the v0.1.0 tag (and its commit in the lockfile).
Normalization and the fetch/parse data types are shared; fetch/parse logic with behavioral differences and Discord publishing stay in ai-radar for now.
radar-core masks Discord webhook URLs in httpx/httpcore logs at import time — an intended security hardening.
See the [staged adoption notes (Japanese)](docs/radar-core.md) for differences and next-stage candidates.
Before publishing to PyPI, the direct git dependency must be replaced (PyPI rejects direct URL dependencies).

## Sources (28 total, Phases 0 + 0.5 + 5)

28 enabled sources: 20 RSS/Atom direct + 8 HTML scrapers. The six Phase 5 JP/Podcast feeds
were checked with curl (HTTP 200), parsed as RSS/Atom, and reviewed against
robots.txt and published terms on 2026-10-31; the two Meta AI / Muse official feeds
(`meta-ai-news` and `muse-gadget-sdk-releases`) were verified on 2026-12-13. The original 20 sources retain their
2026-05-13 verification date. `fetch_kind: rss` includes Atom and RSS 1.0 (RDF).

| Category | Sources |
|---|---|
| **Release (RSS)** | Hugging Face Blog, Google Research Blog, Microsoft AI News, Midjourney Updates, Sakana AI, Meta AI News |
| **Release (scraper)** | Anthropic News, Kimi Blog (Moonshot), Luma AI News, Black Forest Labs |
| **Paper (RSS)** | arXiv cs.LG |
| **Paper (scraper)** | Hugging Face Papers (Daily), Allen AI Blog |
| **Newsletter (RSS)** | TLDR AI, Ben's Bites, Latent Space |
| **Podcast (RSS, category: newsletter)** | The Cognitive Revolution |
| **Tool / Code Editor (RSS)** | Windsurf, Replit, Muse Gadget SDK Releases |
| **Tool / Code Editor (scraper)** | Cursor |
| **JP (RSS/Atom)** | Stockmark, Zenn LLM, Zenn 生成AI, Qiita LLM, Qiita 生成AI, Hatena Bookmark AI |
| **JP (scraper)** | ELYZA News |

The Cognitive Revolution uses the existing `newsletter` category and Tier 3,
including its Discord webhook. Episodes retain their page URL when available;
otherwise their audio enclosure URL is used as the reference. Audio is never
downloaded or republished. Zenn and Qiita use Tier 4, and Hatena uses Tier 5.
Overlapping topic/tag feeds use the existing cross-source deduplication.

See [config/sources.yaml](config/sources.yaml) for feed URLs, fetch limits,
verification dates, and license notes, and [docs/sources.md](docs/sources.md) for
selection rationale and excluded sites.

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

| Tier | Examples | Score weight |
|---|---|---|
| 1 | Anthropic, Google Research | 1.0 |
| 2 | arXiv cs.LG, Kimi Blog | 0.8 |
| 3 | TLDR AI, Ben's Bites, Latent Space | 0.7 |
| 4 | Zenn, Qiita | 0.5 |
| 5 | Hatena Bookmark AI | 0.3 |

Tier controls delivery priority. The arXiv cs.LG configuration records the
source as a preprint repository with `review_status: unknown`.

Time decay λ per category (`src/ai_radar/crawler/scoring.py`): `release=0.5` (~1.4d half-life),
`newsletter=0.4` / `tool=0.4` / `trend=0.4` (~1.7d), `benchmark=0.3` / `jp=0.3` (~2.3d),
`podcast=0.2` (~3.5d), `paper=0.05` (~13.9d), default `0.3`. Delivery threshold = `0.5`.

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

Claude Desktop or Claude Code generates these suggestions from the MCP tool results.
See [MCP and optional API summarization](#mcp-and-optional-api-summarization) for the separate summary tool.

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

## Discord webhooks by category (Phase 1)

`scripts/notify_discord.py` dispatches articles per `source.category`. Configure
one webhook URL per channel via env var, or use a single `DISCORD_WEBHOOK_URL`
as fallback for all categories.

The 5 article notification categories are `release`, `paper`, `newsletter`, `tool`, and `jp`.
The benchmark job handles `benchmark` and `trend`. The `podcast` webhook setting
is reserved, and The Cognitive Revolution uses `newsletter`.

| Env var | Channel example | Categories |
|---|---|---|
| `AI_RADAR_DISCORD_WEBHOOK_RELEASE` | `#ai-radar-release` | Anthropic, HF Blog, Google Research, MS AI, Sakana, BFL, Luma, Kimi, Midjourney, Meta AI News |
| `AI_RADAR_DISCORD_WEBHOOK_PAPER` | `#ai-radar-paper` | arXiv cs.LG, HF Papers, AI2 |
| `AI_RADAR_DISCORD_WEBHOOK_NEWSLETTER` | `#ai-radar-newsletter` | TLDR AI, Ben's Bites, Latent Space, The Cognitive Revolution |
| `AI_RADAR_DISCORD_WEBHOOK_TOOL` | `#ai-radar-tool` | Windsurf, Replit, Cursor, Muse Gadget SDK Releases |
| `AI_RADAR_DISCORD_WEBHOOK_JP` | `#ai-radar-jp` | Stockmark, ELYZA, Zenn, Qiita, Hatena |
| `AI_RADAR_DISCORD_WEBHOOK_BENCHMARK` | `#ai-radar-benchmark` | Benchmark diffs from `scripts/track_benchmarks.py` (LMArena, MTEB, BigCodeBench, AlpacaEval; Phase 3 / 3.5) |
| `AI_RADAR_DISCORD_WEBHOOK_TREND` | `#ai-radar-trend` | GitHub Trending diffs from `scripts/track_benchmarks.py` (Phase 3) |
| `AI_RADAR_DISCORD_WEBHOOK_PODCAST` | `#ai-radar-podcast` | reserved; The Cognitive Revolution uses `newsletter` |
| `DISCORD_WEBHOOK_URL` | (legacy / fallback) | any category without a specific webhook |

Resolution order: per-category env > `DISCORD_WEBHOOK_URL` fallback > skip.
Each category has an independent notification record (`channel=discord_<category>`),
so the same article is delivered only once per category.

Configure these as **GitHub Actions secrets**: the article categories for `crawl.yml`, and `..._BENCHMARK` / `..._TREND` for `benchmarks.yml`.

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
Local stub tests do not establish real credentials or actual Discord reachability.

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

The scoring layer (`crawler/scoring.user_interest_for`) has the data path wired
but **returns the default 1.0** until Phase 4.5, when a Beta posterior over
`user_interest_for(slug)` is applied to `should_deliver`. Reaction data needs
2–4 weeks of accumulation before the posterior is meaningful.

The Bot token must have **View Channels / Read Message History** permissions in the channels
it reads. Webhooks alone cannot read reactions (write-only).

> ⚠️ `?wait=true` makes Discord block until the message is delivered (~1–2s per
> request) instead of fire-and-forget (~50ms). If `notify_discord.py` hits
> timeouts during peak batches, raise `--rate-delay` (default 1.0s) accordingly.

## MCP server usage

The local MCP server exposes 6 tools by default that you can call from Claude Desktop / Claude Code:

- `search_articles(query, tags?, date_from?, date_to?, limit, offset)` — full-text search via SQLite FTS5+BM25
- `list_recent(days, source?, tag?, limit)` — recent articles
- `get_article(article_id, include_body)` — article details
- `list_sources()` — aggregated sources with counts
- `list_tags(min_count, limit)` — tag occurrence counts
- `get_untagged_articles(days, limit)` — Phase 2 LLM-fallback helper (untagged articles for manual classification)

Register it in your MCP client config (`claude_desktop_config.json` or `.mcp.json`):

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

DB path resolution order: `AI_RADAR_DB_PATH` env var > repo-local
`data/articles.db` > `~/Library/Caches/ai-radar/articles.db` (macOS).

## Verification scope (verified offline vs. unverified)

All default automated checks run **completely offline** with zero paid API calls and zero real Discord posts.
The table below distinguishes what is verified in this repository from what remains unverified (or stub-only):

| Component / Channel | Verified offline | Unverified / requires live acceptance |
|---|---|---|
| **Source config, schema & docs** | Unit tests validate `config/sources.yaml` (28 enabled sources: 20 RSS/Atom + 8 HTML scrapers), `config/tag_rules.yaml` (12 AI tags), `config/blocked.yaml`, scraper/benchmark registries, and consistency with `README.md`, `README.ja.md`, and `docs/sources.md` | Live availability, current robots.txt/ToS, and rate-limit behavior of all 28 external URLs and 5 benchmark endpoints (opt-in `--integration` tests are excluded from default offline runs) |
| **Crawl, dedup & DB v6 storage** | Unit and offline integration tests verify fixture RSS/Atom/RDF/HTML ingestion, 5-layer dedup, anti-tag filtering, hype detection, tagging, and SQLite schema/migration with `httpx.MockTransport` and sockets blocked | Live multi-source crawl timing and upstream HTML layout changes |
| **Public RSS / Atom & Pages** | Unit, offline integration, and CLI E2E smoke tests run `scripts/build_pages.py` and verify `feed.atom`, `feed.xml`, `tags/<tag>.xml`, `index.html`, `sources.html`, and `tags.html` (including Article 47-5 snippet-only boundary) | Live GitHub Pages deployment and GitHub Releases DB snapshot publish/restore |
| **Local MCP server** | Unit tests and offline stdio E2E smoke tests start `python -m ai_radar` against a crawled SQLite DB and verify the 6 default tools (`search_articles`, `list_recent`, `get_article`, `list_sources`, `list_tags`, `get_untagged_articles`) and absence of `summarize_article` when `ANTHROPIC_API_KEY` is unset | Interactive client UX in Claude Desktop / Claude Code and paid Anthropic API calls via opt-in `summarize_article` |
| **Discord webhooks (articles & benchmarks)** | **Stub-verified only**: unit tests, offline integration (`MockTransport`), and E2E smoke (`scripts/notify_discord.py` against a local loopback `fake_server`) verify category routing, score filtering, `?wait=true` `message_id` persistence, retry/429 handling, `--dry-run`, secret redaction, and notification outcomes (`unconfigured` / `empty` / `score_filtered` / `sent` / `failed` / `partial_failure` / `partial_configuration` / `dry_run`) | **Live Discord delivery to approved production channels** and real GitHub Actions secret configuration (`AI_RADAR_DISCORD_WEBHOOK_*`, `DISCORD_WEBHOOK_URL`). A green `crawl.yml` Actions run alone does not prove delivery to every destination |
| **Discord reaction collector (Phase 4a)** | **Unit/stub-verified only**: Bot API client parsing, DB persistence (`reactions` table), and safe exit 0 when `AI_RADAR_DISCORD_BOT_TOKEN` is unset | Live Bot API authentication, channel permissions (`View Channel` / `Read Message History`), and real reaction polling |

Run the offline verification suite locally:

```bash
local-ci run .
uv run --locked pytest -m "not integration"
```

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

## MCP and optional API summarization

By default, ai-radar's MCP tools query the local database. Claude Desktop or Claude Code
can use the results to generate summaries or suggest tags interactively.

For qa-radar compatibility, the server also registers `summarize_article` at startup
when the `anthropic` SDK (available via the optional `[ai]` extra) is installed and
`ANTHROPIC_API_KEY` is set. Calling this optional tool sends article text to the Anthropic API.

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
