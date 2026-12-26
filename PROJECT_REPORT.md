# Project Report: Shobdo Vandar (শব্দ ভান্ডার)

**Author:** Md. Rabiul Islam
**Date:** 2026-12-26
**Repository:** `C:\Users\robi\Desktop\Shobdo-Vandar-StarDict`
**Branch:** `main` (clean working tree)
**Latest release:** v1.8.0 (2026-12-26)

---

## 1. What this project is

**Shobdo Vandar** is a free, open-source pair of Kindle dictionaries for English ↔ Bangla (Bengali):

| Dictionary | Direction | Entries | File size |
|---|---|---|---|
| English → Bangla | `en-bn` | 93,960 | ~13.9 MB |
| Bangla → English + Bangla + Ortho | `bn` | 100,181 | ~26.4 MB |

Users install the `.mobi` files on a Kindle (copy into `documents/dictionaries/`, then activate in **Settings → Language & Dictionaries → Dictionaries**), and can tap any word in a book to read its meaning without leaving the page. The Bangla dictionary shows the English meaning first, then the Bangla definition — one file replaces the two separate files that earlier versions required.

The project began as a hobby project to learn Python and automated releases, and to have a good Bangla dictionary for reading Bangla literature on a Kindle. The first version was written with Antigravity, an AI pair programmer running Gemini 3.5 Flash.

**Key insight:** Kindle uses one dictionary per book language, so readers had to switch files. The v1.7.0 "merged" Bangla dictionary sews both languages into one tap.

---

## 2. How it works — the build pipeline

The pipeline is entirely in Python, driven by `kindle_dictionary_builder.py`. Data flows through these stages (also shown as a Mermaid diagram in `README.md`):

```
8 word lists → Merge in SQLite → Add endings (ভাতের, ভattere …) → Compile with kindlegen → Check lookups and release
```

### Stage 1 — Ingest raw sources into SQLite staging (`source_ingestion` table)

`kindle_dictionary_builder.py` reads eight raw dictionary sources and normalises them into one staging table:

| Source | File | Direction | Records | License |
|---|---|---|---|---|
| Aparajeyo | `Aparajeyo/entobn.abedb`, `bntoen.abedb` | en-bn, bn-en | 186,776 | No licence found |
| MinhasKamal | `MinhasKamal/BengaliDictionary_93.csv` | en-bn | 93,421 | GPL-3.0 |
| Ridmik | `Ridmik/dictionary` (SQLite) | en-bn | 13,474 | GPL-2.0 |
| Ankur | `Ankur/ankur_dictionary.csv` | en-bn | 1,984 | Not confirmed |
| Wiktionary | `Wiktionary/wiktionary_dictionary.json` | en-bn | 24 | CC-BY-SA 3.0 |
| Wiktionary (Bengali section) | `Wiktionary/bengali_wiktionary.jsonl` | bn-en | 15,752 | CC-BY-SA 4.0 |
| Hunspell | `Hunspell/bangla_spelling.dic` | bn-en | 30 | Not confirmed |
| BoiBhai | `BoiBhai/boibhai_dictionary.json` | bn-bn | 11 | Not confirmed |
| MuntashirAkon | `MuntashirAkon/BanglaDictionary.db` (SQLite) | bn-bn | 46,551 | GPL-3.0 |

Each source keeps its own licence in its own subdirectory (see `LICENSE` for the compliance rules). The repository's MIT licence covers only the builder code, not the word lists.

Bangla headwords are spelling-repaired (`fix_spelling` / `BanglaNormalizer.repair_headword`): an old font conversion produced errors such as `স্হান` → `স্থান`, `উত্পন্ন` → `উৎপন্ন`, and `ড়`, `ঢ়`, `য়` may be split into base + nuqta; both spellings are unified so taps match.

### Stage 2 — Build the master lexicon (`master_lexicon` table)

`build_master_lexicon_impl` groups staging records by headword + direction, deduplicates senses (normalised substring containment), assigns source priority (CuratedContexts > Wiktionary > BoiBhai > MuntashirAkon > Ridmik > MinhasKamal > Aparajeyo > Ankur > Hunspell), generates inflected forms, and inserts one row per unique headword.

- **English inflections:** `EnglishMorphologyEngine.generate_inflections` — regular/irregular verbs and nouns (e.g. `walked`, `children`, `stopped`), short adjectives, with a hard-coded irregular table.
- **Bangla inflections:** `BanglaMorphologyEngine.generate_inflections` — POS-aware nominal suffixes (`ভাতের`, `ছেলেরা`) and verb conjugations (`করছে`, `খেয়েছি`, `গেলাম`), handling vowel-raising (`লেখা` → `লিখি`), `যা` → `গে`, causative forms, and both Unicode spellings of `ড/ঢ/য়`. Sentence-final `।` is appended so `ভাত।` matches too.
- **Contextual enrichments:** `contextual_enrichments.json` hand-curates senses for common polysemous English words (`bank`, `run`, `present`, `set`, `book`, `spring`, `lead`) with contexts, examples in both languages, and Bangla meanings.

### Stage 3 — Merge Bangla-English and Bangla-Bangla (`bangla_merge.py`)

The merged `bn` dictionary joins the two Bangla directions into one entry per headword. Each sense carries a `part` (`en` or `bn`). When a headword exists in only one language, an `en-base` / `bn-base` sense names the word it may be a form of, so e.g. `পাহাড়ে` still leads to "hill" and `নাও` names `নেওয়া: to take` before showing "boat". Common verb forms take precedence.

### Stage 4 — Render Kindle XHTML (`entry_layout.py` + `KindleDictionaryCompiler`)

`entry_layout.py` builds the lookup-page markup:
- English entries: IPA pronunciation, part of speech, Bangla meaning first, irregular forms, "IN ENGLISH" senses (WordNet), examples, similar/opposites, "form of" base word.
- Bangla entries: pronunciation, word type, numbered Bangla senses (from MuntashirAkon HTML, parsed into POS/senses/origin/phrases/related), origin language, and capped lists of phrases/related words (`MAX_PHRASES=12`, `MAX_RELATED=12`, `MAX_ALSO=20`).
- Merged Bangla entries: English meaning first, then the Bangla definition.

Markup is Kindle-safe: only `div`, `p`, `b`, `i`, `small`, `hr`; plain `div` elements with `px` spacing (Kindle indents `p` by default); links dropped (pop-up disables them); every list capped so entries open fast.

`KindleDictionaryCompiler.compile_xhtml_shards` writes sharded XHTML files (1,000 entries per shard) with the Amazon `idx` namespaces (`idx:entry`, `idx:orth`, `idx:infl` — crucially `idx:infl` sits *inside* `idx:orth`, per Amazon's requirement, or kindlegen silently drops inflections). `compile_opf` writes the `dict.opf` package declaring `DictionaryInLanguage`, `DictionaryOutLanguage`, `DefaultLookupIndex`, cover image, and rights. Each shard is validated as well-formed XML with `expat`.

### Stage 5 — Compile MOBI with Amazon kindlegen

`compile_mobi` locates `kindlegen` (PATH, local folder, or Kindle Previewer 3 install locations on macOS/Windows/Linux) and runs:

```
kindlegen dict.opf -dont_append_source -gen_ff_mobi7 -o Shobdo_Vandar_<dir>_v<version>.mobi
```

`-dont_append_source` omits the unread source zip (more than half the Bangla file); `-gen_ff_mobi7` skips the newer book format kindlegen wastes time on. On macOS, `tools/get_kindlegen.sh` downloads and verifies Amazon's signed Kindle Previewer installer, extracts `kindlegen`, and caches it in `.kindlegen/`.

### Stage 6 — Verify (`check_dictionaries.py`)

`check_dictionaries.py` reads the compiled `.mobi` files directly (not the database, because the compiler can drop the inflection index and still report success) and parses the `INDX` structure to confirm that common inflected words reach the right headword — e.g. `walked` → `walk`, `ভাতের` → `ভাত`, `করছিলেন` → `করা`. A missing inflection index or a failed lookup is a hard failure. It also prints size/headword/form-list figures for build comparison.

---

## 3. Project structure (file-by-file)

### Root

| File | Purpose |
|---|---|
| `kindle_dictionary_builder.py` | Main build pipeline: ingestion, master lexicon, XHTML/OPF compilation, MOBI compilation via kindlegen, statistics, entry preview, CLI. |
| `bangla_merge.py` | Merges `bn-en` and `bn-bn` lexicon rows into one entry per headword for the `bn` dictionary; handles base-word fallback. |
| `entry_layout.py` | Renders Kindle lookup-page XHTML for all four directions (`en-bn`, `bn-en`, `bn`, `bn-bn`); includes Bangla definition parsing, origin/phrase/related-word handling, front matter, and source credits. |
| `check_dictionaries.py` | Verifies compiled `.mobi` files: parses INDX/inflection index, checks that tapped inflected words reach the right headword. |
| `version_manager.py` | Semantic versioning: show/validate/notes/bump, updates `version.json` and `CHANGELOG.md`, git commit + tag. |
| `version.json` | Current version: `1.8.0`. |
| `CHANGELOG.md` | Keep-a-Changelog log from v1.0.0 to v1.8.0. |
| `LICENSE` | MIT licence for the code; third-party data attribution and compliance rules for adding raw dictionaries. |
| `README.md` | Full user-facing docs: download/install, features per version, source table, architecture, how it works, local development (macOS/Windows/Linux). |
| `.gitignore` | Python bytecode, `.DS_Store`, `lexicon.db`, `*.log`, `/build/`, installer files, `/.kindlegen/`. |
| `contextual_enrichments.json` | Hand-curated senses for polysemous English words (bank, run, present, set, book, spring, lead) with bilingual examples. |
| `PROJECT_REPORT.md` | This report (newly created). |

### Source dictionaries (each with its own `README.md` and `LICENSE`/`COPYING.txt`)

| Folder | Content |
|---|---|
| `Ankur/` | `ankur_dictionary.csv` — 1,984 English→Bangla records. |
| `Aparajeyo/` | `entobn.abedb`, `bntoen.abedb` — UTF-16 key=value English→Bangla and Bangla→English. |
| `BoiBhai/` | `boibhai_dictionary.json` — 11-word Bangla→Bangla sample. |
| `EnglishReference/` | `english_reference.tsv.gz` (generated), `LICENSE-WordNet.txt`, `LICENSE-CMUdict.txt`, README. WordNet 3.0 + CMUdict data for English lookup pages. Built by `tools/build_english_reference.py`. |
| `Hunspell/` | `bangla_spelling.dic` — 30-word Bangla spelling sample. |
| `MinhasKamal/` | `BengaliDictionary_93.csv` — 93,421 English→Bangla records. |
| `MuntashirAkon/` | `BanglaDictionary.db` — 46,551 Bangla→Bangla HTML definitions. |
| `Ridmik/` | `dictionary` (SQLite) — 13,474 English→Bangla records; `COPYING.txt` (GPL-2.0). |
| `Wiktionary/` | `wiktionary_dictionary.json` (24-word en-bn sample), `bengali_wiktionary.jsonl` (9,936 bn-en senses). |

### `tests/` — unit tests (run on every PR and release)

| File | Covers |
|---|---|
| `test_dictionary_builder.py` | Bangla/English normalisers, morphology engines (inflections, verb conjugations, noun plurals, adjective limits), `extract_bangla_pos`, XML attribute escaping, XHTML `idx:infl` nesting inside `idx:orth`, Wiktionary conversion, verb-form-sense merging, master-lexicon merge priority. |
| `test_bangla_merge.py` | Merged Bangla dictionary: English-before-Bangla ordering, shared spellings across Unicode variants, base-word fallback, leaving Bangla definitions out. |
| `test_entry_layout.py` | Entry rendering: Bangla meaning first, inflected headword → base, unknown words, no Kindle-unsupported symbols, Bangla sections (latin, blocks, origin, related), abbreviation expansion, unusual definitions kept whole, capped phrase lists, sense numbers, origin suffixes, spelling repair, English equivalents from sources, Wiktionary meanings replacing reversed lists. |

### `tools/` — build and release tooling

| File | Purpose |
|---|---|
| `tools/build_on_mac.sh` | Runs what GitHub runs before a release on a Mac: get kindlegen, unit tests, clean old mobis, full rebuild, lookup check. |
| `tools/get_kindlegen.sh` | Downloads Amazon's signed Kindle Previewer installer, verifies the signature, extracts `kindlegen`, caches it in `.kindlegen/`. Mac-only (Intel via Rosetta). |
| `tools/build_wiktionary.py` | Rebuilds `Wiktionary/bengali_wiktionary.jsonl` from aKaikki.org Bengali extract. |
| `tools/build_english_reference.py` | Generates `EnglishReference/english_reference.tsv.gz` from WordNet + CMUdict. |
| `tools/build_stardict.py` | Exports the merged and inflected EN-BN and BN-EN-BN lexicons to StarDict 2.4.2 `.ifo`/`.dict`/`.idx` files. |
| `tools/poster.html` | Source of the poster and README images; drawn with `docs/loom.js`; photographed by `tools/render_poster.js`. |
| `tools/render_poster.js` | Renders poster assets (PNG/GIF) with Playwright + ffmpeg; needs Node.js. |
| `tools/get_kindlegen.sh` | See above. |

### `docs/` — project website (GitHub Pages at `tahmidxp96.github.io/Shobdo-Vandar/`)

| File | Purpose |
|---|---|
| `docs/index.html` | English homepage: hero with Kindle lookup simulator, what's new (v1.7.0 merge), fuller English pages, endings demo, poster, downloads, install, FAQ, developer guide. |
| `docs/bn/index.html` | Bangla translation of the homepage. |
| `docs/app.js` | Interactive logic: loom weaving, Kindle simulator pop-up, ending-comes-loose demo, GitHub release API integration for download buttons. |
| `docs/loom.js` | Jamdani-loom canvas library: weaves words into thread bitmaps, unraveller (ending comes loose), joiner (two cloths sewn), border pattern, letter/code-point extraction, conjunct detection. |
| `docs/style.css` | Indigo/gold/alta Jamdani theme, responsive layout, tabs, code blocks, Kindle simulator styling. |
| `docs/sitemap.xml` | Two URLs (en, bn). |
| `docs/google0f47ffe1f97025d4.html` | Google site verification file. |
| `docs/assets/` | `poster.png`, `poster-wide.png`, `comparison.png`, `border.png`, `download-en-bn.png`, `download-bn.png`, `endings.gif`, `sewing.gif`, `bn-bn.jpg`, `bn-en.jpg`, `bn.jpg`, `en-bn.jpg` (covers). |

### `.github/` — CI/CD

| File | Purpose |
|---|---|
| `.github/workflows/release.yml` | Merging a new version in `version.json` to `main` (or pushing a `v*` tag) triggers: unit tests → build + check MOBI dictionaries (macOS Intel) → publish GitHub Release with the two `.mobi` files and changelog notes. Skips if the version is already released. |
| `.github/workflows/checks.yml` | On PRs and pushes to `main`: unit tests (Ubuntu, Python 3.10) and compile + lookup check (macOS Intel). |
| `.github/actions/build-dictionaries/action.yml` | Composite action: hashes inputs to find an earlier artifact built from the same input (saves several minutes), otherwise builds with kindlegen and runs `check_dictionaries.py`; uploads compiled mobis as a 90-day artifact. |

---

## 4. Dictionary outputs and entry format

Two `.mobi` files are produced:

**English → Bangla (`en-bn`):** 93,960 entries, ~13.9 MB. A tap shows:
1. Headword + IPA pronunciation + part of speech
2. Bangla meaning(s) in bold (always first)
3. Irregular forms (FORMS)
4. "IN ENGLISH" — WordNet senses with examples, similar words, opposites
5. "form of" — base word for inflected headwords

**Bangla → English + Bangla + Ortho (`bn`):** 100,181 entries, ~26.4 MB. A tap shows:
1. Headword + pronunciation
2. English meaning first (from Wiktionary/other sources), then "বাংলা অর্থ" (Bangla definition)
3. Word type, numbered senses, origin (উৎস), phrases (বাগধারা ও প্রয়োগ), related words (সম্পর্কিত শব্দ)
4. "form of" base-word fallback when one side is missing

Kindle index: every headword gets `idx:infl`/`idx:iform` entries so inflected forms (`ভাতের`, `walked`, `করছিলেন`) resolve to the base headword.

---

## 5. How releases work

1. A version number is merged into `version.json` on `main` (or a `v*` tag is pushed).
2. `release.yml`'s `version` job decides whether to release (skips if already released).
3. The `release` job runs on macOS-15-Intel: unit tests → `build-dictionaries` composite action (builds both mobis, runs `check_dictionaries.py`) → extracts changelog notes via `version_manager.py notes` → publishes a GitHub Release with both `.mobi` files.
4. The website's download buttons point at the latest release assets via the GitHub Releases API, with static fallbacks.

v1.8.0 (2026-12-26) unifies the existing dictionaries with 45,630 ortho Bangla headwords and their alias forms. v1.7.1 was the same words as v1.7.0 but much smaller files (dropped the unread source zip) and faster builds. v1.7.0 introduced the merged Bangla dictionary, fuller English lookup pages, Wiktionary Bangla→English meanings, and covers/how-to-read pages.

---

## 6. Key design decisions and constraints

- **Kindle MOBI format, kindlegen required.** The `.mobi` files are Kindle dictionary format; compilation needs Amazon's `kindlegen` (obtained from Kindle Previewer 3). Linux has no Previewer 3, so the legacy 32-bit KindleGen 2.9 is used with `libc6-i386`.
- **One dictionary per book language.** Hence the merged `bn` dictionary combining English + Bangla in one file.
- **Pop-up size limits.** Entry markup avoids tables/lists/links, caps phrase/related lists, and keeps entries short so the Kindle pop-up opens fast.
- **Inflection index inside `idx:orth`.** Amazon requires `idx:infl` nested in `idx:orth`; kindlegen silently drops it otherwise (a bug fixed in v1.6.0).
- **Source isolation for licence compliance.** Each raw dictionary lives in its own folder with its own README/LICENCE; the root `LICENSE` and `README.md` carry the full attribution list; adding a new source requires updating those declarations.
- **Unconfirmed licences are disclosed.** Aparajeyo, Ankur, Hunspell, and BoiBhai have no confirmed licence; this is stated plainly rather than assumed.

---

## 7. Verification

The project unit suite passes. The StarDict exporter was run on the 427 MB master lexicon and produced 205,449 EN-BN index entries. The unified BN-EN-BN build adds the 46,268 unique ortho definition blocks and their 3,149,279 ortho aliases, producing 100,182 headwords and 6,239,855 total index entries. The plain and gzip `.dict`/`.idx` files and `.ifo` headers are present under `stardict/`.

---

## 8. Quick reference: common commands

```
python3 kindle_dictionary_builder.py              # build both dictionaries
python3 kindle_dictionary_builder.py --separate   # also build bn-en and bn-bn separately
python3 kindle_dictionary_builder.py -p "শব্দ"    # preview one entry in the terminal
python3 kindle_dictionary_builder.py -c           # compile again from existing database
python3 -m unittest discover -s tests             # run unit tests
python3 check_dictionaries.py build               # verify lookups in compiled mobis
python3 tools/build_stardict.py                     # build StarDict dictionaries
python3 version_manager.py show                   # show current version
tools/build_on_mac.sh                             # full Mac release check (tests + build + check)
```
