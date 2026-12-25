"""Build the class map that lets BirdNET+ V3.0 run with the BirdNET 2.4 species list.

BirdNET+ V3.0 has 11,725 classes under partly different names. The station's
language files, species range model, illustrations and history all use the
names of BirdNET 2.4, so the V3.0 model is run "through" that list: every V3.0
class is paired with the 2.4 label for the same species, and classes without
one are dropped.

    python3 build_birdnet_v3_classes.py BirdNET+_V3.0_Global_12K_Labels.csv

writes model/BirdNET_GLOBAL_12K_V3.0_Model_FP16_Classes.txt: one line per V3.0
output, holding the matching BirdNET 2.4 label or nothing.
"""
import csv
import json
import os
import sys

MODEL_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'model')
V2_4 = 'BirdNET_GLOBAL_6K_V2.4_Model_FP16'
V3 = 'BirdNET_GLOBAL_12K_V3.0_Model_FP16'

# V3.0 classes that are not species, and the people and dogs it files under their species.
SOUNDS = {
    'Homo sapiens': 'Human vocal',
    'Canis familiaris': 'Dog',
    'Engine': 'Engine',
    'Fireworks': 'Fireworks',
    'Gun': 'Gun',
    'Siren': 'Siren',
    'Power tool': 'Power tools',
}


def main(labels_csv):
    with open(os.path.join(MODEL_PATH, f'{V2_4}_Labels.txt')) as f:
        old = [line.strip() for line in f]
    with open(labels_csv, newline='', encoding='utf-8') as f:
        rows = list(csv.DictReader(f))

    known = set(old)
    paired = [SOUNDS.get(row['scientific_name'], row['scientific_name']) for row in rows]
    paired = [name if name in known else '' for name in paired]
    taken = set(paired)
    renamed = 0

    def pair(i, match):
        nonlocal renamed
        if not paired[i] and match in known and match not in taken:
            paired[i] = match
            taken.add(match)
            renamed += 1

    # Same species under a newer scientific name: a common name still matches in some language.
    for column in rows[0]:
        language = column.removeprefix('common_name_')
        path = os.path.join(MODEL_PATH, 'l18n', f'labels_{language}.json')
        if language == column or not os.path.exists(path):
            continue
        with open(path) as f:
            by_name = {}
            for sci, name in json.load(f).items():
                if name != sci:
                    by_name.setdefault(name.lower(), sci)
        for i, row in enumerate(rows):
            if row[column]:
                pair(i, by_name.get(row[column].lower()))

    # Moved to another genus without keeping any common name: the epithet is still unique.
    def epithets(names):
        out = {}
        for name in names:
            out.setdefault(name.split(' ')[-1], []).append(name)
        return {epithet: found[0] for epithet, found in out.items() if len(found) == 1}

    left_old = epithets(name for name in known - taken if ' ' in name)
    left_new = epithets(row['scientific_name'] for i, row in enumerate(rows)
                        if not paired[i] and row['taxon_group'] == 'Aves')
    index = {row['scientific_name']: i for i, row in enumerate(rows)}
    for epithet, name in left_new.items():
        if epithet in left_old:
            pair(index[name], left_old[epithet])

    with open(os.path.join(MODEL_PATH, f'{V3}_Classes.txt'), 'w') as f:
        f.writelines(f'{name}\n' for name in paired)
    with open(os.path.join(MODEL_PATH, f'{V3}_Labels.txt'), 'w') as f:
        f.writelines(f'{name}\n' for name in old)
    missing = sorted(known - taken)
    print(f'{len(rows)} V3.0 classes, {len(taken) - 1} paired with a BirdNET 2.4 label, {renamed} of them under '
          f'another scientific name. {len(missing)} BirdNET 2.4 labels have no V3.0 class.')
    return missing


if __name__ == '__main__':
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    main(sys.argv[1])
