# -*- coding: utf-8 -*-
"""Config form model and layout without curses (runs under Python 2.7.5 and 3)."""
from __future__ import absolute_import, division, print_function, unicode_literals

import os
import unittest

from tests import helpers

from spark import cfg, cluster, defaults, registry, sitecfg
from spark.tui import form, render

FREE, BUSY, DEAD = cluster.FREE, cluster.BUSY, cluster.UNREACHABLE


class FormCase(unittest.TestCase):
    def setUp(self):
        self.ctx = helpers.TempDir()
        self.dir = self.ctx.__enter__()
        helpers.write(os.path.join(self.dir, 'dyn.k'), '')
        self.reg = registry.load()
        self.template, _ = defaults.check_default(self.reg)

    def tearDown(self):
        self.ctx.__exit__(None, None, None)

    def touch(self, *names):
        for name in names:
            helpers.write(os.path.join(self.dir, name), '')

    def form(self, statuses=None):
        conf, note = form.initial_config(self.dir, self.reg, self.template)
        f = form.Form(self.dir, self.reg, self.template, conf, note)
        f.statuses = dict((n, cluster.NodeStatus(n, st, 'no route to host',
                                                 ['ls-dyna_mpp_s_R (pid 4242)']))
                          for n, st in (statuses or {}).items())
        f.checked_at = 1.0
        return f

    def keys(self, f, *keys):
        for k in keys:
            f.key(k)

    def go(self, f, row):
        f.focus = f.rows.index(row)

    def text(self, f, w=80, h=24):
        rows = form.screen(f, w, h)
        self.assertEqual(len(rows), h)
        for r in rows:
            self.assertEqual(sum(len(t) for t, _ in r), w, r)
        return '\n'.join(render.plain(rows))


class Model(FormCase):
    def test_starts_from_the_default_without_runjob_cfg(self):
        f = self.form()
        self.assertEqual(f.config(), cfg.load_layered(self.template, self.reg)[0])
        self.assertIn('starting from the default', f.message[0])
        self.assertFalse(f.dirty())

    def test_starts_from_runjob_cfg(self):
        helpers.write(os.path.join(self.dir, 'runjob.cfg'),
                      helpers.example_cfg().replace('nodes: 5 6', 'nodes: 9 10'))
        f = self.form()
        self.assertEqual(f.config().nodes, [9, 10])
        self.assertIsNone(f.message)

    def test_shows_what_rj_reads_when_spark_cannot(self):
        # spark refuses duplicates; rj takes the last one
        helpers.write(os.path.join(self.dir, 'runjob.cfg'),
                      helpers.example_cfg() + 'memory: 777\n')
        f = self.form()
        self.assertEqual(f.config().memory, 777)
        self.assertIn('as rj reads it', f.message[0])

    def test_toggles_and_memory(self):
        f = self.form()
        self.go(f, 7)
        self.keys(f, 'space')
        self.assertIn(7, f.nodes)
        self.go(f, form.MEMORY)
        self.keys(f, 'backspace', 'backspace', 'backspace', '0', '1', '2', 'x')
        self.assertEqual(f.memory(), 12)
        self.keys(f, 'backspace', 'backspace')
        self.assertIsNone(f.memory())
        self.assertIsNone(f.config())
        self.keys(f, 'enter')
        self.assertIsNone(f.result)
        self.assertIn('memory must be', f.message[0])
        self.keys(f, '9')
        self.go(f, form.CLEAND)
        self.keys(f, 'space')
        self.assertFalse(f.cleand)
        self.assertTrue(f.dirty())

    def test_version_cycle_and_list(self):
        f = self.form()
        keys = self.reg.keys()
        start = keys.index(f.version)
        self.go(f, form.VERSION)
        self.keys(f, 'right')
        self.assertEqual(f.version, keys[(start + 1) % len(keys)])
        self.keys(f, 'space')
        self.assertIsInstance(f.popup, form.VersionList)
        self.assertIn('LS-DYNA version', self.text(f))
        self.keys(f, 'down', 'down', 'enter')
        self.assertEqual(f.version, keys[(start + 3) % len(keys)])
        self.assertIsNone(f.popup)
        self.keys(f, 'space', 'down', 'esc')
        self.assertEqual(f.version, keys[(start + 3) % len(keys)])

    def test_restart_needs_a_dump(self):
        f = self.form()
        self.go(f, form.RESTART)
        self.keys(f, 'space')
        self.assertFalse(f.restart)
        self.assertIn('no d3dump01', f.message[0])
        self.touch('d3dump01')
        f = self.form()
        self.go(f, form.RESTART)
        self.keys(f, 'space')
        self.assertTrue(f.restart)
        self.assertIn('skipped: a restart keeps the old results', self.text(f))

    def test_infmak_file_is_needed_to_run_not_to_save(self):
        f = self.form({5: FREE, 6: FREE})
        self.go(f, form.INFMAK)
        self.keys(f, 'space', 'enter')
        self.assertIsNone(f.result)
        self.assertIn('infmak needs the file', f.message[0])
        self.keys(f, 'w')
        self.assertEqual(f.result, 'save')

    def test_unreachable_refused_busy_confirmed(self):
        f = self.form({5: FREE, 6: DEAD})
        self.keys(f, 'enter')
        self.assertIsNone(f.result)
        self.assertIn('n006 is unreachable', f.message[0])
        f = self.form({5: FREE, 6: BUSY})
        self.keys(f, 'enter')
        self.assertEqual(f.popup.title, 'Busy node selected')
        self.assertIn('n006 busy: ls-dyna_mpp_s_R (pid 4242)', self.text(f))
        self.keys(f, 'n')
        self.assertIsNone(f.result)
        self.keys(f, 'enter', 'y')
        self.assertEqual(f.result, 'run')

    def test_no_nodes(self):
        f = self.form()
        for n in list(f.nodes):
            self.go(f, n)
            self.keys(f, 'space')
        self.keys(f, 'w')
        self.assertIn('select at least one node', f.message[0])
        self.assertIn('no nodes selected', self.text(f))

    def test_quit_asks_only_when_changed(self):
        f = self.form()
        self.keys(f, 'q')
        self.assertEqual(f.result, 'quit')
        f = self.form()
        self.go(f, 12)
        self.keys(f, 'space', 'q')
        self.assertEqual(f.popup.title, 'Quit without saving?')
        self.keys(f, 'x')
        self.assertIsNone(f.result)
        self.keys(f, 'q', 'y')
        self.assertEqual(f.result, 'quit')


class Layout(FormCase):
    def test_screen(self):
        self.touch('d3plot', 'd3plot01', 'messag', 'glstat')
        f = self.form({5: FREE, 6: BUSY, 7: DEAD})
        text = self.text(f)
        line = f.command_line()[0]
        for s in ('spark run  ' + self.dir, '[x] n005  free',
                  '[x] n006  busy: ls-dyna_mpp_s_R (pid 4242)',
                  '[ ] n007  unreachable: no route to host', '2 nodes, 64 ranks',
                  'deletes 4: d3plot d3plot01 glstat messag',
                  'Enter save and run', line.split(' ')[0], '-hosts n005,n006'):
            self.assertIn(s, text)
        version = self.reg.get(f.version)
        self.assertIn('%s Mwords' % f.memory_text, text)
        gb = form.gigabytes(f.memory(), version)
        self.assertIn('= %s GB per rank' % form._gb(gb), text)

    def test_memory_sizes(self):
        single = [v for v in self.reg if v.precision == 'single'][0]
        double = [v for v in self.reg if v.precision == 'double'][0]
        self.assertAlmostEqual(form.gigabytes(500, single), 2.0)
        self.assertAlmostEqual(form.gigabytes(500, double, sitecfg.PPN), 128.0)

    def test_every_size(self):
        self.touch(*['d3plot%02d' % i for i in range(1, 60)])
        f = self.form({5: FREE})
        for w, h in ((60, 18), (80, 24), (132, 50), (59, 30), (200, 17), (20, 5)):
            self.text(f, w, h)
            f.popup = form.VersionList(self.reg, f.version)
            self.text(f, w, h)
            f.popup = None
        self.assertIn('terminal too small', self.text(f, 59, 30))
        small = self.text(f, 60, 18)
        for n in sitecfg.NODES:
            self.assertIn(sitecfg.hostname(n), small)        # never dropped
        self.assertIn('Clean', small)
        self.assertIn('Command', small)

    def test_wrap(self):
        self.assertEqual(form.wrap('aa bb cc', 5), ['aa bb', 'cc'])
        self.assertEqual(form.wrap('abcdefgh x', 3), ['abc', 'def', 'gh', 'x'])
        self.assertEqual(form.wrap('', 5), [''])


if __name__ == '__main__':
    unittest.main()
