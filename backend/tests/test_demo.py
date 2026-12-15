import unittest
import hashlib
from backend.tests.tempdir import temporary_directory
from datetime import date
from pathlib import Path

from backend.app.services.demo import (Region, build_groups, case_number, classify_and_extract, date_blocks,
                  smarty_receipt, write_archive)


class Rules(unittest.TestCase):
    def test_calendar_limits_and_invalid_dates(self):
        today = date(2026, 11, 25)
        self.assertEqual(date_blocks('passport', '2020-02-29', '2030-02-28', today), [])
        self.assertEqual(date_blocks('passport', '2020-02-29', '2030-03-01', today), ['term_exceeded'])
        self.assertEqual(date_blocks('license', '2022-01-01', '2030-01-02', today), ['term_exceeded'])
        self.assertEqual(date_blocks('license', '2020-01-01', '2026-11-24', today), ['expired'])
        self.assertEqual(date_blocks('license', '2022-01-01', '2027-05-20', today), ['expiry_soon'])
        self.assertEqual(date_blocks('license', '', '2026-99-01', today), ['issue_unreadable', 'expiry_unreadable'])
        self.assertEqual(date_blocks('license', '2026-11-25', '2026-11-25', today),
                         ['expiry_soon', 'date_order'])

    def test_smarty_is_strict_and_simulated(self):
        self.assertEqual({key: smarty_receipt(key)['decision'] for key in ('commercial', 'mixed', 'residential', 'missing', 'zip', 'dpv', 'usps')},
                         {'commercial': 'pass', 'mixed': 'fail', 'residential': 'fail', 'missing': 'review', 'zip': 'fail', 'dpv': 'fail', 'usps': 'fail'})
        self.assertTrue(smarty_receipt('commercial')['simulated'])

    def test_number_matches_legacy_prefixes(self):
        self.assertEqual(case_number('42Example LLC', 'own'), 'Z42')
        self.assertEqual(case_number('42Example LLC', 'client'), 'K42')
        self.assertIsNone(case_number('Example LLC', 'client'))

    def test_labeled_identity_fields_hold_source_regions(self):
        lines = ['DRIVER LICENSE', 'LN SAMPLE', 'FN EXAMPLE',
                 'ISS 01/02/2024', 'EXP 01/02/2030']
        rows = [Region(line, 1, i) for i, line in enumerate(lines, 1)]
        kind, evidence = classify_and_extract(rows, 'synthetic.txt')
        self.assertEqual(kind, 'license')
        self.assertEqual(evidence['expiry'], ('2030-01-02', [rows[4]]))
        self.assertEqual(evidence['holder'], ('EXAMPLE SAMPLE', [rows[2], rows[1]]))
        self.assertEqual(classify_and_extract(rows[:1], 'synthetic.txt')[1].keys(), {'kind'})

    def test_image_date_uses_label_and_aligned_region(self):
        rows = [
            Region('DRIVER LICENSE', 1, (0.1, 0.1, 0.3, 0.15)),
            Region('EXP01 / 02 / 2030', 1, (0.2, 0.2, 0.4, 0.24)),
            Region('ISS', 1, (0.7, 0.8, 0.75, 0.82)),
            Region('UNRELATED', 1, (0.3, 0.82, 0.4, 0.84)),
            Region('01/02/2024', 1, (0.7, 0.82, 0.9, 0.84)),
        ]
        _, fields = classify_and_extract(rows, 'synthetic.jpg')
        self.assertEqual(fields['expiry'], ('2030-01-02', [rows[1]]))
        self.assertEqual(fields['issue'], ('2024-01-02', [rows[2], rows[4]]))

    def test_publish_matches_legacy_directory_shape_and_requires_evidence(self):
        with temporary_directory() as temp:
            root = Path(temp)
            folders = root / 'output'
            folders.mkdir()
            docs = []
            for i, lines in enumerate((
                ['INTERNAL REVENUE', 'EIN 00-0000001', 'EXAMPLE LLC'],
                ['ARTICLES OF ORGANIZATION', 'Limited Liability Company Name: EXAMPLE LLC'],
                ['ARTICLES OF ORGANIZATION', 'Limited Liability Company Name: UNRELATED LLC'],
                ['DRIVER LICENSE', 'EXP 01/02/2014'],
            ), 1):
                path = root / f'example{i}.txt'
                path.write_text('\n'.join(lines), encoding='utf-8')
                rows = [Region(line, 1, j) for j, line in enumerate(lines, 1)]
                kind, fields = classify_and_extract(rows, path.name)
                docs.append({'id': f'D{i:03}', 'path': path, 'kind': kind, 'fields': fields,
                             'sha256': hashlib.sha256(path.read_bytes()).hexdigest(), 'error': ''})
            groups = build_groups(docs, date(2026, 11, 25))
            self.assertEqual(list(groups), ['EXAMPLELLC'])
            self.assertIn('expired', docs[3]['blocks'])
            company, members = groups['EXAMPLELLC']
            self.assertEqual(members, docs[:2])
            with self.assertRaises(ValueError):
                write_archive(folders, 'K10', company, members + [docs[3]])
            self.assertEqual(list(folders.iterdir()), [])
            write_archive(folders, 'K10', company, members)
            published = folders / 'K10 EXAMPLE LLC'
            self.assertTrue((published / 'manifest.json').is_file())
            self.assertEqual(len(list((published / 'documents').iterdir())), 2)
            with self.assertRaises(FileExistsError):
                write_archive(folders, 'K10', company, members)

            docs[2]['fields']['ein'] = docs[0]['fields']['ein']
            self.assertEqual(build_groups(docs, date(2026, 11, 25)), {})
