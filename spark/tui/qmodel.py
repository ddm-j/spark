# -*- coding: utf-8 -*-
"""What the queue view shows: queue.json, plus a JobView of each running
run for its progress and measured ETA, plus the queue ETA
(docs/RUNLIST.md section 9).  Read-only, by polling files."""
from __future__ import absolute_import, division, print_function, unicode_literals

import time

from .. import datarate, jobstate, qstate, sitecfg
from .model import JobView


def median(values):
    vals = sorted(values)
    if not vals:
        return None
    mid = len(vals) // 2
    return vals[mid] if len(vals) % 2 else (vals[mid - 1] + vals[mid]) / 2.0


class QueueEta(object):
    """The queue ETA and where it comes from."""

    def __init__(self, seconds=None, typical=None, source=None, left=0, paused=False,
                 groups=1):
        self.seconds = seconds          # wall seconds until the queue is done, or None
        self.typical = typical          # assumed wall time of one run
        self.source = source            # 'finished' (with count) / 'current' / None
        self.left = left                # runs not started yet
        self.paused = paused
        self.groups = groups            # node sets the runs left go on at the same time


def _views(queue, views):
    """{entry id: JobView} of the running runs; a single view (older
    callers) belongs to the first running run."""
    if views is None or isinstance(views, dict):
        return views or {}
    ids = qstate.running_ids(queue)
    return {ids[0]: views} if ids else {}


def node_groups(queue, entries):
    """Entries in groups that share nodes, directly or through others: each
    group runs one run at a time, the groups at the same time."""
    groups = []                         # [(nodes, [entries])]
    for e in entries:
        nodes = set(qstate.entry_nodes(queue, e))
        if not e.get('nodes'):
            nodes.add('queue')          # the queue's runs go one at a time
        joined = [g for g in groups if g[0] & nodes]
        for g in joined:
            groups.remove(g)
            nodes |= g[0]
        groups.append((nodes, sum((g[1] for g in joined), []) + [e]))
    return [g[1] for g in groups]


def queue_eta(queue, views=None, now=None):
    """Runs are assumed to be variants of one case: they take about as long
    as the median of the runs that ended normally (restarts left out), or
    before any has, as the projected total of a running run.  Runs on
    separate nodes go at the same time, so the queue is done when the
    busiest group of nodes is."""
    now = now or time.time()
    views = _views(queue, views)
    entries = queue.get('entries') or []
    pending = [e for e in entries if e.get('status') == qstate.PENDING]
    left = len(pending)
    paused = bool(queue.get('paused'))
    finished = [e['wall'] for e in entries
                if e.get('status') == qstate.DONE and e.get('outcome') == jobstate.NORMAL
                and not e.get('restart') and e.get('wall')]
    running = [e for e in qstate.running_entries(queue)
               if views.get(e['id']) is not None and views[e['id']].active]
    measured = {}                       # id -> (left, elapsed)
    for e in running:
        v = views[e['id']]
        measured[e['id']] = (v.progress.eta(), v.elapsed(now))
    typical, source = median(finished), None
    if typical is not None:
        source = ('finished', len(finished))
    else:
        for e in running:
            cur_left, cur_elapsed = measured[e['id']]
            if cur_left is not None and cur_elapsed is not None:
                typical, source = cur_elapsed + cur_left, ('current', 1)
                break
    groups = node_groups(queue, running + pending)
    if queue.get('status') not in qstate.ACTIVE:
        return QueueEta(None, typical, source, left, paused, len(groups) or 1)
    if left and typical is None:
        return QueueEta(None, None, None, left, paused, len(groups) or 1)
    seconds = 0.0
    for group in groups:
        total = 0.0
        for e in group:
            if e.get('status') == qstate.PENDING:
                total += typical
                continue
            cur_left, cur_elapsed = measured[e['id']]
            if cur_left is None:
                if typical is None:
                    return QueueEta(None, None, None, left, paused, len(groups))
                # waiting for nodes, or no cycle lines yet: assume a typical run
                cur_left = max(0.0, typical - (cur_elapsed or 0.0))
            total += cur_left
        seconds = max(seconds, total)
    return QueueEta(seconds, typical, source, left, paused, len(groups) or 1)


RESULTS_EVERY = 60.0          # seconds between sizing the results pending runs will delete


class QueueData(object):
    """per_run: bytes one run writes (None while measuring); source as in
    QueueEta; total: projected bytes of the whole queue; to_come: bytes
    still to be written, less what the pending runs' cleanups delete."""

    def __init__(self, per_run=None, source=None, total=None, to_come=None, written=0):
        self.per_run = per_run
        self.source = source
        self.total = total
        self.to_come = to_come
        self.written = written          # by the running runs so far


def queue_data(queue, current=None, frees=0):
    """current: datarate.RunData of the running run, or a list of them (one
    per running run; None or [] between runs); frees: bytes the cleanups of
    the pending runs will delete.  Same assumption as the ETA: the runs write
    about as much as the median run that ended normally (restarts left out),
    else a running run's projection."""
    runs = [r for r in (current if isinstance(current, list) else [current])
            if r is not None]
    entries = queue.get('entries') or []
    left = sum(1 for e in entries if e.get('status') == qstate.PENDING)
    done = [e['data'] for e in entries
            if e.get('status') == qstate.DONE and e.get('data') is not None]
    finished = [e['data'] for e in entries
                if e.get('status') == qstate.DONE and e.get('outcome') == jobstate.NORMAL
                and not e.get('restart') and e.get('data')]
    per_run, source = median(finished), None
    if per_run is not None:
        source = ('finished', len(finished))
    else:
        for r in runs:
            if r.final is not None:
                per_run, source = r.final, ('current', 1)
                break
    written = sum(r.written for r in runs)
    cur_final = 0
    for r in runs:
        final = r.final
        if final is None and per_run is not None:
            final = max(per_run, r.written)
        if final is None:
            return QueueData(per_run, source, None, None, written)
        cur_final += final
    if left and per_run is None:
        return QueueData(None, None, None, None, written)
    total = sum(done) + cur_final + left * (per_run or 0)
    to_come = max(0, cur_final - written + left * (per_run or 0) - frees)
    return QueueData(per_run, source, total, to_come, written)


class QueueView(object):
    def __init__(self, qdir, settings=None):
        self.qdir = qdir
        self.settings = settings or sitecfg.load_settings()
        self.queue = {}
        self.views = {}                 # entry id -> JobView of each running run
        self.disk = None
        self.frees = 0
        self.frees_at = 0.0

    def refresh(self, now=None):
        """True if anything visible may have changed."""
        changed = False
        queue = qstate.read_queue(self.qdir)
        if queue and queue != self.queue:
            self.queue = queue
            changed = True
        running = qstate.running_entries(self.queue)
        ids = [e['id'] for e in running]
        if sorted(ids) != sorted(self.views):
            self.views = dict((e['id'], self.views.get(e['id']) or
                               JobView(e['path'], self.settings)) for e in running)
            changed = True
        for view in self.views.values():
            changed = view.refresh(now) or changed
        if self.disk is None and self.queue.get('runlist'):
            import os
            self.disk = datarate.Disk(os.path.dirname(self.queue['runlist']))
        if self.disk is not None:
            changed = self.disk.refresh(now) or changed
        changed = self._size_results(now) or changed
        return changed

    def _size_results(self, now=None):
        """What the cleanups of the pending runs will delete: that space comes back."""
        now = now or time.time()
        if now - self.frees_at < RESULTS_EVERY:
            return False
        self.frees_at = now
        frees = 0
        if (self.queue.get('settings') or {}).get('cleand'):
            for e in self.entries:
                if e.get('status') == qstate.PENDING and not e.get('restart'):
                    frees += datarate.results_bytes(e['path'])
        changed, self.frees = frees != self.frees, frees
        return changed

    def data(self):
        runs = [v.run_data() for v in self.views.values() if v.active]
        return queue_data(self.queue, runs, self.frees)

    # -- derived -------------------------------------------------------------
    @property
    def entries(self):
        return self.queue.get('entries') or []

    def running(self):
        """The running entries, in queue order."""
        return qstate.running_entries(self.queue)

    def current_entry(self):
        """The first running entry, or None."""
        running = self.running()
        return running[0] if running else None

    def view(self, entry):
        return self.views.get(entry.get('id')) if entry else None

    @property
    def current(self):
        """JobView of the first running run, or None."""
        return self.view(self.current_entry())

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
        return queue_eta(self.queue, self.views, now)

    def wall(self, entry, now=None):
        """Wall seconds of an entry: recorded, or so far for a running one."""
        if entry.get('wall') is not None:
            return entry['wall']
        view = self.view(entry)
        return view.elapsed(now) if view is not None else None
