---
name: atlas-paper-library
description: Optional Research Atlas companion skill for local Zotero & MinerU paper library workflows. Provides IEEE catalog listing, abstract screening, cached fulltext reading, caption-first figure inspection, exact symbol grep, and semantic vector search. Enable only when optional_modules.zotero or optional_modules.mineru is enabled.
---

# Research Atlas — Paper Library Companion Skill (`atlas-paper-library`)

This optional skill is active only when you opt in to the **Zotero (`zotero`)** and/or **MinerU (`mineru`)** modules in Research Atlas Settings and install with `--with-papers`.

Leave library organization and collections to **Zotero**. Never convert PDFs to `.txt` repeatedly — parsed Markdown fulltext, extracted figures, and optional chunk vectors are cached under `<ATLAS_HOME>/papers/` (`%LOCALAPPDATA%\ResearchAtlas\papers\` on Windows or `~/.research-atlas/papers/` on macOS/Linux).

## Mandatory Literature Verification Protocol

1. **Catalog First (`paper_catalog`)**:
   - Fetch canonical entries in standard IEEE citation format (`collection`, `year_from`, `year_to`, `query`, `doc_type`, `compact`).
   - Duplicates are hidden by default and Unicode dashes are normalized (`multi-scale` matches `multi–scale`).
2. **Scope & Abstract Screening (`paper_abstracts`)**:
   - Select candidate `paper_keys` and inspect abstracts to screen relevance (`include_toc=true` only when section outlines are needed).
3. **Fulltext & Caption-First Figure Verification (`paper_read`, `paper_figures`, `paper_grep`) — PRIMARY**:
   - Read cached fulltext via `paper_read` (`section="toc"`, heading-bounded `section="<heading>"`, or `offset`/`max_chars`), or sweep exact symbols/equations via `paper_grep`.
   - **Caption-First Figure Reading**: Call `paper_figures` (1–15 `paper_keys` per call) to inspect each figure's **verbatim original caption**, `figure_label`, `page_no`, and `image_path`. Locate the target figures from captions, then batch-read their `image_path` files directly with multimodal `read_file` for ground-truth curves, values, and micrographs. Treat MinerU's auto-parsed chart/table text strictly as unverified reference only (hidden by default; opt in via `include_mineru_parse=true`).
   - **Never draw final scientific conclusions, quantitative parameters, or mechanisms from abstracts alone.**
4. **Vector Semantic Search (`paper_vector_search`) — COMPLEMENTARY**:
   - Use for conceptual queries or pinpointing passages across the corpus (with automatic offline FTS5 fallback, per-paper diversity cap `max_per_paper=2`, and `References`/`<details>` exclusion by default). Combine both structured catalog reading and semantic search on broad reviews.
5. **Maintenance (`paper_maintain`)**:
   - `action="status"` (instant readiness check), `action="sync"` (incremental read-only Zotero sync + new PDF parse), `action="refresh"` (refresh citations/dedup/captions without re-embedding), or `action="bootstrap_dsh"` (import cached store).

## CLI Reference (`atlas-ctl.mjs`)

```bash
node --no-warnings "<SKILL_DIR>/scripts/atlas-ctl.mjs" papers --query "diffusion" --compact
node --no-warnings "<SKILL_DIR>/scripts/atlas-ctl.mjs" abstracts PAPERKEY1 PAPERKEY2
node --no-warnings "<SKILL_DIR>/scripts/atlas-ctl.mjs" read-paper PAPERKEY1 --section "Discussion"
node --no-warnings "<SKILL_DIR>/scripts/atlas-ctl.mjs" figures PAPERKEY1 PAPERKEY2 --kind chart
node --no-warnings "<SKILL_DIR>/scripts/atlas-ctl.mjs" paper-grep "dT/dt" --max-per-paper 3
node --no-warnings "<SKILL_DIR>/scripts/atlas-ctl.mjs" vsearch "transient transport kinetics" --top-k 10
node --no-warnings "<SKILL_DIR>/scripts/atlas-ctl.mjs" paper-maintain status
```
