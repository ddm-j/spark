# -*- coding: utf-8 -*-
"""The detached job supervisor (one per job).

`spark run` writes .spark/job.json and starts ``bin/spark _supervise DIR``
in a new session; that process forks once more and exits, so the
supervisor is an orphan with no controlling terminal: closing the terminal,
losing ssh or quitting screen cannot reach it or the job.

The supervisor is the ONLY process that signals mpirun or writes d3kil.
Everything else talks to it through .spark/requests/ (see jobstate).

Life of a job:  waiting (nodes busy) -> running -> [stopping | killing]
-> finished (normal | stopped | error | killed | cancelled | failed | unknown)
"""
from __future__ import absolute_import, division, print_function, unicode_literals

import errno
import os
import re
import signal
import subprocess
import sys
import time
import traceback

from . import cleanup, cluster, datarate, jobstate, license, parse_dyna, proc, sitecfg
from .jobstate import (CANCELLED, ERROR, FAILED, FINISHED, KILLED, KILLING, NORMAL,
                       RUNNING, STOPPED, STOPPING, UNKNOWN, WAITING)

TICK = 0.25
D3KIL = 'd3kil'
STOP_CONTENT = 'sw1.'
STATUS_CONTENT = 'file'
_NORMAL_RE = parse_dyna.NORMAL_RE
_ERROR_RE = parse_dyna.ERROR_RE
# printed by LS-DYNA when it ends on a d3kil stop, whoever wrote it (spark,
# or a user's `echo sw1. > d3kil`); swd. also writes a restart and stops
_SENSE_STOP_RE = parse_dyna.SENSE_STOP_RE
# Force kill = what users do at the terminal: Ctrl-C twice. Intel MPI's
# mpiexec passes the first SIGINT on to LS-DYNA, which then waits at an
# "enter sense switch:" prompt; the second SIGINT makes mpiexec abort the job
# ("Ctrl-C caught... cleaning up processes"). SIGTERM and SIGKILL follow
# only if mpirun is still alive after kill_grace.
KILL_SIGNALS = (signal.SIGINT, signal.SIGINT, signal.SIGTERM, signal.SIGKILL)
CTRL_C_GAP = 1.0   # seconds between the two SIGINTs


def kill_wait(stage, settings):
    """Seconds to wait after sending KILL_SIGNALS[stage]."""
    return CTRL_C_GAP if stage == 0 else settings['kill_grace']


def spark_bin():
    return os.path.join(sitecfg.PACKAGE_ROOT, 'bin', 'spark')


def spawn(run_dir):
    """Start the supervisor for the job described in run_dir/.spark/job.json."""
    log = open(jobstate.path(run_dir, 'supervisor.log'), 'ab')
    devnull = open(os.devnull)
    try:
        child = subprocess.Popen([sys.executable, spark_bin(), '_supervise', run_dir],
                                 cwd=run_dir, stdin=devnull, stdout=log, stderr=log,
                                 close_fds=True, preexec_fn=proc.detached_child)
        child.wait()         # the intermediate process exits right after forking
    finally:
        log.close()
        devnull.close()


def daemon_main(run_dir):
    """Entry point of `spark _supervise DIR` (already in its own session)."""
    if os.fork() > 0:
        os._exit(0)
    # Grandchild: not a session leader, so it can never acquire a terminal.
    signal.signal(signal.SIGHUP, signal.SIG_IGN)
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    os.chdir(run_dir)
    try:
        Supervisor(run_dir).run()
    except Exception:  # noqa: B902 - last resort, keep a record
        traceback.print_exc()
        sys.stdout.flush()
        os._exit(1)
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(0)


def classify(exit_code, log_tail, stop_requested, kill_requested):
    """Outcome of a finished mpirun."""
    if kill_requested:
        return KILLED
    if _ERROR_RE.search(log_tail) or exit_code != 0:
        return ERROR
    if _NORMAL_RE.search(log_tail):
        if stop_requested or _SENSE_STOP_RE.search(log_tail):
            return STOPPED
        return NORMAL
    return UNKNOWN


def read_tail(path, size=65536):
    try:
        with open(path, 'rb') as fh:
            fh.seek(0, 2)
            fh.seek(max(0, fh.tell() - size))
            return fh.read().decode('latin-1')
    except (IOError, OSError):
        return ''


def kill_group(pgid, sig):
    try:
        os.killpg(pgid, sig)
        return True
    except OSError as exc:
        if exc.errno == errno.ESRCH:
            return False
        raise


class Supervisor(object):
    def __init__(self, run_dir, settings=None):
        self.run_dir = run_dir
        self.job = jobstate.read_job(run_dir)
        if not self.job:
            raise RuntimeError('no readable .spark/job.json in %s' % run_dir)
        self.settings = settings or sitecfg.load_settings()
        self.state = jobstate.read_state(run_dir) or {}
        self.proc = None
        self.cancel = None              # reason, while waiting
        self.kill_stage = 0             # signals sent so far
        self.kill_next = 0.0
        self.d3kil_content = None       # what we last wrote to d3kil
        self.last_heartbeat = 0.0
        self.last_status_poll = 0.0
        self.last_data = 0.0
        self.data_samples = None
        self.next_node_check = 0.0
        self.term_received = False
        self.lock_fd = None

    # -- bookkeeping -----------------------------------------------------
    def log(self, msg):
        sys.stdout.write('%s [%d] %s\n' % (time.strftime('%Y-%m-%d %H:%M:%S'),
                                           os.getpid(), msg))
        sys.stdout.flush()

    def save(self, **changes):
        self.state.update(changes)
        self.state['heartbeat'] = self.last_heartbeat = time.time()
        jobstate.write_state(self.run_dir, self.state)

    def finish(self, outcome, detail='', **changes):
        self.log('finished: %s %s' % (outcome, detail))
        self.save(status=FINISHED, outcome=outcome, detail=detail,
                  finished_at=time.time(), **changes)

    def _lock(self):
        """One supervisor per run directory (flock works across NFS clients
        on Linux; if the filesystem refuses locks we carry on)."""
        import fcntl
        self.lock_fd = os.open(jobstate.path(self.run_dir, 'supervisor.lock'),
                               os.O_RDWR | os.O_CREAT, 0o644)
        try:
            fcntl.flock(self.lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except (IOError, OSError) as exc:
            if exc.errno in (errno.EAGAIN, errno.EACCES):
                return False
            self.log('warning: cannot lock supervisor.lock (%s); continuing' % exc)
        return True

    # -- main loop ---------------------------------------------------------
    def run(self):
        if not self._lock():
            self.log('another supervisor holds the lock for %s; exiting' % self.run_dir)
            return
        if self.state.get('job_id') != self.job['job_id'] or \
                self.state.get('status') != jobstate.STARTING:
            self.log('state.json does not belong to a starting job %s; exiting'
                     % self.job['job_id'])
            return
        signal.signal(signal.SIGTERM, self._on_term)
        self.log('supervising job %s in %s' % (self.job['job_id'], self.run_dir))
        self.save(status=WAITING, supervisor_pid=os.getpid(),
                  supervisor_starttime=jobstate.proc_starttime(os.getpid()),
                  host=jobstate.short_host(), waiting_on=[])
        errors = 0
        while self.state.get('status') != FINISHED:
            try:
                self.step()
                errors = 0
            except Exception:  # noqa: B902 - keep supervising whatever happens
                errors += 1
                self.log('error in supervisor loop:\n' + traceback.format_exc())
                if errors >= 20:
                    self.degraded()
                    return
            time.sleep(TICK)

    def step(self):
        now = time.time()
        self.handle_requests()
        if self.term_received:
            self.term_received = False
            self.apply('kill', 'SIGTERM received by the supervisor')
        status = self.state.get('status')
        if status == WAITING:
            self.step_waiting(now)
        elif status in (RUNNING, STOPPING, KILLING):
            rc = self.proc.poll()
            if rc is not None:
                self.on_exit(rc)
                return
            self.escalate_kill(now)
            self.status_poll(now)
            if now - self.last_data >= self.settings['data_poll']:
                self.sample_data(now)
        if self.state.get('status') != FINISHED and \
                now - self.last_heartbeat >= self.settings['heartbeat']:
            self.save()

    def _on_term(self, signum, frame):
        self.term_received = True

    # -- waiting for nodes -------------------------------------------------
    def step_waiting(self, now):
        if self.cancel:
            self.finish(CANCELLED, self.cancel)
            return
        if now < self.next_node_check:
            return
        statuses = cluster.query_nodes(self.job['config']['nodes'])
        dead = [s for s in statuses if s.state == cluster.UNREACHABLE]
        if dead:
            # failure='nodes' tells a runlist this is not about this run
            self.finish(FAILED, '; '.join(s.describe() for s in dead), failure='nodes',
                        dead_nodes=[s.node for s in dead])
            return
        busy = [s.describe() for s in statuses if s.state == cluster.BUSY]
        if busy:
            if busy != self.state.get('waiting_on'):
                self.log('waiting: ' + '; '.join(busy))
            self.save(waiting_on=busy)
            self.next_node_check = time.time() + self.settings['busy_retry']
            return
        self.clean()
        self.launch()

    def clean(self):
        if not self.job.get('cleanup'):
            return
        targets = cleanup.strict_targets(self.run_dir)
        failures = cleanup.remove(self.run_dir, targets)
        for name, err in failures:
            self.log('could not remove %s: %s' % (name, err))
        removed = [t for t in targets if t not in dict(failures)]
        self.log('cleanup removed %d entries: %s' % (len(removed), ' '.join(removed)))
        self.save(cleaned=removed)

    def launch(self):
        kill_path = os.path.join(self.run_dir, license.KILL_FILE)
        before = license.snapshot(kill_path)
        logf = open(os.path.join(self.run_dir, jobstate.LOG_NAME), 'ab')
        devnull = open(os.devnull)
        try:
            self.proc = subprocess.Popen(self.job['argv'], cwd=self.run_dir,
                                         stdin=devnull, stdout=logf,
                                         stderr=subprocess.STDOUT, close_fds=True,
                                         preexec_fn=proc.detached_child)
        except OSError as exc:
            self.finish(FAILED, 'cannot run %s: %s' % (self.job['argv'][0], exc.strerror))
            return
        finally:
            logf.close()
            devnull.close()
        pid = self.proc.pid
        self.log('launched mpirun pid %d: %s' % (pid, ' '.join(self.job['argv'])))
        self.save(status=RUNNING, started_at=time.time(), mpirun_pid=pid, mpirun_pgid=pid,
                  mpirun_starttime=jobstate.proc_starttime(pid),
                  kill_by_pid_before=list(before) if before else None, waiting_on=[])

    # -- requests ------------------------------------------------------------
    def handle_requests(self):
        for fpath, req in jobstate.pending_requests(self.run_dir):
            action = req.get('action')
            result = self.apply(action, 'requested by %s@%s' % (req.get('user', '?'),
                                                               req.get('host', '?')))
            self.log('request %s %s: %s' % (req.get('id'), action, result))
            history = self.state.get('requests') or []
            history.append({'id': req.get('id'), 'action': action, 'time': time.time(),
                            'user': req.get('user'), 'host': req.get('host'),
                            'result': result})
            self.save(requests=history[-20:])
            try:
                os.remove(fpath)
            except OSError:
                pass

    def apply(self, action, why):
        status = self.state.get('status')
        if action not in ('stop', 'kill'):
            return 'ignored: unknown request %s' % action
        if status == WAITING:
            self.cancel = 'cancelled while waiting for nodes (%s %s)' % (action, why)
            return 'cancelled (the job had not started)'
        if status == FINISHED:
            return 'ignored: job already finished'
        if action == 'stop':
            if status == STOPPING:
                return 'already stopping (sw1. was written to d3kil)'
            if status == KILLING:
                return 'ignored: job is being killed'
            self.write_d3kil(STOP_CONTENT)
            self.save(status=STOPPING, stop_requested_at=time.time())
            return 'sw1. written to d3kil; LS-DYNA checks it every 100 cycles'
        # kill
        if status == KILLING:
            self.kill_next = 0              # a second kill escalates at once
            return 'already being killed; escalating to the next signal'
        self.save(status=KILLING, kill_requested_at=time.time(), kill_reason=why)
        self.kill_next = 0
        self.escalate_kill(time.time())
        return ('Ctrl-C (SIGINT) sent to mpirun process group %d; the second follows '
                'in %g s' % (self.state['mpirun_pgid'], CTRL_C_GAP))

    def escalate_kill(self, now):
        if self.state.get('status') != KILLING or now < self.kill_next:
            return
        if self.kill_stage >= len(KILL_SIGNALS):
            return
        sig = KILL_SIGNALS[self.kill_stage]
        self.kill_next = now + kill_wait(self.kill_stage, self.settings)
        self.kill_stage += 1
        alive = kill_group(self.state['mpirun_pgid'], sig)
        self.log('sent signal %d to process group %d (%s)'
                 % (sig, self.state['mpirun_pgid'], 'ok' if alive else 'already gone'))
        self.save(kill_signals=(self.state.get('kill_signals') or []) + [sig])

    # -- d3kil ---------------------------------------------------------------
    def write_d3kil(self, content):
        target = os.path.join(self.run_dir, D3KIL)
        tmp = jobstate.path(self.run_dir, 'd3kil.tmp')
        with open(tmp, 'w') as fh:
            fh.write(content + '\n')
        os.rename(tmp, target)
        self.d3kil_content = content
        writes = (self.state.get('d3kil_writes') or []) + [[time.time(), content]]
        self.log('wrote %s to d3kil' % content)
        self.save(d3kil_writes=writes[-50:])

    def status_poll(self, now):
        interval = self.settings['status_poll']
        if not interval or self.state.get('status') != RUNNING:
            return
        if now - self.last_status_poll < interval:
            return
        self.last_status_poll = now
        if not os.path.exists(os.path.join(self.run_dir, D3KIL)):
            self.write_d3kil(STATUS_CONTENT)

    def remove_leftover_d3kil(self):
        """A d3kil we wrote that LS-DYNA never consumed would stop the NEXT
        run in this directory immediately: remove it."""
        target = os.path.join(self.run_dir, D3KIL)
        if self.d3kil_content is None or not os.path.exists(target):
            return
        try:
            with open(target) as fh:
                content = fh.read().strip()
        except (IOError, OSError):
            return
        if content == self.d3kil_content:
            os.remove(target)
            self.log('removed unconsumed d3kil (%s)' % content)

    # -- end of run ------------------------------------------------------------
    def on_exit(self, rc):
        exit_code = 128 - rc if rc < 0 else rc
        self.log('mpirun exited with code %d' % exit_code)
        self.remove_leftover_d3kil()
        before = self.state.get('kill_by_pid_before')
        msgs = license.cleanup(self.run_dir, tuple(before) if before else None,
                               jobstate.path(self.run_dir, 'license.log'))
        for m in msgs:
            self.log('license: ' + m)
        written = self.sample_data(time.time())
        tail = read_tail(os.path.join(self.run_dir, jobstate.LOG_NAME))
        outcome = classify(exit_code, tail, bool(self.state.get('stop_requested_at')),
                           bool(self.state.get('kill_requested_at')))
        detail = 'exit code %d' % exit_code
        if outcome == UNKNOWN:
            detail += '; no termination line found in spark.log'
        self.finish(outcome, detail, exit_code=exit_code, license=msgs, data_bytes=written)

    def sample_data(self, now):
        """Record (wall, problem time, bytes written) for the data projection
        (spark/datarate.py).  Returns the bytes, None if that failed."""
        self.last_data = now
        try:
            written = datarate.output_bytes(self.run_dir, self.state.get('started_at') or now)
            t = datarate.last_problem_time(os.path.join(self.run_dir, jobstate.LOG_NAME))
            self.data_samples = datarate.add_sample(self.run_dir, self.job.get('job_id'),
                                                    (now, t, written), self.data_samples)
            return written
        except Exception:  # noqa: B902  (never let this stop the job)
            self.log('data sample failed: %s' % traceback.format_exc().splitlines()[-1])
            return None

    def degraded(self):
        """The loop keeps failing: just wait for mpirun, then clean up."""
        self.log('too many errors; no longer accepting requests')
        if self.proc is not None:
            rc = self.proc.wait()
            try:
                self.on_exit(rc)
                return
            except Exception:  # noqa: B902
                self.log(traceback.format_exc())
        self.finish(ERROR if self.proc else FAILED, 'supervisor error (see .spark/supervisor.log)')
