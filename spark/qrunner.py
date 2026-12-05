# -*- coding: utf-8 -*-
"""The detached queue runner (one per runlist queue; docs/RUNLIST.md §3).

`spark rl` writes queue.json and starts ``bin/spark _runqueue QDIR`` the same
way `spark run -y` starts a job's supervisor: in its own session, forked
once more, with no terminal.

The runner starts each entry exactly like `spark run -y` (job.json + the
job's own supervisor) and waits for its outcome.  It never signals mpirun
or writes d3kil: to stop the current job it queues the same request
`spark stop` does.  It is the only process that writes queue.json; the CLI
(and later the queue view) talk to it through QDIR/requests/.

Runs on the same nodes go one at a time, in queue order.  A run with nodes
of its own (`spark queue nodes`) goes as soon as no run of this queue is on
those nodes, so runs on separate nodes go at the same time.  A run that
waits for its nodes holds its place: no later run may take any of them.

Whatever happens to one job, the queue goes on (like rl).  The user stops it
(pause, halt, end).  A node that is unreachable when a run is due to start
fails that run and skips the runs not started on that node; the other runs
go on, and the queue ends as failed once they are done.
"""
from __future__ import absolute_import, division, print_function, unicode_literals

import errno
import os
import signal
import subprocess
import sys
import time
import traceback

from . import cfgwrite, cluster, jobstate, launch, proc, qstate, registry, runlist, sitecfg
from .errors import SparkError

TICK = 0.5
LOCK_WAIT = 10.0


def spawn(qdir):
    from .supervisor import spark_bin
    log = open(qstate.path(qdir, 'runner.log'), 'ab')
    devnull = open(os.devnull)
    try:
        child = subprocess.Popen([sys.executable, spark_bin(), '_runqueue', qdir],
                                 cwd=qdir, stdin=devnull, stdout=log, stderr=log,
                                 close_fds=True, preexec_fn=proc.detached_child)
        child.wait()
    finally:
        log.close()
        devnull.close()


def daemon_main(qdir):
    if os.fork() > 0:
        os._exit(0)
    signal.signal(signal.SIGHUP, signal.SIG_IGN)
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    os.chdir(qdir)
    try:
        Runner(qdir).run()
    except Exception:  # noqa: B902 - last resort, keep a record
        traceback.print_exc()
        sys.stdout.flush()
        os._exit(1)
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(0)


class Runner(object):
    def __init__(self, qdir, settings=None):
        self.qdir = qdir
        self.queue = qstate.read_queue(qdir)
        if not self.queue:
            raise RuntimeError('no readable queue.json in %s' % qdir)
        qstate.normalize(self.queue)
        self.settings = settings or sitecfg.load_settings()
        self.reg = registry.load()
        self.last_heartbeat = 0.0
        self.lock_fd = None
        self.term_received = False

    # -- bookkeeping -----------------------------------------------------
    def log(self, msg):
        sys.stdout.write('%s [%d] %s\n' % (time.strftime('%Y-%m-%d %H:%M:%S'),
                                           os.getpid(), msg))
        sys.stdout.flush()

    def save(self, **changes):
        self.queue.update(changes)
        self.queue['heartbeat'] = self.last_heartbeat = time.time()
        qstate.write_queue(self.qdir, self.queue)

    @property
    def entries(self):
        return self.queue['entries']

    def entry(self, entry_id):
        for e in self.entries:
            if e['id'] == entry_id:
                return e
        return None

    def number(self, entry):
        return self.entries.index(entry) + 1

    def pending(self):
        return [e for e in self.entries if e['status'] == qstate.PENDING]

    def running(self):
        return qstate.running_entries(self.queue)

    def nodes(self, entry):
        return set(qstate.entry_nodes(self.queue, entry))

    def settle(self, entry):
        """Move an entry that has just left `pending` to right after the
        runs that are not pending, so the pending runs stay together at the
        bottom (a run on its own nodes can start before earlier ones)."""
        self.entries.remove(entry)
        self.entries.insert(self._first_movable(), entry)

    def finish(self, status, reason=None):
        self.log('queue %s: %s (%s)' % (status, reason or '-', qstate.summary(self.queue)))
        self.save(status=status, reason=reason, finished_at=time.time())

    def _lock(self):
        import fcntl
        self.lock_fd = os.open(qstate.path(self.qdir, 'runner.lock'),
                               os.O_RDWR | os.O_CREAT, 0o644)
        # a runner that just ended may still be exiting (resume right after
        # the end of a queue): wait for it a little
        deadline = time.time() + LOCK_WAIT
        while True:
            try:
                fcntl.flock(self.lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return True
            except (IOError, OSError) as exc:
                if exc.errno not in (errno.EAGAIN, errno.EACCES):
                    self.log('warning: cannot lock runner.lock (%s); continuing' % exc)
                    return True
                if time.time() >= deadline:
                    return False
                time.sleep(0.1)

    # -- main loop ---------------------------------------------------------
    def run(self):
        if not self._lock():
            self.log('another runner holds the lock for %s; exiting' % self.qdir)
            return
        if self.queue.get('status') != qstate.STARTING:
            self.log('queue %s is %s, not starting; exiting'
                     % (self.queue.get('queue_id'), self.queue.get('status')))
            return
        signal.signal(signal.SIGTERM, self._on_term)
        self.log('running queue %s from %s' % (self.queue['queue_id'], self.queue['runlist']))
        self.save(status=qstate.RUNNING, runner_pid=os.getpid(),
                  runner_starttime=jobstate.proc_starttime(os.getpid()),
                  host=jobstate.short_host())
        errors = 0
        while self.queue.get('status') == qstate.RUNNING:
            try:
                self.step()
                errors = 0
            except Exception:  # noqa: B902 - keep going whatever happens
                errors += 1
                self.log('error in runner loop:\n' + traceback.format_exc())
                if errors >= 20:
                    self.finish(qstate.FAILED, 'runner error (see runner.log)')
                    return
            if self.queue.get('status') == qstate.RUNNING:
                time.sleep(TICK)

    def _on_term(self, signum, frame):
        self.term_received = True

    def step(self):
        self.handle_requests()
        if self.term_received:
            # the running jobs keep going under their own supervisors;
            # spark rl --resume takes them over
            self.term_received = False
            self.save(paused=True)
            self.finish(qstate.FINISHED, 'runner terminated (SIGTERM)')
            return
        for entry in self.running():
            self.watch(entry)
        if self.queue.get('status') != qstate.RUNNING:
            return
        if not self.running() and not self.pending():
            if self.queue.get('node_failure'):
                self.finish(qstate.FAILED, self.queue['node_failure'])
            else:
                self.finish(qstate.FINISHED)
            return
        if not self.queue.get('paused'):
            self.start_ready()
        if self.queue.get('status') == qstate.RUNNING and \
                time.time() - self.last_heartbeat >= self.settings['heartbeat']:
            self.save()

    def start_ready(self):
        """Start every pending run whose nodes are free of this queue's
        runs, in queue order.  A run that has to wait reserves its nodes, so
        later runs cannot keep it waiting for ever."""
        taken = set()
        queue_lane = False          # a run on the queue's nodes is going or waits
        for e in self.running():
            taken |= self.nodes(e)
            queue_lane = queue_lane or not e.get('nodes')
        for entry in list(self.pending()):
            if self.queue.get('status') != qstate.RUNNING or self.queue.get('paused'):
                return
            if entry['status'] != qstate.PENDING:      # skipped by a node failure
                continue
            nodes = self.nodes(entry)
            own = bool(entry.get('nodes'))
            if nodes & taken or (queue_lane and not own):
                taken |= nodes              # it waits, and holds its place
                queue_lane = queue_lane or not own
                continue
            self.start_entry(entry)
            if entry['status'] == qstate.E_RUNNING:
                taken |= nodes
                queue_lane = queue_lane or not own

    # -- one entry ---------------------------------------------------------
    def start_entry(self, entry):
        run_dir = entry['path']
        settings = qstate.entry_settings(self.queue['settings'], entry)
        template = runlist.template_path(self.reg)
        chk = runlist.check_entry(run_dir, settings, self.reg, entry.get('restart', False),
                                  entry.get('infmak', False), template, self.qdir)
        if not chk.ok:
            self.fail_entry(entry, '; '.join(chk.problems), qstate.REFUSED)
            return
        statuses = cluster.query_nodes(settings['nodes'])
        dead = [s for s in statuses if s.state == cluster.UNREACHABLE]
        if dead:
            self.fail_on_nodes(entry, [s.node for s in dead],
                               '; '.join(s.describe() for s in dead))
            return
        self.settle(entry)
        n, total = self.number(entry), len(self.entries)
        conf = runlist.run_config(settings, entry.get('restart', False),
                                  entry.get('infmak', False))
        try:
            how = cfgwrite.save(run_dir, conf, template)
            launch.check_no_active_job(run_dir)
            plan = launch.prepare(run_dir)
            if plan.conf != conf:
                raise SparkError('runjob.cfg does not read back as the queue settings')
            job_id, _ = launch.submit(run_dir, plan, conf.cleand and not conf.restart,
                                      queue={'queue_dir': self.qdir,
                                             'queue_id': self.queue['queue_id'],
                                             'runlist': self.queue['runlist'],
                                             'entry': entry['id'], 'number': n,
                                             'total': total})
        except SparkError as exc:
            self.fail_entry(entry, exc.message, qstate.REFUSED)
            return
        self.log('#%d %s: runjob.cfg %s; job %s started on %s'
                 % (n, run_dir, how, job_id,
                    ' '.join(sitecfg.hostname(x) for x in settings['nodes'])))
        entry.update(status=qstate.E_RUNNING, job_id=job_id, started_at=time.time(),
                     ran_on=list(settings['nodes']))
        self.queue['running'] = qstate.running_ids(self.queue) + [entry['id']]
        self.save()

    def _not_running(self, entry):
        self.queue['running'] = [i for i in qstate.running_ids(self.queue)
                                 if i != entry['id']]

    def fail_entry(self, entry, why, kind):
        self.log('#%d %s: not started: %s' % (self.number(entry), entry['path'], why))
        entry.update(status=qstate.E_FAILED, detail=why, failure=kind,
                     finished_at=time.time())
        self._not_running(entry)
        self.settle(entry)
        self.save()

    def fail_on_nodes(self, entry, dead, why):
        """Nodes are unreachable: a facilities problem or a resource
        conflict, not a problem with this run.  The run fails, and the runs
        not started that need any of those nodes are skipped; the others go
        on (docs/RUNLIST.md §6.2)."""
        self.fail_entry(entry, why, qstate.NODES)
        dead = set(dead) or self.nodes(entry)
        skipped = 0
        for e in self.pending():
            if self.nodes(e) & dead:
                e.update(status=qstate.SKIPPED, detail='%s' % why)
                self.settle(e)
                skipped += 1
        self.log('%s: %d run%s on %s skipped' % (why, skipped, '' if skipped == 1 else 's',
                                                   ' '.join(sitecfg.hostname(n)
                                                            for n in sorted(dead))))
        self.save(node_failure=why)

    def watch(self, entry):
        state = jobstate.read_state(entry['path']) or {}
        if state.get('job_id') != entry.get('job_id'):
            self.end_entry(entry, jobstate.UNKNOWN, 'the job record was replaced (%s)'
                           % (state.get('job_id') or 'missing'), state)
            return
        if state.get('status') == jobstate.FINISHED:
            if state.get('outcome') == jobstate.FAILED and state.get('failure') == qstate.NODES:
                self.fail_on_nodes(entry, state.get('dead_nodes') or self.nodes(entry),
                                   state.get('detail') or 'node unreachable')
                return
            self.end_entry(entry, state.get('outcome'), state.get('detail'), state)
            return
        if state.get('status') in jobstate.ACTIVE and state.get('status') != jobstate.STARTING \
                and jobstate.liveness(state, self.settings['lost_after']) == jobstate.LOST:
            self.end_entry(entry, jobstate.UNKNOWN, 'its supervisor was lost; check with '
                           '"spark ls" and "spark kill %s"' % entry['path'], state)

    def end_entry(self, entry, outcome, detail, state):
        start = state.get('started_at') or entry.get('started_at')
        end = state.get('finished_at') or time.time()
        self.log('#%d %s: %s (%s)' % (self.number(entry), entry['path'], outcome, detail))
        entry.update(status=qstate.DONE, outcome=outcome, detail=detail,
                     ran_from=state.get('started_at'), finished_at=end,
                     wall=(end - start) if state.get('started_at') else None,
                     data=state.get('data_bytes'))
        self._not_running(entry)
        self.save()

    # -- requests ------------------------------------------------------------
    def handle_requests(self):
        for fpath, req in qstate.pending_requests(self.qdir):
            action = req.get('action')
            try:
                result = self.apply(action, req)
            except SparkError as exc:
                result = 'refused: %s' % exc.message
            self.log('request %s %s: %s' % (req.get('id'), action, result))
            history = self.queue.get('requests') or []
            history.append({'id': req.get('id'), 'action': action, 'time': time.time(),
                            'user': req.get('user'), 'host': req.get('host'),
                            'result': result})
            self.save(requests=history[-50:])
            try:
                os.remove(fpath)
            except OSError:
                pass

    def apply(self, action, req):
        handler = getattr(self, 'do_' + (action or ''), None)
        if handler is None:
            return 'refused: unknown request %s' % action
        if self.queue.get('status') != qstate.RUNNING:
            return 'refused: the queue is %s' % qstate.describe(self.queue)
        return handler(req)

    def do_pause(self, req):
        if self.queue.get('paused'):
            return 'already paused'
        self.save(paused=True)
        n = len(self.running())
        if n:
            return ('pausing: the %s to %s end, then the queue waits'
                    % ('current job runs' if n == 1 else '%d running jobs run' % n,
                       'its' if n == 1 else 'their'))
        return 'paused'

    def do_resume(self, req):
        if not self.queue.get('paused'):
            return 'not paused'
        self.save(paused=False)
        return 'resumed'

    def do_halt(self, req):
        self.save(paused=True)
        running = self.running()
        if not running:
            return 'paused (no job was running)'
        how = 'kill' if req.get('kill') else 'stop'
        for entry in running:
            jobstate.submit_request(entry['path'], how)
        what = 'kill' if how == 'kill' else 'stop (sw1.)'
        if len(running) == 1:
            return ('%s sent to job %s in %s; the queue pauses when it ends'
                    % (what, running[0].get('job_id'), running[0]['path']))
        return ('%s sent to the %d running jobs (%s); the queue pauses when they end'
                % (what, len(running), ', '.join('#%d' % self.number(e) for e in running)))

    def do_end(self, req):
        if self.running():
            raise SparkError('a job is running; pause or halt the queue first, and end '
                             'it once that job is over')
        self.finish(qstate.FINISHED, 'ended by %s' % req.get('user', '?'))
        return 'queue ended; %d run%s left pending (spark rl --resume continues)' % (
            len(self.pending()), '' if len(self.pending()) == 1 else 's')

    # editing entries that have not started
    def _find(self, ref):
        """ref: 1-based number (int or digits) or a path."""
        text = '%s' % ref
        if text.isdigit():
            n = int(text)
            if not 1 <= n <= len(self.entries):
                raise SparkError('there is no entry %d (the queue has %d)'
                                 % (n, len(self.entries)))
            return self.entries[n - 1]
        full = runlist.resolve_path(text, os.path.dirname(self.queue['runlist']))
        for e in self.entries:
            if e['path'] == full:
                return e
        raise SparkError('%s is not in the queue' % full)

    def _pending_entry(self, ref):
        e = self._find(ref)
        if e['status'] != qstate.PENDING:
            raise SparkError('#%d %s has %s; only runs that have not started can change'
                             % (self.number(e), e['path'], {
                                 qstate.E_RUNNING: 'started', qstate.DONE: 'finished',
                             }.get(e['status'], e['status'])))
        return e

    def _first_movable(self):
        """Index of the first position a pending entry may take."""
        last = -1
        for i, e in enumerate(self.entries):
            if e['status'] != qstate.PENDING:
                last = i
        return last + 1

    def _position(self, at):
        lo, hi = self._first_movable(), len(self.entries)
        if at is None:
            return hi
        index = int(at) - 1
        if not lo <= index <= hi:
            raise SparkError('position %s is outside the runs that have not started (%d-%d)'
                             % (at, lo + 1, hi + 1))
        return index

    def _check(self, run_dir, restart, infmak, settings=None):
        chk = runlist.check_entry(run_dir, settings or self.queue['settings'], self.reg,
                                  restart, infmak, runlist.template_path(self.reg), self.qdir)
        if not chk.ok:
            raise SparkError('%s: %s' % (run_dir, '; '.join(chk.problems)))
        return chk

    def do_add(self, req):
        run_dir = runlist.resolve_path(req.get('path') or '',
                                       os.path.dirname(self.queue['runlist']))
        if any(e['path'] == run_dir and e['status'] in (qstate.PENDING, qstate.E_RUNNING)
               for e in self.entries):
            raise SparkError('%s is already in the queue' % run_dir)
        restart, infmak = bool(req.get('restart')), bool(req.get('infmak'))
        chk = self._check(run_dir, restart, infmak)
        index = self._position(req.get('at'))
        entry = {'id': self.queue['next_id'], 'path': run_dir, 'restart': restart,
                 'infmak': infmak, 'status': qstate.PENDING}
        self.entries.insert(index, entry)
        self.save(next_id=self.queue['next_id'] + 1)
        note = ' (cleanup will delete %d d3plot file%s)' % (
            len(chk.results), '' if len(chk.results) == 1 else 's') if chk.results else ''
        return 'added %s as #%d%s' % (run_dir, index + 1, note)

    def do_rm(self, req):
        e = self._pending_entry(req.get('entry'))
        n = self.number(e)
        self.entries.remove(e)
        e['removed_at'] = time.time()
        self.queue.setdefault('removed', []).append(e)
        self.save()
        return 'removed #%d %s' % (n, e['path'])

    def do_mv(self, req):
        e = self._pending_entry(req.get('entry'))
        lo, hi = self._first_movable(), len(self.entries) - 1
        index = int(req.get('to')) - 1
        if not lo <= index <= hi:
            raise SparkError('position %s is outside the runs that have not started (%d-%d)'
                             % (req.get('to'), lo + 1, hi + 1))
        self.entries.remove(e)
        self.entries.insert(index, e)
        self.save()
        return 'moved %s to #%d' % (e['path'], index + 1)

    def do_flags(self, req):
        e = self._pending_entry(req.get('entry'))
        restart = e.get('restart', False) if req.get('restart') is None else bool(req['restart'])
        infmak = e.get('infmak', False) if req.get('infmak') is None else bool(req['infmak'])
        self._check(e['path'], restart, infmak,
                    qstate.entry_settings(self.queue['settings'], e))
        e.update(restart=restart, infmak=infmak)
        self.save()
        return '#%d %s: restart %s, infmak %s' % (self.number(e), e['path'],
                                                  'Y' if restart else 'N',
                                                  'Y' if infmak else 'N')

    def do_nodes(self, req):
        """Run an entry on nodes of its own (req['nodes']), or on the
        queue's again (req['nodes'] empty)."""
        e = self._pending_entry(req.get('entry'))
        nodes = sorted(set(int(n) for n in req.get('nodes') or []))
        if nodes == sorted(self.queue['settings']['nodes']):
            nodes = []
        trial = dict(e, nodes=nodes or None)
        settings = qstate.entry_settings(self.queue['settings'], trial)
        runlist.check_settings(settings, self.reg)
        self._check(e['path'], e.get('restart', False), e.get('infmak', False), settings)
        e['nodes'] = nodes or None
        self.save()
        where = ' '.join(sitecfg.hostname(n) for n in (nodes or self.queue['settings']['nodes']))
        return '#%d %s: on %s%s' % (self.number(e), e['path'], where,
                                    '' if nodes else " (the queue's nodes)")

    def do_retry(self, req):
        """Runs failed or skipped on a node go back to pending (once the node
        is back), without waiting for the rest of the queue."""
        again = [e for e in self.entries if e['status'] == qstate.SKIPPED or
                 (e['status'] == qstate.E_FAILED and e.get('failure') == qstate.NODES)]
        if not again:
            return 'no runs failed or were skipped on a node'
        problems = []
        for e in again:
            try:
                self._check(e['path'], e.get('restart', False), e.get('infmak', False),
                            qstate.entry_settings(self.queue['settings'], e))
            except SparkError as exc:
                problems.append(exc.message)
        if problems:
            raise SparkError('; '.join(problems))
        moved = sorted(again, key=self.number)
        for e in moved:
            qstate.reset_entry(e)
            self.entries.remove(e)
        lo = self._first_movable()
        self.entries[lo:lo] = moved
        self.save(node_failure=None)
        return '%d run%s back in the queue: %s' % (
            len(moved), '' if len(moved) == 1 else 's',
            ', '.join('#%d' % self.number(e) for e in moved))

    def do_settings(self, req):
        new = dict(self.queue['settings'])
        for f in qstate.SETTING_FIELDS:
            if req.get(f) is not None:
                new[f] = req[f]
        new['nodes'] = sorted(new['nodes'])
        runlist.check_settings(new, self.reg)
        problems = []
        for e in self.pending():
            try:
                self._check(e['path'], e.get('restart', False), e.get('infmak', False),
                            qstate.entry_settings(new, e))
            except SparkError as exc:
                problems.append('#%d %s' % (self.number(e), exc.message))
        if problems:
            raise SparkError('not valid for every run that has not started: %s'
                             % '; '.join(problems))
        self.save(settings=new)
        return 'settings for the runs that have not started: %s' % runlist.describe_settings(new)

