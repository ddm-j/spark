# -*- coding: utf-8 -*-
"""TUI model and layout without curses (runs under Python 2.7.5 and 3)."""
from __future__ import absolute_import, division, print_function, unicode_literals

import os
import shutil
import time
import unittest

from tests import helpers

from spark import jobstate
from spark.tui import app, render
from spark.tui.model import JobView

ART = os.path.join(helpers.HERE, 'artifacts', 'r14_2')
SETTINGS = {'lost_after': 60}


class ViewCase(unittest.TestCase):
    def setUp(self):
        self.ctx = helpers.TempDir()
        self.dir = self.ctx.__enter__()
        os.mkdir(os.path.join(self.dir, '.spark'))

    def tearDown(self):
        self.ctx.__exit__(None, None, None)

    def write_state(self, **changes):
        state = {'job_id': 'J1', 'status': jobstate.RUNNING, 'host': jobstate.short_host(),
                 'supervisor_pid': os.getpid(),
                 'supervisor_starttime': jobstate.proc_starttime(os.getpid()),
                 'started_at': time.time() - 3600, 'heartbeat': time.time(),
                 'config': {'nodes': [5, 6], 'version': 'R14', 'memory': 500}}
        state.update(changes)
        jobstate.write_state(self.dir, state)

    def log(self, name='stdout_sw1_stop.log', lines=None, append=False):
        with open(os.path.join(ART, name), 'rb') as fh:
            data = fh.read()
        if lines is not None:
            data = b'\n'.join(data.split(b'\n')[:lines]) + b'\n'
        with open(os.path.join(self.dir, 'spark.log'), 'ab' if append else 'wb') as fh:
            fh.write(data)

    def view(self):
        v = JobView(self.dir, SETTINGS)
        v.refresh()
        return v

    def text(self, v, ui=None, w=100, h=34):
        rows = render.screen(v, ui or render.UiState(), w, h)
        self.assertEqual(len(rows), h)
        for r in rows:
            self.assertEqual(sum(len(t) for t, _ in r), w, r)
        return '\n'.join(render.plain(rows))


class Model(ViewCase):
    def test_reads_log_incrementally(self):
        self.write_state()
        self.log(lines=300)
        v = self.view()
        self.assertEqual(v.total_lines, 300)
        first_cycle = v.progress.cycle
        with open(os.path.join(ART, 'stdout_sw1_stop.log'), 'rb') as fh:
            rest = b'\n'.join(fh.read().split(b'\n')[300:1000]) + b'\n'
        with open(os.path.join(self.dir, 'spark.log'), 'ab') as fh:
            fh.write(rest)
        self.assertTrue(v.refresh())
        self.assertEqual(v.total_lines, 1000)
        self.assertGreater(v.progress.cycle, first_cycle)
        self.assertFalse(v.refresh())               # nothing new

    def test_partial_line_and_prompt(self):
        self.write_state()
        with open(os.path.join(self.dir, 'spark.log'), 'wb') as fh:
            fh.write(b'[mpiexec@head] Sending Ctrl-C to processes as requested\n'
                     b' .enter sense switch:')
        v = self.view()
        self.assertEqual(v.pending_line(), ' .enter sense switch:')
        text, style = render.describe_state(v, time.time())
        self.assertIn('sense-switch prompt', text)

    def test_new_job_resets(self):
        self.write_state()
        self.log(lines=600)
        v = self.view()
        self.assertTrue(v.progress.cycle)
        self.write_state(job_id='J2')
        with open(os.path.join(self.dir, 'spark.log'), 'wb') as fh:
            fh.write(b' started again\n')
        v.refresh()
        self.assertEqual(v.job_id, 'J2')
        self.assertEqual(v.total_lines, 1)
        self.assertIsNone(v.progress.cycle)

    def test_status_out_estimate(self):
        self.write_state()
        self.log(lines=300)
        v = self.view()
        self.assertEqual(v.dyna_estimate()[1], 'at start')
        shutil.copy(os.path.join(ART, 'status.out'), self.dir)
        v.refresh()
        seconds, source = v.dyna_estimate()
        self.assertEqual(seconds, 90858)
        self.assertTrue(source.startswith('status.out'))

    def test_old_status_out_ignored(self):
        shutil.copy(os.path.join(ART, 'status.out'), self.dir)
        old = time.time() - 7200
        os.utime(os.path.join(self.dir, 'status.out'), (old, old))
        self.write_state()
        v = self.view()
        self.assertIsNone(v.status_out)

    def test_term_time_from_d3hsp_when_stdout_lacks_it(self):
        self.write_state()
        with open(os.path.join(self.dir, 'spark.log'), 'wb') as fh:
            fh.write(b'       1 t 0.0000E+00 dt 1.18E-07 write d3plot file            '
                     b'12/02/26 14:53:29\n')
        with open(os.path.join(self.dir, 'd3hsp'), 'wb') as fh:
            fh.write(b'    termination time...............................    0.6500E-01\n'
                     b'    termination time for dynamic relaxation........    0.0000E+00\n')
        v = self.view()
        self.assertAlmostEqual(v.progress.term_time, 0.065)
        self.assertEqual(v.term_source, 'd3hsp')

    def test_missing_files(self):
        v = JobView(os.path.join(self.dir, 'nope'), SETTINGS)
        self.assertFalse(v.refresh())
        self.assertIn('no job state', self.text(v))


class Layout(ViewCase):
    def test_progress_tab(self):
        self.write_state()
        jobstate.write_json(jobstate.path(self.dir, 'job.json'),
                            {'job_id': 'J1', 'version_label': 'R14.2 single'})
        self.log(lines=1000)
        text = self.text(self.view())
        self.assertIn('Version   R14.2 single (R14)  R14.2-53', text)
        for s in ('spark  J1', 'State     running', 'n005,n006  (64 ranks)',
                  'R14.2-53-g05f4004db4  Single precision (I4R4)',
                  'of 6.500E-02', 'Cycle     5,494', 'ETA', 'left',
                  '40487 (SOL+487) x', '+ = LS-DYNA stopped printing',
                  's stop (sw1.)', 'K kill'):
            self.assertIn(s, text)
        self.assertNotIn('runlist', text)

    def test_data_rows(self):
        from spark import datarate
        GB = 10 ** 9
        self.write_state()
        self.log(lines=1000)
        v = self.view()
        self.assertIn('Data      0 B so far   measuring the rate...', self.text(v))
        t_end = v.progress.term_time
        datarate.add_sample(self.dir, 'J1', (0, 0.0, 0))
        for k in range(6):          # 5 GB geometry, then 1 GB per tenth of the run
            datarate.add_sample(self.dir, 'J1', ((k + 1) * 600.0, k * t_end / 10 + 1e-9,
                                                 (5 + k) * GB))
        v.data_at = 0
        v.refresh()
        v.disk.free = 4 * GB
        text = self.text(v)
        self.assertIn('10.0 GB so far, ~6.0 GB/h   ->  ~15.0 GB at the end', text)
        self.assertIn('! the run will not fit: ~5.0 GB still to come', text)
        v.disk.free = 500 * GB
        self.assertIn('~5.0 GB still to come', self.text(v))
        self.write_state(status=jobstate.FINISHED, outcome=jobstate.NORMAL,
                         finished_at=time.time(), data_bytes=15 * GB)
        v.refresh()
        self.assertIn('Data      15.0 GB written', self.text(v))

    def test_runlist_position_in_header(self):
        self.write_state()
        jobstate.write_json(jobstate.path(self.dir, 'job.json'),
                            {'job_id': 'J1', 'version_label': 'R14.2 single',
                             'queue': {'queue_id': 'q1', 'number': 4, 'total': 30}})
        self.log(lines=100)
        self.assertIn('spark  J1  runlist 4/30', self.text(self.view(), w=100))
        self.assertNotIn('runlist', self.text(self.view(), w=80))

    def test_every_size(self):
        self.write_state()
        self.log()
        v = self.view()
        for w, h in ((50, 12), (80, 24), (132, 50), (49, 30), (200, 11), (20, 5)):
            for tab in render.TABS:
                ui = render.UiState()
                ui.tab = tab
                self.text(v, ui, w, h)
        self.assertIn('terminal too small', self.text(v, None, 40, 10))

    def test_finished_job(self):
        self.write_state(status=jobstate.FINISHED, outcome=jobstate.STOPPED,
                         detail='exit code 0', finished_at=time.time(),
                         license=['ran kill_by_pid', 'lstc_qkill 81492@n005.cae.local'])
        self.log()
        v = self.view()
        text = self.text(v)
        self.assertIn('finished: stopped (exit code 0)', text)
        self.assertIn('lstc_qkill 81492@n005.cae.local', text)
        self.assertNotIn('K kill', text)
        self.assertNotIn('ETA', text)                # nothing left to estimate
        self.assertEqual(app.stop_popup(v).title, 'Job already finished')
        self.assertIsNone(app.kill_popup(v).action)

    def test_waiting_and_cancel(self):
        self.write_state(status=jobstate.WAITING, waiting_on=['n006: busy (ls-dyna_mpp_s_R)'])
        v = self.view()
        text = self.text(v)
        self.assertIn('waiting for nodes: n006: busy', text)
        self.assertIn('s cancel', text)
        self.assertEqual(app.stop_popup(v).action, 'cancel')

    def test_lost_supervisor(self):
        self.write_state(supervisor_pid=999999999)
        v = self.view()
        self.assertIn('supervisor is gone', self.text(v))
        self.assertIsNone(app.stop_popup(v).action)
        self.assertEqual(app.kill_popup(v).action, 'kill')
        self.assertIn('spark kills mpirun itself', '\n'.join(app.kill_popup(v).lines))

    def test_popups_overlay(self):
        self.write_state()
        self.log(lines=500)
        v = self.view()
        ui = render.UiState()
        ui.popup = app.stop_popup(v)
        text = self.text(v, ui)
        self.assertIn('Stop the job gracefully?', text)
        self.assertIn('y = stop     any other key = keep running', text)
        ui.popup = app.kill_popup(v)
        text = self.text(v, ui, 60, 20)
        self.assertIn('Force kill the job?', text)
        self.assertIn('Ctrl-C twice', text)

    def test_output_scroll(self):
        self.write_state()
        self.log()
        v = self.view()
        ui = render.UiState()
        ui.tab = render.OUTPUT
        self.assertIn('following', self.text(v, ui))
        ui.scroll = 10 ** 9
        text = self.text(v, ui)
        self.assertIn('lines 1-30 of', text)
        self.assertIn('License option', text)

    def test_helpers(self):
        self.assertEqual(render.duration(None), '--')
        self.assertEqual(render.duration(42), '42s')
        self.assertEqual(render.duration(3725), '1h 02m')
        self.assertEqual(render.duration(90858), '1d 1h')
        self.assertEqual(render.bar(0.5, 12), '[#####-----]')
        self.assertEqual(render.sparkline([1, 1, 1], 5), '===')
        self.assertEqual(len(render.sparkline(range(100), 20)), 20)
        self.assertEqual(render.ascii_text('a\tb\xe9'), 'a    b?')


if __name__ == '__main__':
    unittest.main()
