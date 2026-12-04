# -*- coding: utf-8 -*-
"""`spark run -y`: detached run under a supervisor.

Reads runjob.cfg with the strict parser (missing keys from the defaults
files), checks everything, writes .spark/job.json and the initial
state.json, starts the supervisor and (unless --detach) follows the job.
"""
from __future__ import absolute_import, division, print_function, unicode_literals

import os
import shutil
import sys
import time

from . import (cfg, cleanup, cluster, command, defaults, follow, jobstate, preflight, registry,
               sitecfg, supervisor)
from .errors import ClusterError, ConfigError, SparkError

HANDSHAKE_TIMEOUT = 20.0


class Plan(object):
    def __init__(self, cwd, conf, provenance, version, line, argv, warnings):
        self.cwd = cwd
        self.conf = conf
        self.provenance = provenance
        self.version = version
        self.line = line
        self.argv = argv
        self.warnings = warnings


def prepare(cwd, cfg_path=None):
    """cfg_path: read this instead of ./runjob.cfg (a dry run in a directory
    without one reads the default it would copy)."""
    reg = registry.load()
    cfg_path = cfg_path or os.path.join(cwd, 'runjob.cfg')
    conf, prov = cfg.load_layered(cfg_path, reg)
    version = reg.get(conf.version)
    command.check_legacy_path(cwd)
    line = command.build_legacy_line(conf, version, cwd)
    argv = command.legacy_argv(line, max_len=None)
    preflight.check_run_files(cwd, conf)

    warnings = preflight.binary_warnings(version)
    for field in cfg.FIELDS:
        if prov[field] != cfg_path:
            warnings.append('%s = %s comes from %s' % (field, getattr(conf, field),
                                                       prov[field]))
    if os.path.isfile(cfg_path):
        try:
            legacy = cfg.load_legacy(cfg_path)
            diff = [f for f in cfg.FIELDS if getattr(legacy, f) != getattr(conf, f)]
            if diff:
                warnings.append('rj (runjob v2.08) would read %s differently from this '
                                'runjob.cfg; see "spark check"' % ', '.join(diff))
        except ConfigError as exc:
            warnings.append('rj (runjob v2.08) cannot use this runjob.cfg: %s'
                            % exc.message)
    return Plan(cwd, conf, prov, version, line, argv, warnings)


def check_no_active_job(cwd):
    state = jobstate.read_state(cwd)
    if not state or state.get('status') not in jobstate.ACTIVE:
        return
    live = jobstate.liveness(state)
    if live == jobstate.LOST:
        raise SparkError('job %s in this directory is still marked %s but its supervisor '
                         'is gone' % (state.get('job_id'), state.get('status')),
                         hint='Run "spark kill" here to clean it up first.')
    raise SparkError('job %s is already %s in this directory (supervisor on %s)'
                     % (state.get('job_id'), state.get('status'), state.get('host')),
                     hint='Use "spark attach", "spark stop" or "spark kill".')


def _say(out, msg=''):
    out.write(msg + '\n')
    out.flush()


def _rotate_log(cwd, state):
    log = os.path.join(cwd, jobstate.LOG_NAME)
    if not os.path.isfile(log) or os.path.getsize(log) == 0:
        return
    logs = jobstate.path(cwd, 'logs')
    jobstate.ensure_dir(logs)
    name = (state or {}).get('job_id') or time.strftime(
        'before-%Y%m%d-%H%M%S', time.localtime(os.path.getmtime(log)))
    shutil.move(log, os.path.join(logs, name + '.log'))


def start(cwd, dry_run=False, detach=False, out=sys.stdout, attach=None):
    check_no_active_job(cwd)
    copied = defaults.ensure_cfg(cwd, registry.load(), dry_run=dry_run)
    say_copied(out, copied, dry_run)
    plan = prepare(cwd, copied if dry_run else None)
    c = plan.conf
    hosts = ','.join(sitecfg.hostname(n) for n in c.nodes)
    _say(out, 'spark: %s on %s (%d ranks), %d Mwords%s%s'
         % (plan.version.key, hosts, len(c.nodes) * sitecfg.PPN, c.memory,
            ', restart from d3dump01' if c.restart else '',
            ', infmak' if c.infmak else ''))
    for w in plan.warnings:
        _say(out, 'spark: note: ' + w)

    statuses = cluster.query_nodes(c.nodes)
    dead = [s for s in statuses if s.state == cluster.UNREACHABLE]
    if dead:
        raise ClusterError('; '.join(s.describe() for s in dead),
                           hint='Nothing was deleted or launched.')
    busy = [s for s in statuses if s.state == cluster.BUSY]

    do_clean = c.cleand and not c.restart
    targets = cleanup.strict_targets(cwd) if do_clean else []
    if dry_run:
        _say(out, '')
        _say(out, 'command:')
        _say(out, '  ' + plan.line)
        _say(out, '')
        _say(out, 'nodes:')
        for s in statuses:
            _say(out, '  ' + s.describe())
        _say(out, '')
        if not do_clean:
            _say(out, 'cleanup: skipped (%s)' % ('restart: Y' if c.restart else 'cleand: N'))
        else:
            _say(out, 'cleanup would delete %d entries%s' % (len(targets),
                                                             ':' if targets else ''))
            for name in targets:
                _say(out, '  ' + name + ('/' if os.path.isdir(os.path.join(cwd, name)) else ''))
        _say(out, '')
        _say(out, 'dry run: nothing was deleted or launched')
        return 0

    job_id, state = submit(cwd, plan, do_clean)
    _say(out, 'spark: job %s started by supervisor pid %s on %s'
         % (job_id, state.get('supervisor_pid'), state.get('host')))
    if busy:
        _say(out, 'spark: waiting for busy nodes: %s' % '; '.join(s.describe() for s in busy))
    _say(out, 'spark: output goes to %s' % os.path.join(cwd, jobstate.LOG_NAME))
    _say(out, 'spark: "spark attach" to follow, "spark stop" / "spark kill" to end it')
    if detach:
        return 0
    _say(out, '')
    attach = attach or (lambda run_dir, out, from_start:
                        follow.follow(run_dir, out=out, from_start=from_start))
    return attach(cwd, out, True)


def submit(cwd, plan, do_clean, queue=None):
    """Write job.json and the initial state.json, start the supervisor and
    wait for it to take the job.  Returns (job_id, state).  queue: what the
    job's runlist records about it (runlist runs only)."""
    c = plan.conf
    old_state = jobstate.read_state(cwd)
    jobstate.ensure_dir(jobstate.state_dir(cwd))
    _rotate_log(cwd, old_state)
    shutil.rmtree(jobstate.path(cwd, 'requests'), ignore_errors=True)
    for stale in ('supervisor.log',):
        try:
            os.remove(jobstate.path(cwd, stale))
        except OSError:
            pass

    job_id = jobstate.new_job_id()
    now = time.time()
    config = c.as_dict()
    job = {'job_id': job_id, 'run_dir': cwd, 'argv': plan.argv, 'command': plan.line,
           'config': config, 'cleanup': do_clean, 'created_at': now,
           'version_label': plan.version.label}
    if queue:
        job['queue'] = queue
    jobstate.write_json(jobstate.path(cwd, 'job.json'), job)
    jobstate.write_state(cwd, {
        'job_id': job_id, 'run_dir': cwd, 'status': jobstate.STARTING, 'created_at': now,
        'host': jobstate.short_host(), 'user': os.environ.get('USER', ''),
        'config': config, 'command': plan.line, 'heartbeat': now})
    with open(jobstate.path(cwd, 'appfile'), 'w') as fh:
        fh.write(plan.line + '\n')
    jobstate.register(job_id, cwd)

    supervisor.spawn(cwd)
    return job_id, _handshake(cwd, job_id)


def say_copied(out, copied, dry_run):
    if copied:
        _say(out, 'spark: no runjob.cfg here; %s the default from %s'
             % ('would copy' if dry_run else 'copied', copied))


def _handshake(cwd, job_id):
    deadline = time.time() + HANDSHAKE_TIMEOUT
    while time.time() < deadline:
        state = jobstate.read_state(cwd) or {}
        if state.get('job_id') == job_id and state.get('supervisor_pid'):
            return state
        time.sleep(0.1)
    log = supervisor.read_tail(jobstate.path(cwd, 'supervisor.log'), 2000)
    raise SparkError('the supervisor did not start within %d s' % HANDSHAKE_TIMEOUT,
                     hint='supervisor.log:\n' + (log or '(empty)'))
