# -*- coding: utf-8 -*-
"""Queue view without curses: the queue ETA (docs/RUNLIST.md section 9) and
the layout (section 8.3)."""
from __future__ import absolute_import, division, print_function, unicode_literals

import os
import re
import unittest

from tests import helpers

from spark import jobstate, qstate, sitecfg
from spark.tui import qrender, render
from spark.tui.qapp import complete_path
from spark.tui.qmodel import QueueView, median, queue_eta

SETTINGS = dict(sitecfg.SETTING_DEFAULTS)
NOW = 1800000000.0


class FakeProgress(object):
    def __init__(self, eta):
        self._eta = eta

    def eta(self):
        return self._eta


class FakeCurrent(object):
    """Stands in for the JobView of the current run."""

    def __init__(self, eta=None, elapsed=None, active=True):
        self.progress = FakeProgress(eta)
        self._elapsed = elapsed
        self.active = active

    def elapsed(self, now=None):
        return self._elapsed


def entry(i, status, outcome=None, wall=None, restart=False):
    e = {'id': i, 'path': '/jobs/case%02d' % i, 'status': status, 'restart': restart,
         'infmak': False}
    if outcome:
        e['outcome'] = outcome
    if wall is not None:
        e['wall'] = wall
    return e


def queue(entries, status='running', paused=False, current=None):
    return {'queue_id': 'q1', 'runlist': '/jobs/runlist.dat', 'status': status,
            'paused': paused, 'current': current, 'entries': entries,
            'settings': {'nodes': [5, 6], 'version': '1420s', 'memory': 500,
                         'cleand': True}}


class Eta(unittest.TestCase):
    def test_median(self):
        self.assertIsNone(median([]))
        self.assertEqual(median([3, 1, 2]), 2)
        self.assertEqual(median([4, 1, 2, 3]), 2.5)

    def test_from_finished_runs(self):
        q = queue([entry(1, 'done', 'normal', 3000), entry(2, 'done', 'normal', 3600),
                   entry(3, 'done', 'error', 60),                  # left out
                   entry(4, 'done', 'normal', 100, restart=True),  # left out
                   entry(5, 'running'), entry(6, 'pending'), entry(7, 'pending')],
                  current=5)
        eta = queue_eta(q, FakeCurrent(eta=600, elapsed=2400), NOW)
        self.assertEqual(eta.typical, 3300)
        self.assertEqual(eta.source, ('finished', 2))
        self.assertEqual(eta.left, 2)
        self.assertEqual(eta.seconds, 600 + 2 * 3300)

    def test_from_the_current_run_before_any_finished(self):
        q = queue([entry(1, 'running'), entry(2, 'pending'), entry(3, 'pending')], current=1)
        eta = queue_eta(q, FakeCurrent(eta=1000, elapsed=500), NOW)
        self.assertEqual(eta.source, ('current', 1))
        self.assertEqual(eta.typical, 1500)
        self.assertEqual(eta.seconds, 1000 + 2 * 1500)

    def test_unknown_without_any_measure(self):
        q = queue([entry(1, 'running'), entry(2, 'pending')], current=1)
        eta = queue_eta(q, FakeCurrent(eta=None, elapsed=10), NOW)
        self.assertIsNone(eta.seconds)
        self.assertIsNone(eta.typical)

    def test_current_without_eta_assumes_a_typical_run(self):
        # e.g. waiting for nodes, or no cycle lines yet
        q = queue([entry(1, 'done', 'normal', 1000), entry(2, 'running'),
                   entry(3, 'pending')], current=2)
        eta = queue_eta(q, FakeCurrent(eta=None, elapsed=300), NOW)
        self.assertEqual(eta.seconds, 700 + 1000)
        eta = queue_eta(q, FakeCurrent(eta=None, elapsed=5000), NOW)
        self.assertEqual(eta.seconds, 1000)          # overdue: never negative

    def test_between_runs_and_paused(self):
        q = queue([entry(1, 'done', 'normal', 1000), entry(2, 'pending'),
                   entry(3, 'pending')], paused=True)
        eta = queue_eta(q, None, NOW)
        self.assertTrue(eta.paused)
        self.assertEqual(eta.seconds, 2000)

    def test_finished_queue_has_no_eta(self):
        q = queue([entry(1, 'done', 'normal', 1000)], status='finished')
        self.assertIsNone(queue_eta(q, None, NOW).seconds)


class Layout(unittest.TestCase):
    def setUp(self):
        self.ctx = helpers.TempDir()
        self.tmp = self.ctx.__enter__()
        self.qdir = os.path.join(self.tmp, 'q')
        os.mkdir(self.qdir)

    def tearDown(self):
        self.ctx.__exit__(None, None, None)

    def view(self, q):
        q.setdefault('host', jobstate.short_host())
        q.setdefault('runner_pid', os.getpid())
        q.setdefault('runner_starttime', jobstate.proc_starttime(os.getpid()))
        qstate.write_queue(self.qdir, q)
        v = QueueView(self.qdir, SETTINGS)
        v.refresh()
        return v

    def text(self, v, ui=None, w=110, h=30):
        rows = qrender.screen(v, ui or qrender.QueueUi(), w, h, now=NOW)
        self.assertEqual(len(rows), h)
        for r in rows:
            self.assertEqual(sum(len(t) for t, _ in r), w, r)
        return '\n'.join(render.plain(rows))

    def sample(self, **kw):
        e3 = entry(3, 'failed')
        e3['detail'] = 'dyn.k not found'
        e4 = entry(4, 'done', 'error', 200)
        return queue([entry(1, 'done', 'normal', 3000), entry(2, 'done', 'stopped', 900),
                      e3, e4, entry(5, 'pending'), entry(6, 'pending', restart=True)], **kw)

    def test_table_ok_fail_and_eta(self):
        text = self.text(self.view(self.sample()))
        self.assertIn('spark queue  /jobs/runlist.dat', text)
        self.assertIn('running   4 of 6', text)
        self.assertIn('n005 n006  1420s  500 Mwords  clean', text)
        self.assertIn('2 runs left x ~50m 00s, from 1 finished run', text)
        self.assertIn('~ 1h 40m', text)
        row = {}
        for line in text.splitlines():
            m = re.match(r'^[> ]\s*(\d+)  ', line)
            if m:
                row[m.group(1)] = line
        self.assertTrue(re.search(r'ok\s+\. \.\s+case01\s+normal\s+50m 00s', row['1']),
                        row['1'])
        self.assertIn('stopped (sw1.)', row['2'])
        self.assertIn('FAIL', row['3'])
        self.assertIn('not started: dyn.k not found', row['3'])
        self.assertIn('error termination', row['4'])
        self.assertIn('R .', row['6'])
        self.assertIn('starting the next run...', text)
        self.assertIn('p pause', text)

    def test_data_and_disk(self):
        class FakeDisk(object):
            path, free = '/work', 150 * 10 ** 9
        q = self.sample()
        v = self.view(q)
        v.disk = FakeDisk()
        text = self.text(v)
        self.assertIn('Data       measuring', text)
        self.assertIn('/work  150 GB free', text)
        q['entries'][0]['data'] = 100 * 10 ** 9          # case01 ended normally
        v = self.view(q)
        v.disk = FakeDisk()
        text = self.text(v)
        self.assertIn('~100 GB per run  (1 finished)', text)
        self.assertIn('the queue will not fit: ~200 GB still to come', text)
        rows = qrender.screen(v, qrender.QueueUi(), 110, 30, now=NOW)
        styles = [st for r in rows for t, st in r if 'will not fit' in t]
        self.assertEqual(styles, ['bad'])
        q2 = queue([entry(1, 'done', 'error', 100)], status='running')   # nothing pending
        v2 = self.view(q2)
        v2.disk = FakeDisk()
        self.text(v2)
        FakeDisk.free = 220 * 10 ** 9
        self.assertIn('! tight', self.text(v))
        FakeDisk.free = 900 * 10 ** 9
        text = self.text(v)
        self.assertNotIn('!', text.split('Disk')[1].splitlines()[0])

    def test_failed_queue(self):
        q = self.sample(status='failed')
        q['reason'] = 'n006 unreachable: no answer'
        q['entries'][4].update(status='skipped', detail='queue failed: n006 unreachable')
        text = self.text(self.view(q))
        self.assertIn('FAILED: n006 unreachable', text)
        self.assertIn('skip', text)
        self.assertNotIn('p pause', text)            # nothing to control

    def test_paused_and_lost_runner(self):
        text = self.text(self.view(self.sample(paused=True)))
        self.assertIn('paused   4 of 6', text)
        self.assertIn('no run going', text)
        self.assertIn('p resume', text)
        q = self.sample()
        q['host'] = jobstate.short_host()
        q['runner_pid'] = 999999                     # no such process
        q['runner_starttime'] = 1
        text = self.text(self.view(q))
        self.assertIn('runner lost: spark rl --resume', text)

    def test_selection_scrolls_and_every_size(self):
        q = queue([entry(i, 'pending') for i in range(1, 41)])
        v = self.view(q)
        ui = qrender.QueueUi()
        ui.selected = 39
        text = self.text(v, ui, h=20)
        self.assertIn('> 40', text)
        self.assertNotIn('case01', text)
        for w in (40, 60, 80, 200):
            for h in (10, 16, 40):
                self.text(v, ui, w, h)

    def test_popup_and_prompt(self):
        v = self.view(self.sample())
        ui = qrender.QueueUi()
        ui.prompt = qrender.Prompt('Add directory:', 'add', 'case0')
        text = self.text(v, ui)
        self.assertIn('Add directory: case0_', text)
        self.assertIn('Tab complete', text)


class Completion(unittest.TestCase):
    def test_complete_path(self):
        with helpers.TempDir() as tmp:
            for name in ('case01', 'case02', 'extra'):
                os.mkdir(os.path.join(tmp, name))
            helpers.write(os.path.join(tmp, 'exfile'), '')
            self.assertEqual(complete_path('ex', tmp), 'extra/')
            self.assertEqual(complete_path('ca', tmp), 'case0')
            self.assertEqual(complete_path('zz', tmp), 'zz')
            self.assertEqual(complete_path(tmp + '/ext', '/'), tmp + '/extra/')


if __name__ == '__main__':
    unittest.main()
