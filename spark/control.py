# -*- coding: utf-8 -*-
"""`spark ls`, `spark stop`, `spark kill`.

Requests go to the job's supervisor through .spark/requests/ (shared
filesystem), so they work from any host.  Only if the supervisor is gone
does `spark kill` signal mpirun itself, and only on the host that runs it.
"""
from __future__ import absolute_import, division, print_function, unicode_literals

import os
import sys
import time

from . import jobstate, license, sitecfg
from .errors import SparkError
from .follow import describe
from .supervisor import KILL_SIGNALS, kill_group, kill_wait

ACK_TIMEOUT = 15.0


def _say(out, msg=''):
    out.write(msg + '\n')
    out.flush()


def _confirm(question, assume_yes):
    if assume_yes or not sys.stdin.isatty():
        return True
    sys.stdout.write('%s [y/N] ' % question)
    sys.stdout.flush()
    answer = sys.stdin.readline().strip().lower()
    return answer in ('y', 'yes')


def load_active(run_dir):
    state = jobstate.read_state(run_dir)
    if not state:
        raise SparkError('no spark job in %s' % run_dir)
    if state.get('status') not in jobstate.ACTIVE:
        raise SparkError('job %s is not running (%s)' % (state.get('job_id'), describe(state)))
    return state


def _wait_ack(run_dir, req_id, timeout=ACK_TIMEOUT):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if jobstate.request_done(run_dir, req_id):
            state = jobstate.read_state(run_dir) or {}
            for r in state.get('requests') or []:
                if r.get('id') == req_id:
                    return r.get('result')
            return 'done'
        time.sleep(0.1)
    return None


def _no_ack(state):
    return SparkError('the supervisor (pid %s on %s) did not pick up the request within %d s'
                      % (state.get('supervisor_pid'), state.get('host'), ACK_TIMEOUT),
                      hint='The request stays queued in .spark/requests/.  Check '
                           '.spark/supervisor.log.')


def stop(run_dir, assume_yes=False, out=sys.stdout):
    state = load_active(run_dir)
    if jobstate.liveness(state) == jobstate.LOST:
        raise SparkError('the supervisor of job %s is gone; cannot send a graceful stop'
                         % state.get('job_id'),
                         hint='Use "spark kill" to end the job and release the license, or '
                              'write the stop yourself: echo "sw1." > d3kil')
    if not _confirm('Gracefully stop job %s (sw1.)?' % state.get('job_id'), assume_yes):
        _say(out, 'not stopped')
        return 1
    req = jobstate.submit_request(run_dir, 'stop')
    result = _wait_ack(run_dir, req)
    if result is None:
        raise _no_ack(state)
    _say(out, 'spark: %s' % result)
    return 0


def kill(run_dir, assume_yes=False, out=sys.stdout, settings=None):
    settings = settings or sitecfg.load_settings()
    state = load_active(run_dir)
    if not _confirm('Force kill job %s?' % state.get('job_id'), assume_yes):
        _say(out, 'not killed')
        return 1
    if jobstate.liveness(state, settings['lost_after']) == jobstate.LOST:
        return _kill_orphan(run_dir, state, settings, out)
    req = jobstate.submit_request(run_dir, 'kill')
    result = _wait_ack(run_dir, req)
    if result is None:
        raise _no_ack(state)
    _say(out, 'spark: %s' % result)
    limit = time.time() + settings['kill_grace'] * len(KILL_SIGNALS) + 60
    while time.time() < limit:
        state = jobstate.read_state(run_dir) or state
        if state.get('status') == jobstate.FINISHED:
            _say(out, 'spark: job %s %s' % (state.get('job_id'), describe(state)))
            for msg in state.get('license') or []:
                _say(out, 'spark: license: %s' % msg)
            return 0
        time.sleep(0.2)
    _say(out, 'spark: kill is still in progress; see "spark ls"')
    return 1


def _kill_orphan(run_dir, state, settings, out):
    """Supervisor gone: kill mpirun ourselves (same host only), clean up the
    license and close the job record."""
    pid, pgid = state.get('mpirun_pid'), state.get('mpirun_pgid')
    here = jobstate.short_host()
    if pid and state.get('host') != here:
        raise SparkError('job %s was started on %s and its supervisor is gone; signals '
                         'only work on that host' % (state.get('job_id'), state.get('host')),
                         hint='Run "spark kill" on %s (ssh %s, cd %s).'
                              % (state.get('host'), state.get('host'), run_dir))
    _say(out, 'spark: the supervisor of job %s is gone; killing directly' % state.get('job_id'))
    killed = False
    if pid and jobstate.same_process(pid, state.get('mpirun_starttime')):
        for stage, sig in enumerate(KILL_SIGNALS):
            if not kill_group(pgid, sig):
                break
            _say(out, 'spark: sent signal %d to process group %d' % (sig, pgid))
            killed = True
            deadline = time.time() + kill_wait(stage, settings)
            while time.time() < deadline and \
                    jobstate.same_process(pid, state.get('mpirun_starttime')):
                time.sleep(0.2)
            if not jobstate.same_process(pid, state.get('mpirun_starttime')):
                break
    msgs = []
    if pid:
        before = state.get('kill_by_pid_before')
        msgs = license.cleanup(run_dir, tuple(before) if before else None,
                               jobstate.path(run_dir, 'license.log'))
        for m in msgs:
            _say(out, 'spark: license: ' + m)
    state.update(status=jobstate.FINISHED, finished_at=time.time(),
                 outcome=jobstate.KILLED if killed else jobstate.FAILED,
                 detail='supervisor lost; %s by spark kill on %s'
                        % ('killed' if killed else 'closed', here),
                 license=msgs)
    jobstate.write_state(run_dir, state)
    _say(out, 'spark: job %s %s' % (state.get('job_id'), describe(state)))
    return 0


def _elapsed(seconds):
    seconds = int(max(0, seconds))
    h, rem = divmod(seconds, 3600)
    return '%d:%02d:%02d' % (h, rem // 60, rem % 60)


def ls(out=sys.stdout, settings=None):
    settings = settings or sitecfg.load_settings()
    keep = settings['keep_finished_days'] * 86400
    now = time.time()
    rows = []
    for entry_path, entry in jobstate.registered():
        run_dir = entry.get('run_dir') or ''
        state = jobstate.read_state(run_dir) if run_dir else None
        replaced = state is not None and state.get('job_id') != entry.get('job_id')
        gone = not os.path.isdir(run_dir) or (state is None and os.path.isdir(run_dir))
        old = state is not None and state.get('status') == jobstate.FINISHED and \
            now - (state.get('finished_at') or now) > keep
        if replaced or gone or old:
            try:
                os.remove(entry_path)
            except OSError:
                pass
            continue
        status = state.get('status')
        if status in jobstate.ACTIVE and status != jobstate.STARTING:
            live = jobstate.liveness(state, settings['lost_after'])
            if live == jobstate.LOST:
                status += ' (supervisor lost)'
        if status == jobstate.FINISHED:
            status = state.get('outcome') or 'finished'
        conf = state.get('config') or {}
        start = state.get('started_at') or state.get('created_at') or now
        end = state.get('finished_at') or now
        rows.append((state.get('job_id', '?'), status,
                     ','.join('%d' % n for n in conf.get('nodes', [])),
                     conf.get('version', '?'),
                     time.strftime('%m-%d %H:%M', time.localtime(start)),
                     _elapsed(end - start) if state.get('started_at') else '-',
                     run_dir))
    from .qcontrol import ls_rows
    queues = ls_rows(settings)
    if not rows:
        _say(out, 'no spark jobs')
    else:
        header = ('JOB', 'STATE', 'NODES', 'VERSION', 'STARTED', 'ELAPSED', 'DIRECTORY')
        widths = [max(len(r[i]) for r in rows + [header]) for i in range(6)]
        fmt = '  '.join('%%-%ds' % w for w in widths) + '  %s'
        _say(out, fmt % header)
        for r in sorted(rows, key=lambda r: r[0]):
            _say(out, fmt % r)
    if queues:
        _say(out, '')
        header = ('QUEUE', 'STATE', 'DONE', 'NODES', 'RUNLIST')
        widths = [max(len(r[i]) for r in queues + [header]) for i in range(4)]
        fmt = '  '.join('%%-%ds' % w for w in widths) + '  %s'
        _say(out, fmt % header)
        for r in sorted(queues, key=lambda r: r[0]):
            _say(out, fmt % r)
    return 0
