# -*- coding: utf-8 -*-
"""Files describing a detached job.

In the run directory (all under .spark/ except spark.log):

  .spark/job.json         what to run: written once by `spark run`
  .spark/state.json       live state: written only by the supervisor
  .spark/requests/*.json  stop/kill requests from the CLI (and later the TUI)
  .spark/supervisor.log   the supervisor's own event log
  .spark/license.log      output of kill_by_pid / lstc_qkill
  .spark/logs/<job>.log   spark.log of earlier jobs in this directory
  spark.log               mpirun / LS-DYNA output of the current job

Per user: ~/.spark/jobs/<job id>.json points at run directories, for
`spark ls`.

All JSON files are written atomically (temp file + rename) so readers on
any host never see a half-written file.
"""
from __future__ import absolute_import, division, print_function, unicode_literals

import errno
import json
import os
import random
import socket
import time

from . import sitecfg

STATE_DIR = '.spark'
LOG_NAME = 'spark.log'

# job status (state machine)
STARTING = 'starting'      # spawned, supervisor not yet running
WAITING = 'waiting'        # nodes busy, re-checking
RUNNING = 'running'        # mpirun running
STOPPING = 'stopping'      # sw1. written to d3kil, waiting for LS-DYNA
KILLING = 'killing'        # signals sent to mpirun's process group
FINISHED = 'finished'
ACTIVE = (STARTING, WAITING, RUNNING, STOPPING, KILLING)

# outcome of a finished job
NORMAL = 'normal'          # normal termination
STOPPED = 'stopped'        # normal termination after a sw1. stop request
ERROR = 'error'            # error termination or non-zero exit code
KILLED = 'killed'          # force kill
CANCELLED = 'cancelled'    # stopped while still waiting for nodes
FAILED = 'failed'          # never started (node unreachable, launch error...)
UNKNOWN = 'unknown'        # exit code 0 but no termination line found

# liveness of an active job's supervisor
ALIVE = 'alive'
LOST = 'lost'
UNVERIFIED = 'unverified'  # other host, heartbeat recent


def short_host():
    return socket.gethostname().split('.')[0]


def new_job_id():
    return '%s-%04x' % (time.strftime('%Y%m%d-%H%M%S'), random.randint(0, 0xffff))


def state_dir(run_dir):
    return os.path.join(run_dir, STATE_DIR)


def path(run_dir, name):
    return os.path.join(run_dir, STATE_DIR, name)


def ensure_dir(directory):
    try:
        os.makedirs(directory)
    except OSError as exc:
        if exc.errno != errno.EEXIST:
            raise


# ---------------------------------------------------------------------------
# atomic JSON
# ---------------------------------------------------------------------------

def write_json(target, obj):
    data = json.dumps(obj, indent=2, sort_keys=True)
    if not isinstance(data, bytes):
        data = data.encode('utf-8')
    tmp = '%s.tmp.%d.%04x' % (target, os.getpid(), random.randint(0, 0xffff))
    with open(tmp, 'wb') as fh:
        fh.write(data + b'\n')
        fh.flush()
        os.fsync(fh.fileno())
    os.rename(tmp, target)


def read_json(target):
    """Parsed JSON, or None if the file is missing or unreadable."""
    try:
        with open(target, 'rb') as fh:
            return json.loads(fh.read().decode('utf-8'))
    except (IOError, OSError, ValueError):
        return None


def read_state(run_dir):
    return read_json(path(run_dir, 'state.json'))


def write_state(run_dir, state):
    write_json(path(run_dir, 'state.json'), state)


def read_job(run_dir):
    return read_json(path(run_dir, 'job.json'))


# ---------------------------------------------------------------------------
# request queue (CLI/TUI -> supervisor)
# ---------------------------------------------------------------------------

def submit_request(run_dir, action):
    """Queue a request for the supervisor; returns its id."""
    qdir = path(run_dir, 'requests')
    ensure_dir(qdir)
    req_id = '%.6f-%s-%d-%04x' % (time.time(), short_host(), os.getpid(),
                                 random.randint(0, 0xffff))
    write_json(os.path.join(qdir, req_id + '.json'),
               {'id': req_id, 'action': action, 'host': short_host(),
                'user': os.environ.get('USER', ''), 'time': time.time()})
    return req_id


def pending_requests(run_dir):
    """[(file, request)] oldest first."""
    qdir = path(run_dir, 'requests')
    try:
        names = sorted(n for n in os.listdir(qdir) if n.endswith('.json'))
    except OSError:
        return []
    out = []
    for name in names:
        req = read_json(os.path.join(qdir, name))
        out.append((os.path.join(qdir, name), req or {}))
    return out


def request_done(run_dir, req_id):
    return not os.path.exists(path(run_dir, os.path.join('requests', req_id + '.json')))


# ---------------------------------------------------------------------------
# per-user job registry
# ---------------------------------------------------------------------------

def registry_dir():
    return os.path.join(sitecfg.user_dir(), 'jobs')


def register(job_id, run_dir):
    ensure_dir(registry_dir())
    write_json(os.path.join(registry_dir(), job_id + '.json'),
               {'job_id': job_id, 'run_dir': run_dir, 'host': short_host(),
                'registered': time.time()})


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


# ---------------------------------------------------------------------------
# liveness
# ---------------------------------------------------------------------------

def _proc_stat(pid):
    """(state letter, start time in clock ticks since boot) or None."""
    try:
        with open('/proc/%d/stat' % pid, 'rb') as fh:
            data = fh.read().decode('latin-1')
    except (IOError, OSError):
        return None
    # the command name (field 2) may contain spaces: split after the last ')'
    fields = data[data.rindex(')') + 2:].split()
    return fields[0], int(fields[19])


def proc_starttime(pid):
    """Start time of a local process (clock ticks since boot), or None."""
    stat = _proc_stat(pid)
    return stat[1] if stat else None


def same_process(pid, starttime):
    """True if pid is a live (non-zombie) process on this host and is the
    process recorded (same start time, so a reused pid does not count)."""
    if not pid:
        return False
    stat = _proc_stat(pid)
    if stat is None or stat[0] in ('Z', 'X'):
        return False
    return starttime is None or stat[1] == starttime


def liveness(state, lost_after=None, now=None, who='supervisor'):
    """ALIVE / LOST / UNVERIFIED for an active job's supervisor (or, with
    who='runner', a runlist's queue runner: same keys with that prefix)."""
    if state.get('host') == short_host():
        ok = same_process(state.get(who + '_pid'), state.get(who + '_starttime'))
        return ALIVE if ok else LOST
    if lost_after is None:
        lost_after = sitecfg.SETTING_DEFAULTS['lost_after']
    age = (now or time.time()) - (state.get('heartbeat') or 0)
    return UNVERIFIED if age < lost_after else LOST
