# -*- coding: utf-8 -*-
"""Compat mode must reproduce runjob v2.08 exactly (tests/golden/*)."""
from __future__ import absolute_import, division, print_function, unicode_literals

import os
import unittest

from tests import helpers, quirk_cases

from spark import cfg, cleanup, command, registry
from spark.errors import LegacyCrash, LegacyStop, LegacyUndefined


def legacy_outcome(text, reg, path=helpers.GOLDEN_RUN_DIR):
    """(kind, detail) in the same terms as the golden files."""
    try:
        lc = cfg.parse_legacy(text)
    except LegacyStop as exc:
        return 'STOP', exc.message
    except LegacyCrash as exc:
        return 'CRASH', exc.message
    except LegacyUndefined as exc:
        return 'UNDEFINED', exc.message
    return 'APPFILE', command.build_legacy_line(lc, reg.get(lc.version), path)


class GoldenCommands(unittest.TestCase):
    def setUp(self):
        self.reg = registry.load(os.path.join(helpers.REPO, 'site', 'versions.ini'))

    def test_every_version_key(self):
        rows, _ = helpers.read_golden('runjob_golden_commands.txt')
        self.assertEqual(len(rows), 39)
        example = helpers.example_cfg()
        for key, expected in rows:
            text = example.replace('version: 1420s', 'version: %s' % key)
            kind, line = legacy_outcome(text, self.reg)
            self.assertEqual(kind, 'APPFILE', key)
            self.assertEqual(line, expected, key)

    def test_registry_has_exactly_the_legacy_keys(self):
        self.assertEqual(sorted(self.reg.keys()), sorted(cfg.LEGACY_VERSION_KEYS))

    def test_quirk_cases(self):
        rows, _ = helpers.read_golden('quirks_expected.txt')
        expected = dict((r[0], (r[1], r[2])) for r in rows)
        cases = quirk_cases.cases()
        self.assertEqual(sorted(expected), sorted(name for name, _ in cases))
        for name, text in cases:
            want_kind, want_detail = expected[name]
            kind, detail = legacy_outcome(text, self.reg)
            self.assertEqual(kind, want_kind, '%s: %s' % (name, detail))
            if kind in ('APPFILE', 'STOP'):
                self.assertEqual(detail, want_detail, name)


class GoldenCleanup(unittest.TestCase):
    def test_legacy_cleanup_matches_runjob(self):
        rows, header = helpers.read_golden('clean_expected.txt')
        dirs = [h for h in header if h.startswith('Directories: ')][0].split()[1:]
        with helpers.TempDir() as tmp:
            for name, _ in rows:
                if name in dirs:
                    os.mkdir(os.path.join(tmp, name))
                else:
                    helpers.write(os.path.join(tmp, name), '')
            targets = cleanup.legacy_targets(tmp)
            self.assertEqual(sorted(targets),
                             sorted(name for name, what in rows if what == 'deleted'))
            self.assertEqual(cleanup.remove(tmp, targets), [])
            self.assertEqual(sorted(os.listdir(tmp)),
                             sorted(name for name, what in rows if what == 'kept'))


if __name__ == '__main__':
    unittest.main()
