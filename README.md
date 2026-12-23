# Living AI for Food Safety — living evidence map

**[Open the live Living SLR dashboard](https://basvandervelden.github.io/ai_food_safety_review/)**

An independent, searchable evidence-map prototype that builds on van Meer et al. (2026), [*Artificial intelligence in food safety*](https://doi.org/10.1038/s41538-026-00925-1), *npj Science of Food*.

**Current status:** the daily OpenAlex search and public dashboard deployment are active. Automatically discovered records are **candidates**, not expert-verified systematic-review inclusions. See the [latest refresh runs](https://github.com/basvandervelden/ai_food_safety_review/actions/workflows/update-literature.yml) and [search progress](data/search_progress.json) for the current search status.

## ASReview classifier (prepared; validation pending)

The standalone [ASReview classifier workflow](docs/asreview_classifier.md) prepares a TF-IDF/logistic-regression classifier from the original 1/0 eligibility labels, with an internal holdout, predictions for the OpenAlex discovery pool, and an independently blinded validation sample of up to 300 records. Final eligibility labels are not equivalent to independent human title/abstract screening decisions. The classifier workflow is separate from the live candidate map: its predictions are not deployed to make final inclusion or exclusion decisions. Data exports and trained models used for this work must remain private unless explicitly approved for release.

## Public metadata and private abstract retrieval

The daily updater can use abstracts supplied by OpenAlex in memory for screening,
but does not retain those abstracts in its public JSON/JS exports. The public
OpenAlex discovery pool, evidence-map data and dashboard contain bibliographic
metadata, classifications and original short summaries, not copied abstract
or full-text collections.

The separate DOI-verified [abstract retrieval tools](docs/abstract_enrichment.md)
can recover missing abstracts from Europe PMC, PubMed and Crossref. Their local
cache is Git-ignored; retrieved third-party text and restricted exports must
remain in access-controlled private storage. No bulk abstract-retrieval workflow
runs in this public repository. The linked retrieval notes describe the earlier
public-workflow shutdown, not the current daily OpenAlex metadata scan. Public
availability does not itself establish permission for bulk redistribution.

## Daily OpenAlex scan (from 2024)

The [Refresh literature](.github/workflows/update-literature.yml) GitHub Actions
workflow is **active** and scheduled daily at 06:15 UTC (the actual start time
may vary). It searches each year from **2024-01-01 through today**, fetching up
to 20 pages of 100 works per query/year. All discovered records are retained
in a public metadata-only pool; records passing the heuristic screening are
deduplicated by DOI and added as **automated candidates** to the public dashboard.
The [23 December 2026 run](https://github.com/basvandervelden/ai_food_safety_review/actions/runs/51348665699)
completed its update, tests and Pages deployment successfully. The date and
status of subsequent searches are recorded in [data/search_progress.json](data/search_progress.json).

**Cost controls:** the configured search budget assumes $0.001 per API call.
The pipeline stops after at most 900 search requests per run (approximately
$0.90 at that rate), or earlier if the
API reports that the available daily credits are nearly exhausted. It saves
`data/search_progress.json` and resumes from the next query/page on the next run.
Once all planned searches finish, it stops rather than artificially spending
the remaining free budget. New daily runs rescan the period to discover newly
indexed older publications. If the OpenAlex API cap or a query's 20-page limit
is reached, completeness is **not** guaranteed.

Set `OPENALEX_API_KEY` under repository **Settings → Secrets and variables
→ Actions → Repository secrets**. The API key is free; the workflow fails
with an actionable error if it is absent. Daily runs deliberately leave
`OPENAI_API_KEY` unset to avoid separate paid LLM costs. Avoid enabling paid
OpenAlex prepayment if you require strictly zero payment, since other use
of the same key can affect the remaining free budget.

## What exactly is included?

The original **166-record curated baseline** consists of:

- **160 unique original papers**, transcribed from the **161 included-study table entries** in Tables 1–5 of the published systematic review. One paper, reference **128** (Wang et al.), appears twice in Table 2 under two implementation contexts, so the number of unique papers in the tables is 160.
- **6 additional research articles** published after the review's literature-search cutoff (1 April 2024). They came from the previous DOI-linked demonstration dataset. They are labelled `post_review_sample` and **must not be presented as included in the original systematic review**.

The published article explicitly reports **161 included studies**, not 166. The 166-record baseline is the expanded and deduplicated starting collection, **not the current live total**. The evidence map now also includes automatically discovered candidates, with the current counts shown on the [live dashboard](https://basvandervelden.github.io/ai_food_safety_review/) and current records in [data/papers.json](data/papers.json). These candidates are not validated review inclusions. The broader [data/openalex_pool.json](data/openalex_pool.json) contains the metadata-only discovery pool, including works not selected by the heuristic.

`data/original_review_records.json` contains the original source records and reference numbers, while `data/starter_22_archive.json` preserves all 22 records from the previous demonstration version (only six were added to the baseline).

All original paper titles, years, and citations were transcribed from the article's reference list, with original table-level classifications retained (`domain`, `application`, `data_collection_method`, `original_ai_techniques`, and `target`). The extra broad display tags (`data_type`, `ai_method`) are automatically grouped from these table values and **have not been manually validated against the underlying papers**. Metadata were not re-checked paper by paper against publisher sites. Not every article has an explicit DOI in the article's references; missing DOI links therefore open a bibliographic search rather than asserting a guessed DOI. The published extraction tables should be the authoritative source for research-grade interpretation.

## Open the site

Use the [live GitHub Pages dashboard](https://basvandervelden.github.io/ai_food_safety_review/) for the updated evidence map. A local checkout can be served as below; the renderer pre-renders the current visible record set even when JavaScript is disabled. JavaScript adds metadata search, filters, article details, descriptive charts, local review decisions and downloads. The renderer also generates a standalone offline HTML snapshot outside the repository; this snapshot includes its own data, CSS and JavaScript but does not update automatically.

For local serving:

```bash
python -m http.server 8000
```

Then visit `http://localhost:8000` from the project directory.

## Data and provenance

- `data/papers.json` — live evidence-map database, with source-labelled baseline records and automated candidates.
- `data/openalex_pool.json` — broader metadata-only OpenAlex discovery pool, including works not selected for the dashboard.
- `data/search_progress.json` — current scan progress, last check and coverage warnings.
- `data/digest.json` — current ingestion digest; counts represent the prototype's ingestion, not all papers published.
- `data/papers.csv` — flat bibliographic export of visible records, including original table method and citation fields. The `additional_contexts` field is JSON encoded where needed.
- `data/original_review_records.json` — 160 original unique bibliographic records, original reference numbers and any secondary implementation contexts.
- `data/starter_22_archive.json` — preserved earlier curated demonstration data, not all displayed in the updated site.
- `agent/import_original_review.py` — reproducible extraction of Tables 1–5 from a locally provided PDF of the open-access review. The original PDF itself is not redistributed in this project.
- `agent/build_baseline.py` — creates the 166-record baseline from the original data and six post-review publications. **This overwrites `papers.json`; do not run after an automated update unless you intend to reset the dataset.**
- `agent/render_static.py` — rebuilds prerendered HTML, standalone HTML, and CSV after changes.

## Manual candidate monitoring

`agent/update.py` searches OpenAlex, deduplicates DOI-based records and classifies
candidates using rule-based heuristics or an optional OpenAI model. The scheduled
workflow explicitly disables the OpenAI API; **the current daily pipeline uses
no LLM**. For a manual run, use **Actions → Refresh literature → Run workflow**.
The workflow validates the generated data and commits the metadata checkpoint
back to the default branch. For local, heuristic-only testing (use your own
OpenAlex key, never commit it):

```bash
export OPENALEX_API_KEY='your-openalex-key'
unset OPENAI_API_KEY
python agent/update.py --dry-run --days 90 --per-query 40
python agent/update.py --days 90 --per-query 40
python agent/render_static.py
```

Newly retrieved papers are `automated_candidate`, never automatically marked as expert verified. A separate reviewer workspace records local browser decisions; download overrides to `data/review_overrides.json` to apply these through the pipeline. This is not a secure multiuser research-audit system; researcher approval and validation are necessary before treating candidates as review inclusions.

## Automatic public site publishing (enabled)

When the workflow commits updated files using its automatic `GITHUB_TOKEN`, this does **not** by itself trigger a GitHub Pages branch build. The package therefore includes a separate opt-in `deploy` job that directly deploys a fresh Pages artifact on every successful literature refresh.

The working deployment configuration is **Settings → Pages → Source: GitHub Actions**, with repository variable `PUBLISH_PAGES=true` (under **Settings → Secrets and variables → Actions → Variables**). The `update` job refreshes and validates data; the `deploy` job publishes the resulting site. A manual refresh uses **Actions → Refresh literature → Run workflow**.

No Pages hosting is needed just to search and update the source data on GitHub. Keep in mind that a separate manually downloaded HTML demo is never live-connected to the GitHub repository. The site has no background browser agent; all retrieval occurs in the scheduled Python job.

If GitHub Actions cannot commit, check branch protection and workflow permissions. The workflow declares `contents: write` for its update job. Scheduled runs only execute on the repository's default branch and GitHub may disable inactive scheduled workflows in public repositories.

## Quality checks

```bash
python -m unittest discover -s tests -v
node --check assets/app.js
```

The daily workflow validates generated data before committing and publishing. The original 166-record baseline also underwent browser tests of search, source filters and no-JavaScript rendering. The historical test counts are not current dashboard totals. These checks verify software and data consistency, not the scholarly eligibility or quality of the candidate literature; independent expert validation is still required.

This is an independent research prototype, not an official Wageningen University & Research, FAO, or journal service.

## One-time OpenAlex fulltext availability audit (166 baseline papers)

Use **Actions → Audit 166 papers: OpenAlex OA, PDF and XML → Run workflow**
to repeat this one-time baseline audit.
Requires the existing `OPENALEX_API_KEY` GitHub Actions repository secret.

This metadata-only audit checks the **160 unique original-review papers plus the
six post-review samples** (not the automatically discovered candidates).
DOIs are looked up directly; missing DOI matches use stringent checks on
title, first author and publication year. Uncertain matches remain *unknown*.

Successful runs commit three results:
- [data/fulltext_audit.md](data/fulltext_audit.md): headline counts and audit provenance.
- [data/fulltext_audit.csv](data/fulltext_audit.csv): each paper's OA status, PDF/XML
  availability, resolver links and match confidence.
- [data/fulltext_audit.json](data/fulltext_audit.json): machine-readable counts.

These files are only created after the first successful run. The job also uploads
them as downloadable GitHub Actions artifacts. No article content is downloaded
or redistributed; OpenAlex availability does **not** establish permission to
reproduce, mine or redistribute copyrighted material. OpenAlex PDF/XML availability
is a metadata indicator rather than proof that the content was retrieved and parsed.
