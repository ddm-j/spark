# -*- coding: utf-8 -*-
"""`spark queue ...`: look at and change a runlist queue.

Changes go to the queue runner as request files (qstate), so they work from
any host that sees the runlist's directory; the runner validates and applies
them and records a result, which is printed here.
"""
from __future__ import absolute_import, division, print_function, unicode_literals

import glob
import io
import os
import sys
import time

from . import jobstate, qstate, sitecfg
from .errors import SparkError
from .follow import describe as describe_job

ACK_TIMEOUT = 15.0


def _say(out, msg=''):
    out.write(msg + '\n')
    out.flush()


# ---------------------------------------------------------------------------
# which queue
# ---------------------------------------------------------------------------

def find_queue(runlist=None, cwd=None):
    """Queue directory for `-l RUNLIST`, else the one queue whose runlist is
    in the current directory, else the queue the current directory is a run
    of (the active one if there is one)."""
    if runlist:
        qdir = qstate.queue_dir(os.path.abspath(runlist))
        if not qstate.read_queue(qdir):
            raise SparkError('no queue has been started from %s' % os.path.abspath(runlist),
                             hint='Start one with "spark rl %s".' % runlist)
        return qdir
    cwd = cwd or os.getcwd()
    here = sorted(os.path.dirname(p) for p in glob.glob(os.path.join(
        cwd, jobstate.STATE_DIR, qstate.QUEUES_DIR, '*', 'queue.json')))
    if len(here) == 1:
        return here[0]
    if len(here) > 1:
        raise SparkError('several runlists here have queues: %s'
                         % ', '.join(os.path.basename(q) for q in here),
                         hint='Name one with -l RUNLIST.')
    run_dir = os.path.realpath(cwd)
    found = []
    for _, reg in qstate.registered():
        qdir = reg.get('queue_dir')
        queue = qstate.read_queue(qdir) if qdir else None
        if queue and any(e.get('path') == run_dir for e in queue.get('entries') or []):
            found.append((qstate.is_live(queue), queue.get('created_at') or 0, qdir))
    if found:
        return sorted(found)[-1][2]
    raise SparkError('no runlist queue here',
                     hint='Run this where the runlist file is, in one of its run '
                          'directories, or name it with -l RUNLIST.')


def load(qdir):
    queue = qstate.read_queue(qdir)
    if not queue:
        raise SparkError('cannot read the queue in %s' % qdir)
    return queue


# ---------------------------------------------------------------------------
# status
# ---------------------------------------------------------------------------

def _elapsed(seconds):
    seconds = int(max(0, seconds))
    h, rem = divmod(seconds, 3600)
    if h:
        return '%dh%02dm' % (h, rem // 60)
    return '%dm%02ds' % divmod(rem, 60)


def state_line(queue, settings=None):
    text = qstate.describe(queue)
    if queue.get('status') in qstate.ACTIVE and \
            qstate.liveness(queue, (settings or {}).get('lost_after')) == jobstate.LOST:
        text += ' (runner lost: "spark rl --resume %s" continues)' % queue.get('runlist')
    return text


def status(qdir, out=sys.stdout):
    from .runlist import describe_settings, flag_marks
    queue = load(qdir)
    entries = queue.get('entries') or []
    done = sum(1 for e in entries if e['status'] not in (qstate.PENDING, qstate.E_RUNNING))
    _say(out, 'runlist   %s' % queue.get('runlist'))
    _say(out, 'queue     %s  %s  (%d of %d)' % (queue.get('queue_id'), state_line(queue),
                                                 done, len(entries)))
    _say(out, 'settings  %s' % describe_settings(queue['settings']))
    for i, current in enumerate(qstate.running_entries(queue)):
        state = jobstate.read_state(current['path']) or {}
        _say(out, '%-9s #%d %s' % ('running' if i == 0 else '', entries.index(current) + 1,
                                   current['path']))
        _say(out, '          job %s %s, on %s' % (current.get('job_id'), describe_job(state),
                                                 qstate.node_names(qstate.entry_nodes(queue,
                                                                               current))))
    _say(out, '')
    now = time.time()
    rows = []
    for i, e in enumerate(entries, 1):
        st, result = qstate.result_text(e)
        wall = ''
        if e.get('wall') is not None:
            wall = _elapsed(e['wall'])
        elif e['status'] == qstate.E_RUNNING:
            state = jobstate.read_state(e['path']) or {}
            if state.get('started_at'):
                wall = _elapsed(now - state['started_at'])
            elif state.get('status') == jobstate.WAITING:
                result = 'waiting for nodes'
        result = qstate.with_nodes(result, e)
        rows.append(('%d' % i, st, flag_marks(e.get('restart'), e.get('infmak')), e['path'],
                     result, wall))
    header = ('#', 'St', 'R I', 'Path', 'Result', 'Wall')
    widths = [max(len(r[c]) for r in rows + [header]) for c in range(5)]
    fmt = '%%%ds  %%-%ds  %%-%ds  %%-%ds  %%-%ds  %%s' % tuple(widths)
    _say(out, (fmt % header).rstrip())
    for r in rows:
        _say(out, (fmt % r).rstrip())
    _say(out, '')
    _say(out, qstate.summary(queue))
    return 0


# ---------------------------------------------------------------------------
# requests
# ---------------------------------------------------------------------------

def request(qdir, action, out=sys.stdout, **data):
    queue = load(qdir)
    if queue.get('status') not in qstate.ACTIVE:
        raise SparkError('the queue is %s' % qstate.describe(queue),
                         hint='"spark rl --resume %s" continues it.' % queue.get('runlist'))
    if qstate.liveness(queue) == jobstate.LOST:
        raise SparkError('the queue runner (pid %s on %s) is gone'
                         % (queue.get('runner_pid'), queue.get('host')),
                         hint='"spark rl --resume %s" starts a new runner; the current job '
                              'is not affected.' % queue.get('runlist'))
    req_id = qstate.submit_request(qdir, action, **data)
    deadline = time.time() + ACK_TIMEOUT
    while time.time() < deadline:
        if qstate.request_done(qdir, req_id):
            queue = qstate.read_queue(qdir) or {}
            result = 'done'
            for r in queue.get('requests') or []:
                if r.get('id') == req_id:
                    result = r.get('result')
            _say(out, 'spark: %s' % result)
            return 1 if result.startswith('refused') else 0
        time.sleep(0.1)
    raise SparkError('the queue runner (pid %s on %s) did not pick up the request within %d s'
                     % (queue.get('runner_pid'), queue.get('host'), ACK_TIMEOUT),
                     hint='The request stays queued; check %s.'
                          % qstate.path(qdir, 'runner.log'))


def halt(qdir, assume_yes=False, kill=False, out=sys.stdout):
    queue = load(qdir)
    running = qstate.running_entries(queue)
    if running and not assume_yes and sys.stdin.isatty():
        what = ('job %s in %s' % (running[0].get('job_id'), running[0]['path'])
                if len(running) == 1 else
                'the %d running jobs (%s)' % (len(running),
                                              ', '.join(e['path'] for e in running)))
        out.write('%s %s and pause the queue? [y/N] '
                  % ('Force kill (no restart dump)' if kill else 'Stop (sw1.)', what))
        out.flush()
        if sys.stdin.readline().strip().lower() not in ('y', 'yes'):
            _say(out, 'not halted')
            return 1
    if kill:
        return request(qdir, 'halt', out, kill=True)
    return request(qdir, 'halt', out)


def export(qdir, target=None, out=sys.stdout):
    """The entries that have not run to an outcome, in queue order, as a
    plain runlist (one absolute path per line; rl reads it too)."""
    queue = load(qdir)
    paths = [e['path'] for e in queue.get('entries') or [] if e['status'] != qstate.DONE]
    text = ''.join(p + '\n' for p in paths)
    if target:
        with io.open(target, 'w', encoding='latin-1') as fh:
            fh.write(text)
        _say(out, 'spark: wrote %d path%s to %s' % (len(paths), '' if len(paths) == 1 else 's',
                                                   target))
    else:
        out.write(text)
        out.flush()
    return 0


# ---------------------------------------------------------------------------
# spark ls
# ---------------------------------------------------------------------------

def ls_rows(settings=None):
    """Rows for `spark ls`: this user's queues that are active, or ended
    within keep_finished_days."""
    settings = settings or sitecfg.load_settings()
    keep = settings['keep_finished_days'] * 86400
    now = time.time()
    rows = []
    for entry_path, reg in qstate.registered():
        qdir = reg.get('queue_dir')
        queue = qstate.read_queue(qdir) if qdir else None
        stale = queue is None or queue.get('queue_id') != reg.get('queue_id') or (
            queue.get('status') not in qstate.ACTIVE and
            now - (queue.get('finished_at') or now) > keep)
        if stale:
            try:
                os.remove(entry_path)
            except OSError:
                pass
            continue
        entries = queue.get('entries') or []
        done = sum(1 for e in entries if e['status'] not in (qstate.PENDING, qstate.E_RUNNING))
        rows.append((queue['queue_id'], state_line(queue, settings),
                     '%d/%d' % (done, len(entries)),
                     ','.join('%d' % n for n in qstate.queue_nodes(queue)),
                     queue.get('runlist', '?')))
    return rows
