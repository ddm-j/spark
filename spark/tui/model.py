# -*- coding: utf-8 -*-
"""Everything the TUI shows about one run directory, refreshed by polling
files only (state.json, spark.log, status.out, d3hsp).  Read-only: actions
go through spark.control like the CLI commands."""
from __future__ import absolute_import, division, print_function, unicode_literals

import collections
import os
import time

from .. import datarate, jobstate, parse_dyna, sitecfg

SCROLLBACK = 20000           # spark.log lines kept for the Output tab
READ_CHUNK = 1 << 20         # bytes of spark.log read per refresh
D3HSP_RETRY = 15.0           # seconds between d3hsp look-ups for the end time
DATA_EVERY = 5.0             # seconds between reads of .spark/data.json
LOAD_BUDGET = 0.3            # seconds of log reading per refresh while catching up


class JobView(object):
    def __init__(self, run_dir, settings=None):
        self.run_dir = run_dir
        self.settings = settings or sitecfg.load_settings()
        self.log_path = os.path.join(run_dir, jobstate.LOG_NAME)
        self.state = {}
        self.job = {}
        self.job_id = None
        self.disk = None                # datarate.Disk, made on first use
        self._reset()

    def _reset(self):
        self.progress = parse_dyna.Progress()
        self.lines = collections.deque(maxlen=SCROLLBACK)
        self.total_lines = 0
        self.pos = 0
        self.partial = b''
        self.status_out = None          # (mtime, estimates)
        self.d3hsp_checked = 0.0
        self.term_source = None         # 'stdout' or 'd3hsp'
        self.loading = False            # still catching up with a big spark.log
        self.samples = []               # (wall, t, bytes) from the supervisor
        self.data_at = 0.0

    # -- polling -------------------------------------------------------------
    def refresh(self, now=None):
        """Read whatever changed.  True if anything new is visible."""
        now = now or time.time()
        changed = False
        state = jobstate.read_state(self.run_dir)
        if state:
            if state.get('job_id') != self.job_id:
                self.job_id = state.get('job_id')
                self.job = jobstate.read_job(self.run_dir) or {}
                self._reset()
                changed = True
            if state != self.state:
                self.state = state
                changed = True
        changed = self._read_log() or changed
        deadline = time.time() + LOAD_BUDGET
        while self.loading and time.time() < deadline:     # catching up on a big log
            self._read_log()
        changed = self._read_status_out() or changed
        changed = self._find_term_time(now) or changed
        changed = self._read_data(now) or changed
        return changed

    def _read_data(self, now):
        changed = False
        if now - self.data_at >= DATA_EVERY:
            self.data_at = now
            samples = datarate.read_samples(self.run_dir, self.job_id)
            if samples != self.samples:
                self.samples, changed = samples, True
        if self.disk is None:
            self.disk = datarate.Disk(self.run_dir)
        return self.disk.refresh(now) or changed

    def run_data(self):
        """datarate.RunData of this job: projected while it runs, the
        recorded total once it has finished."""
        if self.status == jobstate.FINISHED:
            written = self.state.get('data_bytes')
            if written is None and self.samples:
                written = self.samples[-1][2]
            return datarate.RunData(written or 0, written)
        return datarate.project(self.samples, self.progress.term_time)

    def _read_log(self):
        try:
            size = os.path.getsize(self.log_path)
        except OSError:
            return False
        if size < self.pos:                 # replaced (new job) or truncated
            self.progress = parse_dyna.Progress()
            self.lines.clear()
            self.total_lines, self.pos, self.partial = 0, 0, b''
        if size == self.pos:
            self.loading = False
            return False
        try:
            with open(self.log_path, 'rb') as fh:
                fh.seek(self.pos)
                data = fh.read(min(READ_CHUNK, size - self.pos))
        except (IOError, OSError):
            return False
        self.pos += len(data)
        self.loading = self.pos < size
        data = self.partial + data
        parts = data.split(b'\n')
        self.partial = parts.pop()
        for raw in parts:
            line = raw.decode('latin-1').rstrip('\r')
            self.progress.feed(line)
            self.lines.append(line)
            self.total_lines += 1
        if self.progress.term_time and self.term_source is None:
            self.term_source = 'stdout'
        return True

    def pending_line(self):
        """Text after the last newline, e.g. LS-DYNA's " .enter sense switch:"."""
        return self.partial.decode('latin-1') if self.partial else ''

    def _read_status_out(self):
        path = os.path.join(self.run_dir, 'status.out')
        try:
            mtime = os.path.getmtime(path)
        except OSError:
            return False
        started = self.state.get('started_at') or 0
        if mtime < started or (self.status_out and self.status_out[0] == mtime):
            return False
        try:
            with open(path, 'rb') as fh:
                est = parse_dyna.parse_estimates(fh.read(65536).decode('latin-1'))
        except (IOError, OSError):
            return False
        if not est:
            return False
        self.status_out = (mtime, est)
        return True

    def _find_term_time(self, now):
        if self.progress.term_time or self.state.get('status') != jobstate.RUNNING:
            return False
        if now - self.d3hsp_checked < D3HSP_RETRY:
            return False
        self.d3hsp_checked = now
        path = os.path.join(self.run_dir, 'd3hsp')
        try:
            if os.path.getmtime(path) < (self.state.get('started_at') or 0):
                return False
        except OSError:
            return False
        value = parse_dyna.d3hsp_termination_time(path)
        if value:
            self.progress.term_time = value
            self.term_source = 'd3hsp'
            return True
        return False

    # -- derived -------------------------------------------------------------
    @property
    def status(self):
        return self.state.get('status')

    @property
    def active(self):
        return self.status in jobstate.ACTIVE

    def liveness(self):
        if not self.active or self.status == jobstate.STARTING:
            return None
        return jobstate.liveness(self.state, self.settings['lost_after'])

    def elapsed(self, now=None):
        start = self.state.get('started_at')
        if not start:
            return None
        end = self.state.get('finished_at') or now or time.time()
        return max(0.0, end - start)

    def dyna_estimate(self):
        """(seconds left, source text) from LS-DYNA itself: the newest of
        status.out and the estimates printed in stdout."""
        if self.status_out and 'clock_left' in self.status_out[1]:
            return self.status_out[1]['clock_left'], 'status.out %s' % time.strftime(
                '%H:%M', time.localtime(self.status_out[0]))
        est = self.progress.estimates
        if 'clock_left' in est:
            return est['clock_left'], 'at start'
        return None
