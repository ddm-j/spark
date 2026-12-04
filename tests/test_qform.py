# -*- coding: utf-8 -*-
"""The queue form (docs/RUNLIST.md section 8.2) without curses."""
from __future__ import absolute_import, division, print_function, unicode_literals

import os
import shutil
import unittest

from tests import helpers

from spark import cluster, registry, sitecfg
from spark.tui import qform, render

SETTINGS = {'nodes': [5, 6], 'version': '1420s', 'memory': 500, 'cleand': True}


class FormCase(unittest.TestCase):
    def setUp(self):
        self.ctx = helpers.TempDir()
        self.tmp = self.ctx.__enter__()
        self.old_env = dict(os.environ)
        self.home = os.path.join(self.tmp, 'home')
        os.mkdir(self.home)
        site = os.path.join(self.tmp, 'site')
        os.mkdir(site)
        for name in ('versions.ini', 'defaults.cfg'):
            shutil.copy(os.path.join(helpers.REPO, 'site', name), site)
        os.environ['HOME'] = self.home
        os.environ['SPARK_DYNA_HOME'] = site
        self.reg = registry.load()
        self.jobs = os.path.join(self.tmp, 'jobs')
        os.mkdir(self.jobs)
        self.dirs = []
        for i in range(1, 5):
            d = os.path.join(self.jobs, 'case%02d' % i)
            os.mkdir(d)
            helpers.write(os.path.join(d, 'dyn.k'), '')
            self.dirs.append(d)
        self.runlist = os.path.join(self.jobs, 'runlist.dat')

    def tearDown(self):
        os.environ.clear()
        os.environ.update(self.old_env)
        self.ctx.__exit__(None, None, None)

    def form(self, mode='start', entries=None):
        entries = entries or [(d, False, False) for d in self.dirs]
        f = qform.QueueForm(self.runlist, self.reg, SETTINGS, entries, mode)
        f.statuses = dict((n, cluster.NodeStatus(n, cluster.FREE)) for n in sitecfg.NODES)
        f.checked_at = 1.0
        return f

    def keys(self, f, *keys):
        for k in keys:
            f.key(k)

    def to_run(self, f, i):
        f.focus = len(sitecfg.NODES) + len(qform.SETTING_ROWS) + i

    def text(self, f, w=110, h=30):
        rows = qform.screen(f, w, h)
        self.assertEqual(len(rows), h)
        for r in rows:
            self.assertEqual(sum(len(t) for t, _ in r), w, r)
        return '\n'.join(render.plain(rows))


class Model(FormCase):
    def test_start_with_nothing_to_confirm(self):
        f = self.form()
        f.key('enter')
        self.assertEqual(f.result, 'start')
        self.assertEqual(f.settings(), SETTINGS)

    def test_summary_differ_and_results(self):
        cfg_text = helpers.example_cfg().replace('memory: 500', 'memory: 800')
        helpers.write(os.path.join(self.dirs[1], 'runjob.cfg'), cfg_text)
        helpers.write(os.path.join(self.dirs[2], 'd3plot'), '')
        helpers.write(os.path.join(self.dirs[2], 'd3plot01'), '')
        f = self.form()
        s = f.summary()
        self.assertEqual((s['runs'], s['no_cfg'], s['n_differ'], s['differ']),
                         (4, 3, 1, ['memory']))
        self.assertEqual(s['results'], [2])
        text = self.text(f)
        self.assertIn('4 runs, 3 without runjob.cfg, 1 differ (memory)', text)
        self.assertIn('1 run has d3plot results that will be deleted', text)
        self.assertIn('runjob.cfg differs: memory 800', text)
        self.assertIn('cleanup deletes 2 d3plot files', text)
        # Enter: the results popup; y starts
        f.key('enter')
        self.assertIsNotNone(f.popup)
        self.assertIn('Delete existing results?', f.popup.title)
        self.assertIn('#3', ' '.join(f.popup.lines))
        f.key('n')
        self.assertIsNone(f.result)
        f.key('enter')
        f.key('y')
        self.assertEqual(f.result, 'start')

    def test_clean_off_or_restart_keeps_results(self):
        helpers.write(os.path.join(self.dirs[2], 'd3plot'), '')
        helpers.write(os.path.join(self.dirs[2], 'd3dump01'), '')
        f = self.form()
        self.to_run(f, 2)
        f.key('r')
        self.assertEqual(f.entries[2], [self.dirs[2], True, False])
        self.assertEqual(f.summary()['results'], [])
        f.key('r')
        f.focus = len(sitecfg.NODES) + 2          # Clean
        f.key('space')
        self.assertFalse(f.cleand)
        self.assertEqual(f.summary()['results'], [])
        f.key('enter')
        self.assertEqual(f.result, 'start')

    def test_flags_need_their_files(self):
        f = self.form()
        self.to_run(f, 0)
        self.keys(f, 'r', 'i')
        self.assertEqual(f.entries[0], [self.dirs[0], False, False])
        self.assertIn('no infmak', f.message[0])
        helpers.write(os.path.join(self.dirs[0], 'infmak'), '')
        f.key('i')
        self.assertEqual(f.entries[0], [self.dirs[0], False, True])
        self.assertIn('. I', self.text(f))

    def test_bad_run_blocks_start_until_removed(self):
        os.remove(os.path.join(self.dirs[3], 'dyn.k'))
        f = self.form()
        self.assertIn('! dyn.k not found', self.text(f))
        f.key('enter')
        self.assertIsNone(f.result)
        self.assertIn('1 run cannot start (#4): fix it or remove it (x)', f.message[0])
        self.to_run(f, 3)
        f.key('x')
        self.assertEqual(len(f.entries), 3)
        f.key('enter')
        self.assertEqual(f.result, 'start')

    def test_reorder_add_and_load(self):
        extra = os.path.join(self.jobs, 'extra')
        os.mkdir(extra)
        helpers.write(os.path.join(extra, 'dyn.k'), '')
        helpers.write(os.path.join(self.dirs[1], 'runjob.cfg'),
                      helpers.example_cfg().replace('memory: 500', 'memory: 800'))
        f = self.form()
        self.to_run(f, 3)
        self.keys(f, 'u', 'u')
        self.assertEqual([os.path.basename(e[0]) for e in f.entries],
                         ['case01', 'case04', 'case02', 'case03'])
        self.assertEqual(f.focused_run(), 1)
        self.keys(f, 'a', 'e', 'x', 't', 'tab', 'enter')
        self.assertEqual(os.path.basename(f.entries[2][0]), 'extra')
        self.assertIn('added #3', f.message[0])
        self.keys(f, 'a', 'c', 'a', 's', 'e', '0', '1', 'enter')
        self.assertIn('already in the list', f.message[0])
        self.keys(f, 'a', 'n', 'o', 'p', 'e', 'enter')
        self.assertIn('no such directory', f.message[0])
        self.to_run(f, 3)                     # case02
        f.key('l')
        self.assertEqual(f.settings()['memory'], 800)
        self.assertIn('loaded from #4', f.message[0])
        self.to_run(f, 0)
        f.key('l')
        self.assertIn('no runjob.cfg to load', f.message[0])

    def test_unreachable_refused_busy_confirmed(self):
        f = self.form()
        f.statuses[6] = cluster.NodeStatus(6, cluster.UNREACHABLE, 'no route')
        f.key('enter')
        self.assertIn('n006 is unreachable', f.message[0])
        f.statuses[6] = cluster.NodeStatus(6, cluster.BUSY, procs=['ls-dyna (pid 1)'])
        f.key('enter')
        self.assertIn('Busy node selected', f.popup.title)
        f.key('y')
        self.assertEqual(f.result, 'start')

    def test_nodes_memory_version(self):
        f = self.form()
        self.keys(f, 'right', 'space')            # n006 off
        self.assertEqual(f.settings()['nodes'], [5])
        self.keys(f, 'right', 'space')            # n007 on
        self.assertEqual(f.settings()['nodes'], [5, 7])
        f.focus = len(sitecfg.NODES) + 1          # Memory
        self.keys(f, 'backspace', 'backspace', 'backspace', '7', '0', '0')
        self.assertEqual(f.settings()['memory'], 700)
        f.focus = len(sitecfg.NODES)              # Version
        f.key('right')
        keys = self.reg.keys()
        self.assertEqual(f.settings()['version'], keys[keys.index('1420s') + 1])

    def test_quit_asks_only_when_changed(self):
        f = self.form()
        f.key('q')
        self.assertEqual(f.result, 'quit')
        f = self.form()
        self.to_run(f, 0)
        self.keys(f, 'x', 'q')
        self.assertIn('Leave without starting?', f.popup.title)
        f.key('y')
        self.assertEqual(f.result, 'quit')

    def test_edit_mode(self):
        f = self.form('edit')
        self.to_run(f, 0)
        self.keys(f, 'x')
        self.assertEqual(len(f.entries), 4)
        self.assertIn('from the queue view', f.message[0])
        f.focus = len(sitecfg.NODES) + 1
        self.keys(f, 'backspace', '9')
        f.key('enter')
        self.assertEqual(f.result, 'save')
        self.assertEqual(f.settings()['memory'], 509)
        self.assertIn('queue settings', self.text(f))


class Layout(FormCase):
    def test_every_size(self):
        f = self.form()
        for w in (40, 70, 110, 200):
            for h in (10, 20, 50):
                self.text(f, w, h)
        f.popup = qform.VersionList(self.reg, '1420s')
        self.text(f)

    def test_long_list_scrolls_to_the_focus(self):
        entries = []
        for i in range(40):
            d = os.path.join(self.jobs, 'many%02d' % i)
            os.mkdir(d)
            entries.append((d, False, False))
        f = self.form(entries=entries)
        self.to_run(f, 39)
        text = self.text(f, h=24)
        self.assertIn('many39', text)
        self.assertNotIn('many00', text)


if __name__ == '__main__':
    unittest.main()
