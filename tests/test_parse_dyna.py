# -*- coding: utf-8 -*-
"""parse_dyna against the real R14.2 captures in tests/artifacts/r14_2."""
from __future__ import absolute_import, division, print_function, unicode_literals

import os
import random
import unittest

from tests import helpers
from spark import parse_dyna as pd

ART = os.path.join(helpers.HERE, 'artifacts', 'r14_2')


def progress(name):
    p = pd.Progress()
    with open(os.path.join(ART, name), 'rb') as fh:
        for raw in fh:
            p.feed(raw.decode('latin-1'))
    return p


class RealLogs(unittest.TestCase):
    def test_sw1_stop(self):
        p = progress('stdout_sw1_stop.log')
        self.assertEqual(p.banner['Version'], 'mpp s R14')
        self.assertEqual(p.banner['Revision'], 'R14.2-53-g05f4004db4')
        self.assertEqual(p.banner['Precision'], 'Single precision (I4R4)')
        self.assertEqual(p.procs, 64)
        self.assertEqual(p.started, '12/02/2026 14:44:46')
        self.assertAlmostEqual(p.term_time, 0.065)
        self.assertEqual((p.cycle, p.event, p.stamp),
                         (16501, 'write d3plot file', '12/02/26 14:52:03'))
        self.assertAlmostEqual(p.t, 1.9536e-3)
        self.assertAlmostEqual(p.dt, 1.18e-7)
        self.assertAlmostEqual(p.fraction(), 1.9536e-3 / 0.065)
        self.assertEqual((p.d3plots, p.dumps), (5, 1))
        self.assertEqual(p.estimates['clock_left'], 129683)
        self.assertEqual(p.warnings['40487 (SOL+487)'], 246)
        self.assertEqual(p.warnings['50134 (MPP+134)'], 1)
        self.assertEqual(p.capped, set(['40487 (SOL+487)']))
        self.assertEqual(p.ending, pd.ENDED_STOP)
        self.assertEqual(p.sense_switch, 'sw1.')
        # measured rate: 1.9536E-03 of problem time from 14:44:xx to 14:52:03
        self.assertTrue(4e-6 < p.rate() < 6e-6, p.rate())
        self.assertTrue(3 * 3600 < p.eta() < 4 * 3600, p.eta())

    def test_ctrl_c(self):
        p = progress('stdout_ctrlc_end.log')
        self.assertEqual(p.ctrl_c, 1)
        self.assertTrue(p.at_prompt)
        self.assertEqual(p.ending, pd.ABORTED)
        texts = [e[1] for e in p.events]
        self.assertIn('Ctrl-C caught... cleaning up processes', texts)

    def test_termination_event_is_readable(self):
        p = progress('d3hsp.tail')
        self.assertEqual(list(p.events)[-1][1], 'Normal termination')
        self.assertIsNone(p.rate())                 # only cycle 1 so far
        self.assertIsNone(p.eta())

    def test_ctrl_c_truncated_by_tee(self):
        p = progress('stdout_ctrlc.log')
        self.assertEqual(p.ending, pd.RUNNING)
        self.assertEqual(p.cycle, 1)

    def test_d3hsp_tail_normal(self):
        p = progress('d3hsp.tail')
        self.assertEqual(p.ending, pd.ENDED_NORMAL)

    def test_status_out(self):
        with open(os.path.join(ART, 'status.out')) as fh:
            est = pd.parse_estimates(fh.read())
        self.assertEqual(est, {'cpu_total': 35920, 'cpu_left': 35878,
                               'clock_total': 90918, 'clock_left': 90858})

    def test_d3hsp_termination_time(self):
        with helpers.TempDir() as tmp:
            path = os.path.join(tmp, 'd3hsp')
            with open(os.path.join(ART, 'd3hsp.excerpt'), 'rb') as src:
                data = src.read()
            # the excerpt's grep prefixes ("1169:") are stripped, as in a real d3hsp
            lines = [l.split(b':', 1)[1] if l[:4].isdigit() and b':' in l[:6] else l
                     for l in data.split(b'\n')]
            with open(path, 'wb') as fh:
                fh.write(b'\n'.join(lines))
            self.assertAlmostEqual(pd.d3hsp_termination_time(path), 0.065)
        self.assertIsNone(pd.d3hsp_termination_time('/nonexistent/d3hsp'))


class Robustness(unittest.TestCase):
    def test_fortran_numbers(self):
        self.assertAlmostEqual(pd.fortran_float('1.9536E-03'), 1.9536e-3)
        self.assertAlmostEqual(pd.fortran_float('1.9536-103'), 1.9536e-103)
        self.assertAlmostEqual(pd.fortran_float('0.6500E-01'), 0.065)
        self.assertIsNone(pd.fortran_float('*******'))
        self.assertIsNone(pd.fortran_float(''))

    def test_garbage_never_raises(self):
        rnd = random.Random(7)
        with open(os.path.join(ART, 'stdout_sw1_stop.log'), 'rb') as fh:
            real = fh.read().decode('latin-1').splitlines()
        p = pd.Progress()
        alphabet = ' 0123456789.EeDt+-*|=:/()abcxyz\t\x00\xff'
        for _ in range(3000):
            line = rnd.choice(real)
            k = rnd.randrange(4)
            if k == 0:
                line = ''.join(rnd.choice(alphabet) for _ in range(rnd.randrange(90)))
            elif k == 1 and line:
                i = rnd.randrange(len(line))
                line = line[:i] + rnd.choice(alphabet) + line[i + 1:]
            elif k == 2:
                line = line[:rnd.randrange(len(line) + 1)]
            p.feed(line)
        p.fraction(), p.rate(), p.eta(), p.dt_range(), p.top_warnings()

    def test_overflowing_cycle_fields(self):
        p = pd.Progress()
        p.feed('******** t ********** dt ******** write d3plot file 12/02/26 14:52:03')
        p.feed('   16501 t 1.9536-103 dt 1.18E-07 write d3plot file            12/02/26 14:52:03')
        self.assertEqual(p.cycle, 16501)
        self.assertAlmostEqual(p.t, 1.9536e-103)

    def test_error_termination(self):
        p = pd.Progress()
        p.feed(' *** Error 10246 (STR+246)')
        p.feed(' E r r o r   t e r m i n a t i o n                           12/02/26 14:52:06')
        self.assertEqual(p.ending, pd.ENDED_ERROR)
        self.assertEqual(p.errors['10246 (STR+246)'], 1)


if __name__ == '__main__':
    unittest.main()
