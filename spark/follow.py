# -*- coding: utf-8 -*-
"""Plain-text attach (until the curses TUI arrives in Phase 3): stream
spark.log like `tail -f` and report job state changes.

Read-only: quitting (Ctrl-C) only detaches; the job keeps running.
"""
from __future__ import absolute_import, division, print_function, unicode_literals

import os
import sys
import time

from . import jobstate
from .errors import SparkError

POLL = 0.3
INITIAL_TAIL = 16384


def _write_bytes(out, data):
    buf = getattr(out, 'buffer', None)
    if buf is not None:
        buf.write(data)
    else:
        try:
            out.write(data)
        except TypeError:
            out.write(data.decode('latin-1'))
    out.flush()


def describe(state):
    """One-line summary of a job state."""
    status = state.get('status', '?')
    if status == jobstate.FINISHED:
        text = 'finished: %s' % state.get('outcome')
        if state.get('detail'):
            text += ' (%s)' % state['detail']
        return text
    if status == jobstate.WAITING and state.get('waiting_on'):
        return 'waiting for nodes: %s' % '; '.join(state['waiting_on'])
    return status


def follow(run_dir, out=sys.stdout, from_start=False):
    state = jobstate.read_state(run_dir)
    if not state:
        raise SparkError('no spark job in %s' % run_dir)
    out.write('[spark] job %s in %s\n' % (state.get('job_id'), run_dir))
    log_path = os.path.join(run_dir, jobstate.LOG_NAME)
    pos = 0
    if not from_start and os.path.exists(log_path):
        size = os.path.getsize(log_path)
        if size > INITIAL_TAIL:
            with open(log_path, 'rb') as fh:
                fh.seek(size - INITIAL_TAIL)
                chunk = fh.read()
            pos = size - INITIAL_TAIL + chunk.find(b'\n') + 1
    shown = None
    try:
        while True:
            state = jobstate.read_state(run_dir) or state
            summary = describe(state)
            if summary != shown:
                out.write('[spark] %s\n' % summary)
                out.flush()
                shown = summary
            pos = _pump(log_path, pos, out)
            status = state.get('status')
            if status == jobstate.FINISHED:
                pos = _pump(log_path, pos, out)
                for msg in state.get('license') or []:
                    out.write('[spark] license: %s\n' % msg)
                out.flush()
                return 0 if state.get('outcome') in (jobstate.NORMAL, jobstate.STOPPED) else 1
            if status in jobstate.ACTIVE and status != jobstate.STARTING and \
                    jobstate.liveness(state) == jobstate.LOST:
                out.write('[spark] the supervisor of this job is gone (host %s); '
                          'run "spark kill" to clean up\n' % state.get('host'))
                return 1
            time.sleep(POLL)
    except KeyboardInterrupt:
        out.write('\n[spark] detached; the job keeps running.  "spark attach" to '
                  'follow again, "spark stop" / "spark kill" to end it.\n')
        out.flush()
        return 0


def _pump(log_path, pos, out):
    try:
        with open(log_path, 'rb') as fh:
            fh.seek(0, 2)
            size = fh.tell()
            if size < pos:            # truncated or replaced
                pos = 0
            if size == pos:
                return pos
            fh.seek(pos)
            data = fh.read(size - pos)
    except (IOError, OSError):
        return pos
    _write_bytes(out, data)
    return pos + len(data)
