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
  * prints SPARK_STUB_DYNA_STEPS cycle lines, SPARK_STUB_DYNA_PACE seconds apart,
    in the real R14 stdout layout (banner, estimates, termination time, cycle
    lines, sense-switch messages, a normal ending printed twice)
  * before each cycle, honours d3kil:
      sw1.  -> write d3dump01, print the sense-switch stop, delete d3kil, exit 0
      file  -> write status.out (estimates, real layout), delete d3kil, keep running
  * SIGINT behaves like Intel MPI mpiexec + LS-DYNA (tests/artifacts/r14_2/
    stdout_ctrlc_end.log): the 1st prints "Sending Ctrl-C to processes" and
    LS-DYNA waits at " .enter sense switch:" (no more cycles); the 2nd aborts
    ("Ctrl-C caught... cleaning up processes") with exit 130. SIGTERM -> 143
  * SPARK_STUB_DYNA_D3KIL_EVERY=N: look at d3kil only every N cycles
    (real LS-DYNA: every 100 cycles); SPARK_STUB_DYNA_IGNORE_D3KIL=1: never;
    SPARK_STUB_DYNA_IGNORE_SIGINT=1: ignore SIGINT (forces kill escalation)
  * SPARK_STUB_DYNA_REPLAY=FILE: instead of synthetic output, play back a
    real captured stdout log, one cycle line per step (the log's own ending
    -- sense switch, termination, Ctrl-C -- is left out; d3kil and SIGINT
    are still honoured as above).  SPARK_STUB_DYNA_REPLAY_EXTEND=N then
    carries on for N more cycle lines from where the log ends (same dt)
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


INTERRUPTS = []


def on_int(signum, frame):
    INTERRUPTS.append(time.time())
    log('fake_dyna sigint %d' % len(INTERRUPTS))
    if len(INTERRUPTS) == 1:
        out('[mpiexec@fakehead] Sending Ctrl-C to processes as requested')
        out('[mpiexec@fakehead] Press Ctrl-C again to force abort')
        sys.stdout.write(' .enter sense switch:')
        sys.stdout.flush()
        return
    out('Ctrl-C caught... cleaning up processes')
    out('APPLICATION TERMINATED WITH THE EXIT STRING: job ending due to timeout = -1')
    os._exit(130)


def replay_chunks(path):
    """[header lines, then one list per cycle line (lines up to and
    including it)], cut before the log's own ending."""
    import re
    cycle = re.compile(r'^\s*\d+\s+t\s+\S+\s+dt\s')
    ending = re.compile(r'Sense switch|N o r m a l|E r r o r   t e r m|Ctrl-C|'
                        r'enter sense switch|termination due to')
    chunks, cur = [], []
    with open(path, 'rb') as fh:
        for raw in fh:
            line = raw.decode('latin-1').rstrip('\r\n')
            if ending.search(line):
                break
            cur.append(line)
            if cycle.match(line):
                chunks.append(cur)
                cur = []
    return chunks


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
    else:
        signal.signal(signal.SIGINT, on_int)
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
        fh.write('     |  Hostname   : %-36s|\n' % hosts[0])
        fh.write('     |  Precision  : Single precision (I4R4)             |\n')
        fh.write('    termination time...............................    %.4E\n' % t_term)
        fh.write('    termination time for dynamic relaxation........    0.0000E+00\n')

    nprocs = 32 * len(hosts)
    replay = os.environ.get('SPARK_STUB_DYNA_REPLAY')
    if replay:
        return main_replay(replay_chunks(replay), pace, every, ignore_d3kil, nprocs)
    out(' License option :  Check local and network licenses')
    out(' (synthetic fake LS-DYNA output; layout copied from tests/artifacts/r14_2)')
    out('     |  Version : mpp s R14                              |')
    out('     |  Hostname   : %-36s|' % hosts[0])
    out('     |  Precision  : Single precision (I4R4)             |')
    out(' Command line options: %s' % ' '.join(argv))
    out(' MPP execution with %7d procs' % nprocs)
    out(' input of data is completed')
    out(' initialization completed')
    dt = t_term / max(steps, 1) / 100
    cycle_line(1, 0.0, dt, 'flush i/o buffers')
    cycle_line(1, 0.0, dt, 'write d3plot file')
    for line in estimates(steps * pace):
        out(line)
    out(' termination time                  = %.3E' % t_term)

    cycle = 1
    for k in range(steps):
        if k % every == 0 and not ignore_d3kil and os.path.exists('d3kil'):
            with open('d3kil') as fh:
                req = fh.read().strip()
            os.remove('d3kil')
            log('fake_dyna d3kil %s' % req)
            if req.startswith('sw1'):
                with open('d3dump01', 'w') as fh:
                    fh.write('fake restart dump\n')
                t = k * t_term / max(steps, 1)
                out('')
                out(' *** Sense switch: sw1. detected in kill file')
                out(' ')
                out(' *** termination due to sense switch: sw1. ***')
                cycle_line(cycle, t, dt, 'write d3dump01 file')
                cycle_line(cycle, t, dt, 'flush i/o buffers')
                cycle_line(cycle, t, dt, 'write d3plot file')
                finish(t, cycle, nprocs)
                return 0
            if req.startswith('file'):
                with open('status.out', 'w') as fh:
                    fh.write('\n'.join(estimates((steps - k) * pace)) + '\n')
        cycle = (k + 1) * 100
        t = (k + 1) * t_term / max(steps, 1)
        cycle_line(cycle, t, dt, 'write d3plot file')
        time.sleep(pace)
        while INTERRUPTS:              # waiting at the sense-switch prompt
            time.sleep(0.05)

    finish(t_term, cycle, nprocs)
    return int(os.environ.get('SPARK_STUB_DYNA_EXIT', '0'))


def last_cycle(chunks):
    """(cycle, t, dt) of the log's last cycle line, or None."""
    import re
    found = None
    for chunk in chunks:
        for line in chunk:
            m = re.match(r'^\s*(\d+)\s+t\s+(\S+)\s+dt\s+(\S+)', line)
            if m:
                found = (int(m.group(1)), float(m.group(2)), float(m.group(3)))
    return found


def check_d3kil(nprocs):
    """Honour d3kil like LS-DYNA; True if the run must end (sw1.)."""
    with open('d3kil') as fh:
        req = fh.read().strip()
    os.remove('d3kil')
    log('fake_dyna d3kil %s' % req)
    if req.startswith('sw1'):
        out(' *** Sense switch: sw1. detected in kill file')
        out(' *** termination due to sense switch: sw1. ***')
        finish(0.0, 0, nprocs)
        return True
    return False


def main_replay(chunks, pace, every, ignore_d3kil, nprocs):
    extend = int(os.environ.get('SPARK_STUB_DYNA_REPLAY_EXTEND', '0'))
    last = last_cycle(chunks) if extend > 0 else None
    total = len(chunks) + (extend if last else 0)
    for k in range(total):
        if k and k % every == 0 and not ignore_d3kil and os.path.exists('d3kil'):
            if check_d3kil(nprocs):
                return 0
        if k < len(chunks):
            for line in chunks[k]:
                out(line)
        else:
            # carry on from the log's last cycle line, with the current clock
            cycle, t, dt = last
            cycle += 500
            t += 500 * dt
            last = (cycle, t, dt)
            cycle_line(cycle, t, dt, 'flush i/o buffers' if k % 10 == 9 else 'write d3plot file')
        time.sleep(pace)
        while INTERRUPTS:
            time.sleep(0.05)
    finish(0.0, 0, nprocs)
    return int(os.environ.get('SPARK_STUB_DYNA_EXIT', '0'))


def stamp():
    return time.strftime('%m/%d/%y %H:%M:%S')


def cycle_line(cycle, t, dt, event):
    # real: "   16501 t 1.9536E-03 dt 1.18E-07 write d3dump01 file          12/02/26 14:52:03"
    out('%8d t %.4E dt %.2E %-29s%s' % (cycle, t, dt, event, stamp()))
    if 'd3plot' in event:
        write_state()


def write_state():
    """SPARK_STUB_DYNA_STATE_BYTES: grow d3plot by that much per state (the
    first one, with the geometry, 5 times as much), so spark can measure it."""
    size = int(os.environ.get('SPARK_STUB_DYNA_STATE_BYTES', '0'))
    if size <= 0:
        return
    first = not os.path.exists('d3plot') or os.path.getsize('d3plot') == 0
    with open('d3plot', 'ab') as fh:
        fh.write(b'\0' * (size * (5 if first else 1)))


def estimates(seconds):
    secs = int(seconds) + 1
    hm = '(%8d hrs %2d mins)' % (secs // 3600, secs % 3600 // 60)
    return [' cpu time per zone cycle............         8 nanoseconds',
            ' average cpu time per zone cycle....        29 nanoseconds',
            ' average clock time per zone cycle..        74 nanoseconds',
            '',
            ' estimated total cpu time          = %9d sec %s' % (secs, hm),
            ' estimated cpu time to complete    = %9d sec %s' % (secs, hm),
            ' estimated total clock time        = %9d sec %s' % (secs, hm),
            ' estimated clock time to complete  = %9d sec %s' % (secs, hm)]


def finish(t, cycle, nprocs):
    """Normal ending: LS-DYNA prints the termination line twice."""
    out('')
    out(' N o r m a l    t e r m i n a t i o n                          %s' % stamp())
    out('')
    out(' Problem time       = %14.4E' % t)
    out(' Problem cycle      = %9d' % cycle)
    out(' Parallel execution with %6d MPP proc' % nprocs)
    out('')
    out(' N o r m a l    t e r m i n a t i o n                          %s' % stamp())


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
