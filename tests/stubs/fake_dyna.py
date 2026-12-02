#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Fake MPP LS-DYNA for spark tests (started by the stub `mpirun`).

The output it prints is SYNTHETIC. It only approximates the shape of real
LS-DYNA stdout and must be replaced by replays of real captured logs before
the Phase 3 parsers are finalized (KICKOFF.md section 8, item 1).

Behaviour:
  * writes kill_by_pid in the real R14 format (one line per host:
    ssh -x HOST 'kill -9 PID PID ...') and a minimal d3hsp whose banner and
    termination-time lines copy the real layout (tests/artifacts/)
  * prints SPARK_STUB_DYNA_STEPS cycle lines, SPARK_STUB_DYNA_PACE seconds apart
  * before each cycle, honours d3kil:
      sw1.  -> write d3dump01, print normal termination, delete d3kil, exit 0
      file  -> write status.out, delete d3kil, keep running
  * SIGINT -> exit 130 (like mpirun losing its ranks); SIGTERM -> exit 143
  * SPARK_STUB_DYNA_D3KIL_EVERY=N: look at d3kil only every N cycles
    (real LS-DYNA: every 100 cycles); SPARK_STUB_DYNA_IGNORE_D3KIL=1: never;
    SPARK_STUB_DYNA_IGNORE_SIGINT=1: ignore SIGINT (forces kill escalation)
  * otherwise ends with a normal-termination line and exits with
    SPARK_STUB_DYNA_EXIT (default 0)

Works under Python 2.7 and 3.x.
"""
from __future__ import absolute_import, division, print_function

import os
import signal
import sys
import time


def log(msg):
    path = os.environ.get('SPARK_STUB_LOG')
    if path:
        with open(path, 'a') as fh:
            fh.write(msg + '\n')


def hosts_from_argv(argv):
    for i, arg in enumerate(argv):
        if arg == '-hosts' and i + 1 < len(argv):
            return argv[i + 1].split(',')
    return ['n005']


def out(line):
    sys.stdout.write(line + '\n')
    sys.stdout.flush()


def on_term(signum, frame):
    out(' *** termination signal %d received' % signum)
    sys.exit(128 + signum)


def main(argv):
    steps = int(os.environ.get('SPARK_STUB_DYNA_STEPS', '5'))
    pace = float(os.environ.get('SPARK_STUB_DYNA_PACE', '0.05'))
    t_term = 1.0
    pid = os.getpid()
    hosts = hosts_from_argv(argv)

    every = max(1, int(os.environ.get('SPARK_STUB_DYNA_D3KIL_EVERY', '1')))
    ignore_d3kil = os.environ.get('SPARK_STUB_DYNA_IGNORE_D3KIL') == '1'
    signal.signal(signal.SIGTERM, on_term)
    if os.environ.get('SPARK_STUB_DYNA_IGNORE_SIGINT') == '1':
        signal.signal(signal.SIGINT, signal.SIG_IGN)
    log('fake_dyna start pid=%d' % pid)

    with open('kill_by_pid', 'w') as fh:
        for n, host in enumerate(hosts):
            # first PID is ours so `sh kill_by_pid` reaches the fake run;
            # the rest are made-up rank PIDs
            pids = [pid] + [900000 + 100 * n + r for r in range(3)]
            fh.write("ssh -x %s 'kill -9 %s'\n" % (host, ' '.join(str(p) for p in pids)))

    with open('d3hsp', 'w') as fh:
        fh.write(' (synthetic d3hsp written by spark fake_dyna)\n')
        fh.write('     |  Version : mpp s R14                              |\n')
        fh.write('     |  Hostname   : %-35s|\n' % hosts[0])
        fh.write('     |  Precision  : Single precision (I4R4)             |\n')
        fh.write('    termination time...............................    %.4E\n' % t_term)
        fh.write('    termination time for dynamic relaxation........    0.0000E+00\n')

    out(' (synthetic fake LS-DYNA output - not a real log)')
    out(' Date: 12/02/2026      Time: 20:14:00')
    out(' Executing with ANSYS license')
    out(' Command line options: %s' % ' '.join(argv))
    out(' ')
    out('     cycle      time         dt')

    try:
        for k in range(steps):
            if k % every == 0 and not ignore_d3kil and os.path.exists('d3kil'):
                with open('d3kil') as fh:
                    req = fh.read().strip()
                os.remove('d3kil')
                log('fake_dyna d3kil %s' % req)
                if req.startswith('sw1'):
                    with open('d3dump01', 'w') as fh:
                        fh.write('fake restart dump\n')
                    out(' *** termination time reached: sw1. received')
                    out(' N o r m a l    t e r m i n a t i o n')
                    return 0
                if req.startswith('file'):
                    with open('status.out', 'w') as fh:
                        fh.write(' cycle %d time %.4E\n' % (k, k * t_term / steps))
            t = (k + 1) * t_term / max(steps, 1)
            out('%10d t %.4E dt %.2E write d3plot file   12/02/26 20:14:%02d'
                % ((k + 1) * 100, t, 1.0e-6, k % 60))
            time.sleep(pace)
    except KeyboardInterrupt:
        out(' *** interrupted (SIGINT)')
        log('fake_dyna sigint')
        return 130

    out(' ')
    out(' N o r m a l    t e r m i n a t i o n')
    return int(os.environ.get('SPARK_STUB_DYNA_EXIT', '0'))


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
