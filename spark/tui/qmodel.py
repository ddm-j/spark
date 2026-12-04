# -*- coding: utf-8 -*-
"""What the queue view shows: queue.json, plus a JobView of the current
run for its progress and measured ETA, plus the queue ETA
(docs/RUNLIST.md section 9).  Read-only, by polling files."""
from __future__ import absolute_import, division, print_function, unicode_literals

import time

from .. import jobstate, qstate, sitecfg
from .model import JobView


def median(values):
    vals = sorted(values)
    if not vals:
        return None
    mid = len(vals) // 2
    return vals[mid] if len(vals) % 2 else (vals[mid - 1] + vals[mid]) / 2.0


class QueueEta(object):
    """The queue ETA and where it comes from."""

    def __init__(self, seconds=None, typical=None, source=None, left=0, paused=False):
        self.seconds = seconds          # wall seconds until the queue is done, or None
        self.typical = typical          # assumed wall time of one run
        self.source = source            # 'finished' (with count) / 'current' / None
        self.left = left                # runs not started yet
        self.paused = paused


def queue_eta(queue, current_view=None, now=None):
    """Runs are assumed to be variants of one case: they take about as long
    as the median of the runs that ended normally (restarts left out), or
    before any has, as the projected total of the current run."""
    now = now or time.time()
    entries = queue.get('entries') or []
    left = sum(1 for e in entries if e.get('status') == qstate.PENDING)
    paused = bool(queue.get('paused'))
    finished = [e['wall'] for e in entries
                if e.get('status') == qstate.DONE and e.get('outcome') == jobstate.NORMAL
                and not e.get('restart') and e.get('wall')]
    cur_left = cur_elapsed = None
    if current_view is not None and current_view.active:
        cur_left = current_view.progress.eta()
        cur_elapsed = current_view.elapsed(now)
    typical, source = median(finished), None
    if typical is not None:
        source = ('finished', len(finished))
    elif cur_left is not None and cur_elapsed is not None:
        typical, source = cur_elapsed + cur_left, ('current', 1)
    if queue.get('status') not in qstate.ACTIVE:
        return QueueEta(None, typical, source, left, paused)
    running = current_view is not None and current_view.active
    if running and cur_left is None:
        if typical is None:
            return QueueEta(None, None, None, left, paused)
        # waiting for nodes, or no cycle lines yet: assume a typical run
        cur_left = max(0.0, typical - (cur_elapsed or 0.0))
    if left and typical is None:
        return QueueEta(None, None, None, left, paused)
    seconds = (cur_left or 0.0) + left * (typical or 0.0)
    return QueueEta(seconds, typical, source, left, paused)


class QueueView(object):
    def __init__(self, qdir, settings=None):
        self.qdir = qdir
        self.settings = settings or sitecfg.load_settings()
        self.queue = {}
        self.current = None             # JobView of the current run
        self.current_id = None

    def refresh(self, now=None):
        """True if anything visible may have changed."""
        changed = False
        queue = qstate.read_queue(self.qdir)
        if queue and queue != self.queue:
            self.queue = queue
            changed = True
        entry = self.current_entry()
        cur_id = entry['id'] if entry else None
        if cur_id != self.current_id:
            self.current_id = cur_id
            self.current = JobView(entry['path'], self.settings) if entry else None
            changed = True
        if self.current is not None:
            changed = self.current.refresh(now) or changed
        return changed

    # -- derived -------------------------------------------------------------
    @property
    def entries(self):
        return self.queue.get('entries') or []

    def current_entry(self):
        cur = self.queue.get('current')
        for e in self.entries:
            if e['id'] == cur:
                return e
        return None

    def live(self):
        return qstate.is_live(self.queue, self.settings['lost_after'])

    def runner_lost(self):
        return self.queue.get('status') in qstate.ACTIVE and \
            qstate.liveness(self.queue, self.settings['lost_after']) == jobstate.LOST

    def first_movable(self):
        """Index of the first position a pending entry may take."""
        last = -1
        for i, e in enumerate(self.entries):
            if e.get('status') != qstate.PENDING:
                last = i
        return last + 1

    def eta(self, now=None):
        return queue_eta(self.queue, self.current, now)

    def wall(self, entry, now=None):
        """Wall seconds of an entry: recorded, or so far for the current one."""
        if entry.get('wall') is not None:
            return entry['wall']
        if self.current is not None and entry.get('id') == self.current_id:
            return self.current.elapsed(now)
        return None
