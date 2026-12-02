# -*- coding: utf-8 -*-
"""`spark run --compat -y`: launch exactly like runjob v2.08, in the
foreground, with no TUI.

Same command line (byte for byte), same cleanup list, same busy-node rule,
same Ctrl-C effect (mpirun dies, spark survives and still releases the
license).  Deliberate differences from v2.08, all of them "fail loudly"
fixes from KICKOFF.md section 3.5:

* the busy-node check runs BEFORE the cleanup (v2.08 deletes first);
* an unreachable node stops the launch with a message (v2.08 crashes);
* undefined/crashing cfg input, a missing dyn.k / d3dump01 / infmak, a
  path the unquoted command cannot carry and a command longer than 500
  characters are refused before anything is deleted;
* the command is written to .spark/appfile (./appfile belongs to rj) and
  is run without a shell;
* kill_by_pid is only run if this run wrote it, and lstc_qkill is only
  called with a plausible pid@nXXX target.
"""
from __future__ import absolute_import, division, print_function, unicode_literals

import io
import os
import signal
import subprocess
import sys
import time

from . import cfg, cleanup, cluster, command, license, registry, sitecfg
from ._compat import getcwd
from .errors import ClusterError, PreflightError, SparkError

STATE_DIR = '.spark'


class Plan(object):
    """Everything decided before touching the run directory."""

    def __init__(self, cwd, conf, version, line, argv, warnings):
        self.cwd = cwd
        self.conf = conf
        self.version = version
        self.line = line
        self.argv = argv
        self.warnings = warnings


def physical_cwd():
    """`pwd -P`: the current directory with symlinks resolved."""
    return os.path.realpath(getcwd())


def prepare(cwd):
    """Read runjob.cfg like v2.08 and check the run directory.  Raises a
    SparkError before anything is deleted or launched."""
    conf = cfg.load_legacy(os.path.join(cwd, 'runjob.cfg'))
    version = registry.load().get(conf.version)
    command.check_legacy_path(cwd)
    line = command.build_legacy_line(conf, version, cwd)
    argv = command.legacy_argv(line)

    if conf.memory <= 0:
        raise PreflightError('memory is %d; it must be a positive number of megawords'
                             % conf.memory)
    needed = [(sitecfg.INPUT_DECK, 'the input deck')]
    if conf.restart:
        needed.append(('d3dump01', 'restart: Y needs the restart dump'))
    if conf.infmak:
        needed.append(('infmak', 'infmak: Y needs the interface file'))
    for name, why in needed:
        if not os.path.isfile(os.path.join(cwd, name)):
            raise PreflightError('%s not found in %s (%s)' % (name, cwd, why))

    warnings = []
    if not os.path.exists(version.path):
        warnings.append('LS-DYNA binary not visible from this host: %s '
                        '(fine if it only exists on the compute nodes)' % version.path)
    return Plan(cwd, conf, version, line, argv, warnings)


def _say(out, msg=''):
    out.write(msg + '\n')
    out.flush()


def _describe(plan):
    c = plan.conf
    hosts = ','.join(sitecfg.hostname(n) for n in c.nodes)
    flags = []
    if c.restart:
        flags.append('restart from d3dump01')
    if c.infmak:
        flags.append('infmak')
    return ('%s on %s (%d ranks), %d Mwords%s'
            % (plan.version.key, hosts, len(c.nodes) * sitecfg.PPN, c.memory,
               (', ' + ', '.join(flags)) if flags else ''))


def wait_for_nodes(nodes, wait, out, query=cluster.query_nodes, sleep=time.sleep):
    """Block until no requested node runs LS-DYNA (runjob's loop).  Raises
    ClusterError if a node is unreachable.  Ctrl-C raises KeyboardInterrupt."""
    while True:
        statuses = query(nodes)
        dead = [s for s in statuses if s.state == cluster.UNREACHABLE]
        if dead:
            raise ClusterError(
                '; '.join(s.describe() for s in dead),
                hint='Nothing was deleted or launched.  Check the node, or remove it '
                     'from "nodes:" in runjob.cfg.')
        busy = [s for s in statuses if s.state == cluster.BUSY]
        if not busy:
            return statuses
        for s in busy:
            _say(out, 'Node %s Currently in Use (%s)' % (s.host, ', '.join(s.procs)))
        _say(out, 'Press Ctrl-C to Cancel Run')
        tty = hasattr(out, 'isatty') and out.isatty()
        for left in range(wait, 0, -1):
            if tty:
                out.write('\rTrying Again in %d Seconds ' % left)
                out.flush()
            elif left == wait:
                _say(out, 'Trying Again in %d Seconds' % wait)
            sleep(1)
        if tty:
            out.write('\r' + ' ' * 30 + '\r')


def run_foreground(argv, cwd):
    """Run mpirun like Fortran's system(): the child gets the terminal's
    Ctrl-C, spark ignores it until mpirun has exited.  Returns exit code."""
    def child_setup():
        signal.signal(signal.SIGINT, signal.SIG_DFL)
        signal.signal(signal.SIGQUIT, signal.SIG_DFL)

    try:
        proc = subprocess.Popen(argv, cwd=cwd, preexec_fn=child_setup, close_fds=True)
    except OSError as exc:
        raise SparkError('cannot run %s: %s' % (argv[0], exc.strerror),
                         hint='Is Intel MPI loaded (mpirun on PATH)?')
    while True:
        try:
            rc = proc.wait()
            break
        except KeyboardInterrupt:  # pragma: no cover - SIGINT is ignored
            continue
    return 128 - rc if rc < 0 else rc


def run_compat(cwd=None, dry_run=False, busy_wait=sitecfg.BUSY_RETRY_SECONDS,
               out=sys.stdout):
    cwd = cwd or physical_cwd()
    plan = prepare(cwd)
    c = plan.conf

    _say(out, 'spark (runjob v2.08 compatible): %s' % _describe(plan))
    for w in plan.warnings:
        _say(out, 'spark: warning: ' + w)

    targets = []
    if not c.restart and c.cleand:
        targets = cleanup.legacy_targets(cwd)

    if dry_run:
        _say(out, '')
        _say(out, 'command:')
        _say(out, '  ' + plan.line)
        _say(out, '')
        _say(out, 'nodes:')
        for s in cluster.query_nodes(c.nodes):
            _say(out, '  ' + s.describe())
        _say(out, '')
        if c.restart:
            _say(out, 'cleanup: skipped (restart: Y)')
        elif not c.cleand:
            _say(out, 'cleanup: skipped (cleand: N)')
        else:
            _say(out, 'cleanup would delete %d entries%s' % (
                len(targets), ':' if targets else ''))
            for name in targets:
                kind = '/' if os.path.isdir(os.path.join(cwd, name)) else ''
                _say(out, '  ' + name + kind)
        _say(out, '')
        _say(out, 'dry run: nothing was deleted or launched')
        return 0

    wait_for_nodes(c.nodes, busy_wait, out)

    if targets:
        targets = cleanup.legacy_targets(cwd)       # re-scan after waiting
        failures = cleanup.remove(cwd, targets)
        _say(out, 'spark: cleanup removed %d entries' % (len(targets) - len(failures)))
        for name, err in failures:
            _say(out, 'spark: warning: could not remove %s: %s' % (name, err))

    state = os.path.join(cwd, STATE_DIR)
    if not os.path.isdir(state):
        os.makedirs(state)
    with io.open(os.path.join(state, 'appfile'), 'w', encoding='latin-1') as fh:
        fh.write(plan.line + '\n')

    kill_path = os.path.join(cwd, license.KILL_FILE)
    before = license.snapshot(kill_path)
    _say(out, plan.line)
    _say(out, '')

    old_int = signal.signal(signal.SIGINT, signal.SIG_IGN)
    old_quit = signal.signal(signal.SIGQUIT, signal.SIG_IGN)
    try:
        rc = run_foreground(plan.argv, cwd)
        _say(out, '')
        _say(out, 'spark: mpirun exited with code %d' % rc)
        for msg in license.cleanup(cwd, before, os.path.join(state, 'license.log')):
            _say(out, 'spark: license: ' + msg)
    finally:
        signal.signal(signal.SIGINT, old_int)
        signal.signal(signal.SIGQUIT, old_quit)
    return rc
