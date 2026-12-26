"""
Joins the Bangla-English and Bangla-Bangla entries of the lexicon into one entry per headword.

A Kindle uses one dictionary at a time for each book language, so a reader of Bangla books had to switch between
the two. In the merged dictionary (direction 'bn') a tap shows the English meaning first, then the Bangla definition.

Each sense gets a 'part': 'en' or 'bn' for the side it belongs to. When an entry lacks one side and its spelling is
also a form of a word that has it, an 'en-base' or 'bn-base' sense names that word. Without it the merge would hide
meanings: Kindle opens the entry of an exact match, so পাহাড়ে with a Bangla entry only would no longer lead to "hill".
"""
import json
import os
import re
import html
import struct
import unicodedata

SIDES = {'bn-en': 'en', 'bn-bn': 'bn'}

ROOT = os.path.dirname(os.path.abspath(__file__))
ORTHO_INDEX = os.path.join(ROOT, 'ortho', 'ortho.idx')
ORTHO_DICT = os.path.join(ROOT, 'ortho', 'ortho.dict')


def _clean_ortho_headword(value):
    value = re.sub(r'<span[^>]*class=["\']homograph-sup["\'][^>]*>.*?</span>', '', value, flags=re.S)
    value = re.sub(r'<[^>]+>', '', value)
    value = html.unescape(value).strip()
    return ''.join(ch for ch in value if ch not in '¹²³⁴⁵⁶⁷⁸⁹⁰').strip()


def load_ortho_entries():
    """Loads unique Ortho definitions and its existing alias index."""
    if not os.path.exists(ORTHO_INDEX) or not os.path.exists(ORTHO_DICT):
        return {}, {}

    with open(ORTHO_INDEX, 'rb') as f:
        index = f.read()
    with open(ORTHO_DICT, 'rb') as f:
        dictionary = f.read()

    unique = {}
    aliases = {}
    pos = 0
    while pos < len(index):
        end = index.find(b'\0', pos)
        if end < 0:
            raise ValueError('Malformed ortho.idx: missing word terminator')
        alias = unicodedata.normalize('NFC', index[pos:end].decode('utf-8'))
        offset, size = struct.unpack('>II', index[end + 1:end + 9])
        pos = end + 9
        if offset + size > len(dictionary):
            raise ValueError('Malformed ortho.idx: definition outside .dict')

        key = (offset, size)
        if key not in unique:
            definition = dictionary[offset:offset + size].decode('utf-8')
            match = re.search(r'<div class=["\']headword["\']>(.*?)</div>', definition, re.S)
            lemma = _clean_ortho_headword(match.group(1)) if match else alias
            lemma = unicodedata.normalize('NFC', lemma)
            unique[key] = (lemma, definition)
        else:
            lemma = unique[key][0]
        aliases.setdefault(lemma, set()).add(alias)

    entries = {}
    for lemma, definition in unique.values():
        entries.setdefault(lemma, definition)
    return entries, aliases


def merged_rows(conn, spelling_key, definition_pos, inflect, verb_forms, include_ortho=True):
    """
    Returns (lemma, senses, inflections) for every headword of either Bangla dictionary, sorted by headword.

    spelling_key maps the spellings of one word to one string, definition_pos finds the word types in a Bangla
    definition, and inflect(lemma, pos) lists the forms of a word. verb_forms maps each form of the commonest verbs to
    those verbs; the Bangla-English entries have already given such forms up to the verb.
    """
    entries = {}
    query = """SELECT lemma, pos, senses_json, inflections_json FROM master_lexicon
               WHERE lookup_direction = ? ORDER BY LOWER(lemma), lemma"""
    for direction, side in SIDES.items():
        for lemma, pos, senses_json, inflections_json in conn.execute(query, (direction,)):
            entry = entries.setdefault(spelling_key(lemma), {'pos': {}, 'en': [], 'bn': [], 'forms': {}})
            seen = [s['meanings'] for s in entry[side]]
            entry[side] += [dict(s, part=side) for s in json.loads(senses_json) if s['meanings'] not in seen]
            entry['pos'].update((p, None) for p in (pos or '').split(', ') if p not in ('', 'unk'))
            entry['forms'].setdefault(side, set()).update(json.loads(inflections_json or '[]'))

    for lemma, entry in entries.items():
        for sense in entry['bn']:
            entry['pos'].update((p.strip(), None) for p in (definition_pos(sense['meanings'][0]) or '').split(',') if p.strip())
        # Listed afresh and never re-sorted: the Kindle compiler shares equal lists, which keeps the index small
        forms = inflect(lemma, ', '.join(entry['pos']))
        if 'en' in entry['forms']:
            kept = entry['forms']['en']
            forms = [f for f in forms if f in kept or f not in verb_forms or lemma in verb_forms[f]]
        entry['forms'] = forms

    ortho_entries, ortho_aliases = load_ortho_entries() if include_ortho else ({}, {})
    for lemma, definition in ortho_entries.items():
        lemma = spelling_key(lemma)
        entry = entries.setdefault(lemma, {'pos': {}, 'en': [], 'bn': [], 'forms': {}})
        if not any(s.get('source') == 'Ortho' for s in entry['bn']):
            entry['bn'].append({
                'part': 'bn',
                'meanings': [definition],
                'source': 'Ortho',
                'pos': 'unk',
            })
    for lemma, aliases in ortho_aliases.items():
        lemma = spelling_key(lemma)
        if lemma in entries:
            entry_aliases = entries[lemma].setdefault('ortho_aliases', set())
            entry_aliases.update(aliases)

    bases = _bases(entries, verb_forms)
    rows = []
    for lemma, entry in sorted(entries.items(), key=lambda item: item[0].lower()):
        senses = entry['en'] + entry['bn']
        for side in SIDES.values():
            if not entry[side] and (lemma, side) in bases:
                base = bases[lemma, side]
                senses.append({'part': f'{side}-base', 'lemma': base, 'senses': entries[base][side],
                               'certain': base in verb_forms.get(lemma, []), 'source': 'Merged', 'meanings': []})
        forms = list(entry['forms'])
        forms.extend(entry.get('ortho_aliases', set()))
        forms = sorted(set(forms))
        rows.append((lemma, senses, forms))
    return rows


def _bases(entries, verb_forms):
    """Maps (headword, side) to the word it may be a form of, for the sides that a word could supply."""
    found = {}
    for base, entry in entries.items():
        for form in entry['forms']:
            if form not in entries:
                continue
            for side in SIDES.values():
                if entry[side] and not entries[form][side]:
                    # A common verb wins, then the longest word, which leaves the shortest ending to explain
                    rank = (base in verb_forms.get(form, []), len(base), base)
                    found[form, side] = max(found.get((form, side), rank), rank)
    return {key: rank[-1] for key, rank in found.items()}
