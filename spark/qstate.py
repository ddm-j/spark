# -*- coding: utf-8 -*-
"""Files describing a runlist queue (docs/RUNLIST.md section 4).

Next to the runlist file, under its name:

  .spark/queues/<runlist name>/queue.json     live queue: written only by the runner
  .spark/queues/<runlist name>/requests/      pause/resume/halt/end/add/rm/mv/flags/settings
  .spark/queues/<runlist name>/runner.log     the queue runner's own event log
  .spark/queues/<runlist name>/history/       queue.json of earlier queues from this file

Per user: ~/.spark/queues/<queue id>.json points at the queue directory,
for `spark ls` and to find the queue a run directory belongs to.

queue.json:
  queue_id, runlist, created_at, user, host, runner_pid, runner_starttime,
  heartbeat, status (starting | running | finished | failed), reason,
  paused (bool), settings {nodes, version, memory, cleand}, current (entry
  id or null), next_id, requests (history), removed [entries], and entries:
  [{id, path, restart, infmak, status, job_id, outcome, detail, failure,
    started_at, finished_at}] in queue order.

Entry status: pending | running | done | failed | skipped.  `done` means the
job ran to some outcome (the job's own: normal, stopped, error, ...);
`failed` means it never ran (refused at its start, or a node unreachable:
failure='nodes'); `skipped` means it was not run because the queue failed.
"""
from __future__ import absolute_import, division, print_function, unicode_literals

import os
import random
import time

from . import jobstate, sitecfg
from .jobstate import ensure_dir, read_json, short_host, write_json

QUEUES_DIR = 'queues'

# queue status
STARTING = 'starting'
RUNNING = 'running'
FINISHED = 'finished'
FAILED = 'failed'
ACTIVE = (STARTING, RUNNING)

# entry status
PENDING = 'pending'
E_RUNNING = 'running'
DONE = 'done'
E_FAILED = 'failed'
SKIPPED = 'skipped'

# failure kinds
NODES = 'nodes'          # node unreachable: fails the whole queue
REFUSED = 'refused'      # this entry could not start (no dyn.k, ...)

#: job outcomes that count as success in the queue view
OK_OUTCOMES = (jobstate.NORMAL, jobstate.STOPPED)

SETTING_FIELDS = ('nodes', 'version', 'memory', 'cleand')


def queue_dir(runlist):
    runlist = os.path.abspath(runlist)
    return os.path.join(os.path.dirname(runlist), jobstate.STATE_DIR, QUEUES_DIR,
                        os.path.basename(runlist))


def path(qdir, name):
    return os.path.join(qdir, name)


def read_queue(qdir):
    return read_json(path(qdir, 'queue.json'))


def write_queue(qdir, queue):
    write_json(path(qdir, 'queue.json'), queue)


def new_queue_id():
    return 'q%s-%04x' % (time.strftime('%Y%m%d-%H%M%S'), random.randint(0, 0xffff))


def entry_ok(entry):
    return entry.get('status') == DONE and entry.get('outcome') in OK_OUTCOMES


def result_text(entry):
    """(short status, result) as the queue view shows them."""
    status = entry.get('status')
    if status == PENDING:
        return '.', ''
    if status == E_RUNNING:
        return 'run', ''
    if status == SKIPPED:
        return 'skip', entry.get('detail') or 'queue failed'
    if status == E_FAILED:
        return 'FAIL', 'not started: %s' % (entry.get('detail') or '?')
    outcome = entry.get('outcome') or '?'
    text = {'error': 'error termination', 'normal': 'normal',
            'stopped': 'stopped (sw1.)'}.get(outcome, outcome)
    if outcome not in ('normal', 'stopped', 'error') and entry.get('detail'):
        text += ': ' + entry['detail']
    return ('ok' if entry_ok(entry) else 'FAIL'), text


def summary(queue):
    """'30 runs: 26 ok, 3 failed, 1 skipped' (only non-zero parts)."""
    entries = queue.get('entries') or []
    counts = [('ok', sum(1 for e in entries if entry_ok(e))),
              ('failed', sum(1 for e in entries
                             if e.get('status') in (DONE, E_FAILED) and not entry_ok(e))),
              ('skipped', sum(1 for e in entries if e.get('status') == SKIPPED)),
              ('running', sum(1 for e in entries if e.get('status') == E_RUNNING)),
              ('pending', sum(1 for e in entries if e.get('status') == PENDING))]
    parts = ['%d %s' % (n, name) for name, n in counts if n]
    return '%d run%s: %s' % (len(entries), '' if len(entries) == 1 else 's',
                             ', '.join(parts) or 'none')


def describe(queue):
    """One-word-ish state of a queue, as `spark ls` and the view show it."""
    status = queue.get('status')
    if status == FAILED:
        return 'FAILED: %s' % (queue.get('reason') or '?')
    if status == FINISHED:
        return 'finished' + (' (%s)' % queue['reason'] if queue.get('reason') else '')
    if queue.get('paused'):
        return 'pausing (after the current job)' if queue.get('current') else 'paused'
    return status or '?'


# ---------------------------------------------------------------------------
# requests (CLI/TUI -> queue runner)
# ---------------------------------------------------------------------------

def submit_request(qdir, action, **data):
    rdir = path(qdir, 'requests')
    ensure_dir(rdir)
    req_id = '%.6f-%s-%d-%04x' % (time.time(), short_host(), os.getpid(),
                                 random.randint(0, 0xffff))
    req = dict(data)
    req.update(id=req_id, action=action, host=short_host(),
               user=os.environ.get('USER', ''), time=time.time())
    write_json(os.path.join(rdir, req_id + '.json'), req)
    return req_id


def pending_requests(qdir):
    rdir = path(qdir, 'requests')
    try:
        names = sorted(n for n in os.listdir(rdir) if n.endswith('.json'))
    except OSError:
        return []
    return [(os.path.join(rdir, n), read_json(os.path.join(rdir, n)) or {}) for n in names]


def request_done(qdir, req_id):
    return not os.path.exists(path(qdir, os.path.join('requests', req_id + '.json')))


# ---------------------------------------------------------------------------
# per-user registry
# ---------------------------------------------------------------------------

def registry_dir():
    return os.path.join(sitecfg.user_dir(), QUEUES_DIR)


def register(queue_id, qdir, runlist):
    ensure_dir(registry_dir())
    write_json(os.path.join(registry_dir(), queue_id + '.json'),
               {'queue_id': queue_id, 'queue_dir': qdir, 'runlist': runlist,
                'host': short_host(), 'registered': time.time()})


def registered():
    """[(entry file, entry)]."""
    try:
        names = sorted(os.listdir(registry_dir()))
    except OSError:
        return []
    out = []
    for name in names:
        if name.endswith('.json'):
            full = os.path.join(registry_dir(), name)
            out.append((full, read_json(full) or {}))
    return out


def liveness(queue, lost_after=None, now=None):
    return jobstate.liveness(queue, lost_after, now, who='runner')


def is_live(queue, lost_after=None):
    """True if the queue is active and its runner is not known to be gone."""
    return bool(queue) and queue.get('status') in ACTIVE and \
        liveness(queue, lost_after) != jobstate.LOST


def active_queues(lost_after=None):
    """[(queue dir, queue)] of this user's queues whose runner is alive."""
    out = []
    for _, entry in registered():
        qdir = entry.get('queue_dir')
        queue = read_queue(qdir) if qdir else None
        if queue and queue.get('queue_id') == entry.get('queue_id') and \
                is_live(queue, lost_after):
            out.append((qdir, queue))
    return out


def holding_queue(run_dir, exclude=None, lost_after=None):
    """(queue dir, queue) of an active queue with run_dir among its entries
    that have not finished, else None."""
    for qdir, queue in active_queues(lost_after):
        if exclude and os.path.realpath(qdir) == os.path.realpath(exclude):
            continue
        for e in queue.get('entries') or []:
            if e.get('path') == run_dir and e.get('status') in (PENDING, E_RUNNING):
                return qdir, queue
    return None
