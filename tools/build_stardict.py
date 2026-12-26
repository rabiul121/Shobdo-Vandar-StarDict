#!/usr/bin/env python3
# Copyright (c) 2026 Tahmid
# This software is released under the MIT License.
# See the LICENSE file in the project root for full license details.
"""
Exports the Shobdo Vandar master lexicon (built by kindle_dictionary_builder.py)
to StarDict (.ifo / .dict / .idx) format so it can be used in KOReader, Readest
and any other StarDict-capable reader.

Produces two dictionaries, identical to the released MOBI files:

  stardict/shoddo_vandar_en-bn/   ->  English to Bangla  (en-bn, 93,960 headwords)
  stardict/bn-en/                 ->  Bangla to English + Bangla + Ortho

Each dictionary emits:
  *.ifo    - text header (StarDict v2.4.2, matching the working ortho reference format)
  *.dict   - entry data (HTML with KOReader-compatible classes)
  *.idx    - binary index:  word\0 + uint32 BE offset + uint32 BE size  (sorted)
  *.dict.dz / *.idx.dz - gzip copies (optional, KOReader reads both compressed & plain)

Format notes (matched to the working ortho reference dictionary):
  * ifo header is "StarDict's dict ifo file"
  * sametypesequence=h  (matches ortho; .dict is plain text, sizes come from .idx)
  * version=2.4.2
  * HTML wraps each entry in <div class="entry"> with <div class="headword">
    so KOReader's fuzzy-match / variation logic works.

Inflection support
------------------
StarDict .idx is a flat word->offset map with no native inflection index. To make
inflected forms resolve (e.g. বাগানে -> বাগান, walked -> walk), this script
generates every inflected form of each headword (using the same morphology
engines as the Kindle build) and adds them as extra .idx entries that point at
the headword's definition block. Looking up an inflected form therefore shows
the headword's entry.

Usage (run from the repository root, after building lexicon.db):

    python3 tools/build_stardict.py
"""
import gzip
import html as _html
import json
import os
import re
import sqlite3
import struct
import sys
import unicodedata
import argparse

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # project root
sys.path.insert(0, ROOT)                                            # entry_layout, bangla_merge, ...

import entry_layout
import bangla_merge
from entry_layout import fix_spelling
from kindle_dictionary_builder import (
    BanglaMorphologyEngine, EnglishMorphologyEngine,
    extract_bangla_pos, common_verb_forms,
)

DB_NAME = os.path.join(ROOT, 'lexicon.db')     # absolute, so chdir doesn't break it
OUT_DIR = os.path.join(ROOT, 'stardict')

# ---------------------------------------------------------------------------
# StarDict .idx binary record: null-terminated word + uint32 BE offset + uint32 BE size
# ---------------------------------------------------------------------------

def idx_record(word, offset, size):
    return word.encode('utf-8') + b'\0' + struct.pack('>II', offset, size)


def write_ifo(path, bookname, wordcount, description):
    """Write a StarDict ifo header matching the working ortho reference format."""
    text = (
        "StarDict's dict ifo file\n"
        "version=2.4.2\n"
        f"bookname={bookname}\n"
        f"wordcount={wordcount}\n"
        "idxfilesize={idxsize}\n"          # patched with the real size after idx is written
        "sametypesequence=h\n"
        "author=Shobdo Vandar\n"
        "email=\n"
        f"description={description}\n"
        "date=2026-12-26\n"
        "        url=https://github.com/rabiul121/Shobdo-Vandar-StarDict\n"
    )
    with open(path, 'w', encoding='utf-8') as f:
        f.write(text)


def patch_ifo_idxfilesize(path, idxsize):
    with open(path, 'r', encoding='utf-8') as f:
        text = f.read()
    text = text.replace('idxfilesize={idxsize}', f'idxfilesize={idxsize}')
    with open(path, 'w', encoding='utf-8') as f:
        f.write(text)


# ---------------------------------------------------------------------------
# Build KOReader-compatible HTML for one entry
#
# entry_layout.render() returns (head, body) where head is like
#   " /bhat/ <i>noun</i>"   and   body is the definition HTML.
# We split pronunciation/POS from the head, then emit:
#   <div class="entry">
#     <div class="headword">শব্দ</div>
#     <div class="meta"><span class="pronunciation">/শব্দ/</span></div>
#     <div class="meta"><span class="pos">noun</span></div>
#     ... original body ...
#   </div>
# ---------------------------------------------------------------------------

_HEAD_RE = re.compile(r'^\s*/([^/]+)/\s*(<i>.*?</i>)?\s*$')


def _make_entry_html(lemma, head, body):
    pronunciation = ''
    pos_text = ''
    m = _HEAD_RE.match(head or '')
    if m:
        pronunciation = m.group(1).strip()
        if m.group(2):
            pos_text = re.sub(r'<i>(.*?)</i>', r'\1', m.group(2)).strip()
    elif head:
        pm = re.match(r'<i>(.*?)</i>\s*$', head.strip())
        if pm:
            pos_text = pm.group(1).strip()

    parts = ['<div class="entry">']
    parts.append(f'<div class="headword">{_html.escape(lemma)}</div>')
    if pronunciation:
        parts.append(
            f'<div class="meta"><span class="pronunciation">'
            f'/{_html.escape(pronunciation)}/</span></div>'
        )
    if pos_text:
        parts.append(f'<div class="meta"><span class="pos">{_html.escape(pos_text)}</span></div>')
    parts.append(body)
    parts.append('</div>')
    return ''.join(parts)


def build_direction(direction, output_name, bookname, description, conn, include_ortho=True):
    """Render every headword of `direction` into one StarDict dictionary,
    plus inflection-alias index entries that point at headword definitions."""
    layout = entry_layout.EntryLayout(direction, DB_NAME)

    # ---- collect headword (word, definition) pairs -----------------------
    if direction == 'bn':
        rows = bangla_merge.merged_rows(
            conn, fix_spelling, extract_bangla_pos,
            BanglaMorphologyEngine.generate_inflections, common_verb_forms())
        pairs = []
        for n, (lemma, senses, forms) in enumerate(rows):
            head, body = layout.render(lemma, senses)
            pairs.append((lemma, head, body))
            if (n + 1) % 20000 == 0:
                print(f"  [{direction}] rendered {n + 1:,} headwords...")

    ortho_aliases = []
    if direction == 'bn' and include_ortho:
        pairs, ortho_aliases = add_ortho_to_bn_pairs(pairs)
    else:
        cur = conn.execute(
            "SELECT lemma, senses_json FROM master_lexicon "
            "WHERE lookup_direction = ? ORDER BY LOWER(lemma), lemma", (direction,))
        pairs = []
        for n, (lemma, senses_json) in enumerate(cur):
            senses = json.loads(senses_json)
            head, body = layout.render(lemma, senses)
            pairs.append((lemma, head, body))
            if (n + 1) % 20000 == 0:
                print(f"  [{direction}] rendered {n + 1:,} headwords...")

    # ---- load POS info for inflection generation -------------------------
    pos_dirs = [direction]
    if direction == 'bn':
        pos_dirs = ['bn-en', 'bn-bn']
    pos_map = {}
    placeholders = ','.join('?' * len(pos_dirs))
    cur = conn.execute(
        f"SELECT lemma, pos, lookup_direction FROM master_lexicon "
        f"WHERE lookup_direction IN ({placeholders})", pos_dirs)
    for _lemma, _pos, _ldir in cur:
        key = fix_spelling(_lemma) if _ldir in ('bn-en', 'bn-bn') else _lemma.strip().lower()
        existing = pos_map.get(key, '')
        if _pos and _pos not in ('', 'unk'):
            pos_map[key] = (existing + ', ' + _pos) if existing else _pos

    # ---- write .dict, build headword map --------------------------------
    pairs.sort(key=lambda p: unicodedata.normalize('NFC', p[0]))

    dict_path = os.path.join(OUT_DIR, output_name, f'shoddo_vandar_{direction}.dict')
    idx_path = os.path.join(OUT_DIR, output_name, f'shoddo_vandar_{direction}.idx')
    os.makedirs(os.path.dirname(dict_path), exist_ok=True)

    dict_data = bytearray()
    headword_map = {}      # word -> (offset, size)
    alias_map = {}         # inflected form -> (offset, size) of headword

    for word, head, body in pairs:
        word = unicodedata.normalize('NFC', word)
        definition = _make_entry_html(word, head, body)
        definition_bytes = definition.encode('utf-8')
        offset = len(dict_data)
        dict_data += definition_bytes
        size = len(definition_bytes)
        headword_map[word] = (offset, size)

    # ---- generate inflection aliases ------------------------------------
    alias_count = 0
    for word, _, _ in pairs:
        word = unicodedata.normalize('NFC', word)
        pos = pos_map.get(word)
        for alias in generate_inflection_aliases(word, pos, direction):
            alias_nfc = unicodedata.normalize('NFC', alias)
            if alias_nfc in headword_map or alias_nfc in alias_map:
                continue          # already a headword or already aliased
            alias_map[alias_nfc] = headword_map[word]
            alias_count += 1

    if ortho_aliases:
        for alias, lemma in ortho_aliases:
            if alias in headword_map or alias in alias_map:
                continue
            lemma = unicodedata.normalize('NFC', lemma)
            if lemma in headword_map:
                alias_map[alias] = headword_map[lemma]
                alias_count += 1

    # ---- merge headwords + aliases, write .idx --------------------------
    all_records = []
    for word, (offset, size) in headword_map.items():
        all_records.append((word, offset, size))
    for alias, (offset, size) in alias_map.items():
        all_records.append((alias, offset, size))
    all_records.sort(key=lambda r: unicodedata.normalize('NFC', r[0]))

    with open(dict_path, 'wb') as f:
        f.write(dict_data)

    with open(idx_path, 'wb') as f:
        for word, offset, size in all_records:
            f.write(idx_record(word, offset, size))

    idx_size = os.path.getsize(idx_path)
    total_entries = len(all_records)

    # ---- write .ifo ------------------------------------------------------
    ifo_path = os.path.join(OUT_DIR, output_name, f'shoddo_vandar_{direction}.ifo')
    write_ifo(ifo_path, bookname, total_entries, description)
    patch_ifo_idxfilesize(ifo_path, idx_size)

    # ---- gzip copies -----------------------------------------------------
    for src in (dict_path, idx_path):
        dst = src + '.dz'
        with open(src, 'rb') as f_in, gzip.open(dst, 'wb') as f_out:
            f_out.write(f_in.read())

    print(f"  [{direction}] {len(headword_map):,} headwords + {alias_count:,} "
          f"inflection aliases = {total_entries:,} index entries")
    print(f"         .dict={os.path.getsize(dict_path)/1e6:.1f} MB  .idx={idx_size/1e6:.1f} MB")
    return len(headword_map)


def generate_inflection_aliases(lemma, pos, direction):
    """Return a set of inflected forms for `lemma` (excluding the lemma itself)."""
    aliases = set()
    if direction == 'en-bn':
        for p in (pos or '').split(','):
            p = p.strip()
            if not p or p in ('', 'unk'):
                continue
            for f in EnglishMorphologyEngine.generate_inflections(lemma, p):
                if f and f != lemma:
                    aliases.add(f)
        if not pos or pos in ('', 'unk'):
            for f in EnglishMorphologyEngine.generate_inflections(lemma, None):
                if f and f != lemma:
                    aliases.add(f)
    else:  # bn / bn-en / bn-bn
        for f in BanglaMorphologyEngine.generate_inflections(lemma, pos):
            if f and f != lemma:
                aliases.add(f)
    return aliases


_ORTHO_INDEX = os.path.join(ROOT, 'ortho', 'ortho.idx')
_ORTHO_DICT = os.path.join(ROOT, 'ortho', 'ortho.dict')


def _clean_ortho_headword(value):
    value = re.sub(r'<span[^>]*class=["\']homograph-sup["\'][^>]*>.*?</span>', '', value, flags=re.S)
    value = re.sub(r'<[^>]+>', '', value)
    value = _html.unescape(value).strip()
    return ''.join(ch for ch in value if ch not in '¹²³⁴⁵⁶⁷⁸⁹⁰').strip()


def load_ortho_entries():
    """Load unique ortho definitions and alias words from its StarDict files."""
    if not os.path.exists(_ORTHO_INDEX) or not os.path.exists(_ORTHO_DICT):
        raise FileNotFoundError("ortho/ortho.idx and ortho/ortho.dict are required")

    with open(_ORTHO_INDEX, 'rb') as f:
        idx_data = f.read()
    with open(_ORTHO_DICT, 'rb') as f:
        dict_data = f.read()

    unique = {}
    aliases = []
    pos = 0
    while pos < len(idx_data):
        word_end = idx_data.find(b'\0', pos)
        if word_end < 0:
            raise ValueError("Malformed ortho .idx: missing word terminator")
        alias = idx_data[pos:word_end].decode('utf-8')
        off, size = struct.unpack('>II', idx_data[word_end + 1:word_end + 9])
        pos = word_end + 9
        if off + size > len(dict_data):
            raise ValueError("Malformed ortho .idx: definition offset outside .dict")

        key = (off, size)
        if key not in unique:
            definition = dict_data[off:off + size].decode('utf-8')
            match = re.search(r'<div class=["\']headword["\']>(.*?)</div>', definition, re.S)
            lemma = _clean_ortho_headword(match.group(1)) if match else alias
            if not lemma:
                lemma = alias
            lemma = unicodedata.normalize('NFC', lemma)
            unique[key] = (lemma, definition)
        else:
            lemma = unique[key][0]
        aliases.append((unicodedata.normalize('NFC', alias), lemma))

    entries = {}
    for lemma, definition in unique.values():
        entries.setdefault(lemma, definition)
    return entries, aliases


def merge_ortho_definition(existing_body, ortho_definition):
    definition = re.sub(
        r'<div class=["\']headword["\'][^>]*>.*?</div>\s*',
        '', ortho_definition, count=1, flags=re.S)
    if not definition.strip():
        return existing_body
    return (
        existing_body
        + '<hr class="ortho-divider"/>'
        + '<div class="ortho-entry">'
        + definition
        + '</div>'
    )


def add_ortho_to_bn_pairs(pairs):
    ortho_entries, ortho_aliases = load_ortho_entries()
    pair_by_lemma = {unicodedata.normalize('NFC', lemma): (lemma, head, body)
                     for lemma, head, body in pairs}

    for lemma, ortho_definition in ortho_entries.items():
        lemma = unicodedata.normalize('NFC', lemma)
        if lemma in pair_by_lemma:
            original_lemma, head, body = pair_by_lemma[lemma]
            pair_by_lemma[lemma] = (
                original_lemma,
                head,
                merge_ortho_definition(body, ortho_definition),
            )
        else:
            cleaned = re.sub(
                r'<div class=["\']headword["\'][^>]*>.*?</div>\s*',
                '', ortho_definition, count=1, flags=re.S)
            pair_by_lemma[lemma] = (lemma, '', cleaned)

    pairs = list(pair_by_lemma.values())
    pairs.sort(key=lambda pair: unicodedata.normalize('NFC', pair[0]))
    return pairs, ortho_aliases


def main():
    parser = argparse.ArgumentParser(description='Build unified StarDict dictionaries')
    parser.add_argument(
        '--no-ortho',
        action='store_true',
        help='Build the existing EN-BN and BN-EN-BN dictionaries without ortho entries',
    )
    args = parser.parse_args()

    if not os.path.exists(DB_NAME):
        sys.exit(f"ERROR: {DB_NAME} not found. Run kindle_dictionary_builder.py first to build it.")

    os.makedirs(OUT_DIR, exist_ok=True)
    conn = sqlite3.connect(DB_NAME)

    print("Building EN->BN StarDict dictionary ...")
    n1 = build_direction('en-bn', 'en-bn',
                         'Shobdo Vandar English-Bangla',
                         'English to Bangla (Bengali) dictionary. Headword meaning first, then '
                         'pronunciation, forms and WordNet senses.', conn,
                         include_ortho=not args.no_ortho)

    print("Building BN->EN+BN StarDict dictionary ...")
    n2 = build_direction('bn', 'bn-en',
                         'Shobdo Vandar Bangla',
                         'Bangla to English + Bangla dictionary. English meaning first, then the '
                         'Bangla definition, origin, phrases and related words, plus the '
                         'অর্থ Bangla-to-Bangla dictionary.', conn,
                         include_ortho=not args.no_ortho)

    conn.close()
    print()
    print("Done.")
    print(f"  EN->BN : {n1:,} headwords  -> stardict/en-bn/")
    print(f"  BN->EN+BN+Ortho : {n2:,} headwords  -> stardict/bn-en/")
    print("Each folder contains .ifo, .dict, .idx plus .dict.dz / .idx.dz gzip copies.")
    print("Inflected forms (e.g. walked) are included as index aliases.")


if __name__ == '__main__':
    main()
