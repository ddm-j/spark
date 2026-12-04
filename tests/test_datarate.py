# -*- coding: utf-8 -*-
"""Data written by a run, its projection, and whether it fits on the disk."""
from __future__ import absolute_import, division, print_function, unicode_literals

import os
import time
import unittest

from tests import helpers

from spark import datarate, jobstate
from spark.datarate import RunData
from spark.tui.qmodel import queue_data

GB = 10 ** 9


def samples(states, geometry=5 * GB, per_state=GB, dt=0.1, wall=600.0):
    """Samples taken right after each d3plot state: (wall, t, bytes)."""
    out = [(0.0, 0.0, 0)]
    written = 0
    for k in range(states):
        written += geometry if k == 0 else per_state
        out.append(((k + 1) * wall, k * dt + 0.001, written))
    return out


class Project(unittest.TestCase):
    def test_measuring_until_a_few_states(self):
        self.assertIsNone(datarate.project([], 1.0).final)
        self.assertIsNone(datarate.project(samples(2), 1.0).final)
        self.assertEqual(datarate.project(samples(2), 1.0).written, 6 * GB)

    def test_slope_leaves_out_the_geometry(self):
        # 11 states over t 0..1: 5 GB geometry + 10 x 1 GB; half way: 6 states
        d = datarate.project(samples(6), 1.0)
        self.assertEqual(d.written, 10 * GB)
        self.assertAlmostEqual(d.final / GB, 15.0, places=1)
        self.assertAlmostEqual(d.per_hour / GB, 6.0, places=1)     # 1 GB per 600 s
        self.assertAlmostEqual(d.to_come / GB, 5.0, places=1)

    def test_no_termination_time_rate_only(self):
        d = datarate.project(samples(6), None)
        self.assertIsNone(d.final)
        self.assertIsNotNone(d.per_hour)

    def test_fit(self):
        self.assertEqual(datarate.fit(None, 10), datarate.MEASURING)
        self.assertEqual(datarate.fit(5, 10), datarate.OK)
        self.assertEqual(datarate.fit(9, 10), datarate.TIGHT_FIT)
        self.assertEqual(datarate.fit(11, 10), datarate.NO_FIT)

    def test_size_text(self):
        self.assertEqual(datarate.size_text(212 * GB), '212 GB')
        self.assertEqual(datarate.size_text(int(1.84 * GB)), '1.8 GB')
        self.assertEqual(datarate.size_text(None), '--')


def entry(status, data=None, outcome=None, restart=False):
    e = {'status': status, 'restart': restart}
    if data is not None:
        e['data'] = data
    if outcome:
        e['outcome'] = outcome
    return e


class QueueData(unittest.TestCase):
    def queue(self, *entries):
        return {'entries': list(entries)}

    def test_measuring_before_anything(self):
        q = self.queue(entry('running'), entry('pending'))
        d = queue_data(q, RunData(3 * GB))
        self.assertIsNone(d.total)
        self.assertEqual(d.written, 3 * GB)

    def test_from_the_current_projection(self):
        q = self.queue(entry('running'), entry('pending'), entry('pending'))
        d = queue_data(q, RunData(40 * GB, 100 * GB))
        self.assertEqual(d.source, ('current', 1))
        self.assertEqual(d.total, 300 * GB)
        self.assertEqual(d.to_come, 60 * GB + 200 * GB)

    def test_from_finished_runs_less_what_cleanups_delete(self):
        q = self.queue(entry('done', 90 * GB, 'normal'), entry('done', 110 * GB, 'normal'),
                       entry('done', 5 * GB, 'error'),              # counted, not typical
                       entry('running'), entry('pending'))
        d = queue_data(q, RunData(10 * GB, 80 * GB), frees=30 * GB)
        self.assertEqual(d.per_run, 100 * GB)
        self.assertEqual(d.source, ('finished', 2))
        self.assertEqual(d.total, 205 * GB + 80 * GB + 100 * GB)
        self.assertEqual(d.to_come, 70 * GB + 100 * GB - 30 * GB)

    def test_current_still_measuring_assumes_a_typical_run(self):
        q = self.queue(entry('done', 100 * GB, 'normal'), entry('running'), entry('pending'))
        d = queue_data(q, RunData(10 * GB))
        self.assertEqual(d.to_come, 90 * GB + 100 * GB)

    def test_between_runs(self):
        q = self.queue(entry('done', 100 * GB, 'normal'), entry('pending'))
        self.assertEqual(queue_data(q, None).to_come, 100 * GB)


class Files(unittest.TestCase):
    def test_output_bytes_counts_files_written_since_the_start(self):
        with helpers.TempDir() as tmp:
            helpers.write(os.path.join(tmp, 'old'), 'x' * 100)
            os.utime(os.path.join(tmp, 'old'), (1000, 1000))
            helpers.write(os.path.join(tmp, 'd3plot'), 'x' * 300)
            os.mkdir(os.path.join(tmp, jobstate.STATE_DIR))
            helpers.write(os.path.join(tmp, jobstate.STATE_DIR, 'big'), 'x' * 999)
            self.assertEqual(datarate.output_bytes(tmp, time.time() - 60), 300)

    def test_samples_belong_to_one_job_and_are_thinned(self):
        with helpers.TempDir() as tmp:
            os.mkdir(os.path.join(tmp, jobstate.STATE_DIR))
            s = None
            for i in range(datarate.MAX_SAMPLES + 5):
                s = datarate.add_sample(tmp, 'j1', (i, i * 0.1, i), s)
            self.assertLessEqual(len(s), datarate.MAX_SAMPLES)
            self.assertEqual(s[0][0], 0)
            self.assertEqual(datarate.read_samples(tmp, 'j1')[-1][0], datarate.MAX_SAMPLES + 4)
            self.assertEqual(datarate.read_samples(tmp, 'other'), [])

    def test_disk_falls_back_to_the_run_filesystem(self):
        with helpers.TempDir() as tmp:
            old = os.environ.get('SPARK_DYNA_HOME')
            os.environ['SPARK_DYNA_HOME'] = tmp
            try:
                helpers.write(os.path.join(tmp, 'spark.ini'), '[data]\ndisk = /no/such\n')
                disk = datarate.Disk(tmp)
                self.assertEqual(disk.path, tmp)
                helpers.write(os.path.join(tmp, 'spark.ini'), '[data]\ndisk = %s\n' % tmp)
                self.assertEqual(datarate.disk_setting(), tmp)
                disk.refresh()
                self.assertGreater(disk.free, 0)
            finally:
                if old is None:
                    os.environ.pop('SPARK_DYNA_HOME', None)
                else:
                    os.environ['SPARK_DYNA_HOME'] = old


if __name__ == '__main__':
    unittest.main()
