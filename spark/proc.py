# -*- coding: utf-8 -*-
"""Subprocess helpers with timeouts (Python 2.7 has no timeout= support).

Commands are always argv lists; nothing goes through a shell.
"""
from __future__ import absolute_import, division, print_function, unicode_literals

import errno
import os
import signal
import subprocess
import threading

from ._compat import to_text
from .errors import SparkError


def child_defaults():
    """Reset signal dispositions in a child before exec.  Ignored signals are
    inherited across exec: without this, mpirun started by the supervisor
    (which ignores SIGINT/SIGHUP) would ignore SIGINT, and every child of
    Python 2 would ignore SIGPIPE."""
    for name in ('SIGINT', 'SIGQUIT', 'SIGPIPE', 'SIGTERM'):
        signal.signal(getattr(signal, name), signal.SIG_DFL)


def detached_child():
    """child_defaults() + a new session (own process group, no terminal)."""
    child_defaults()
    os.setsid()


class Finished(object):
    def __init__(self, argv, returncode, out, err, timed_out):
        self.argv = argv
        self.returncode = returncode
        self.out = out
        self.err = err
        self.timed_out = timed_out


def _kill(proc):
    try:
        proc.kill()
    except OSError:
        pass


def start(argv, cwd=None, stdout=subprocess.PIPE, stderr=subprocess.PIPE, **kw):
    """Popen with stdin from /dev/null and a clear error if argv[0] is missing."""
    devnull = open(os.devnull)
    try:
        kw.setdefault('preexec_fn', child_defaults)
        return subprocess.Popen(argv, cwd=cwd, stdin=devnull,
                                stdout=stdout, stderr=stderr, close_fds=True, **kw)
    except OSError as exc:
        if exc.errno in (errno.ENOENT, errno.EACCES):
            raise SparkError('cannot run %s: %s' % (argv[0], exc.strerror),
                             hint='Is %s installed and on PATH?' % argv[0])
        raise
    finally:
        devnull.close()


def run_many(argvs, timeout, cwd=None):
    """Start all commands at once, wait for all (each killed after `timeout`
    seconds).  Returns a list of Finished in the same order."""
    procs = [start(argv, cwd=cwd) for argv in argvs]
    timers, flags = [], []
    for proc in procs:
        flag = []
        timer = threading.Timer(timeout, lambda p=proc, f=flag: (f.append(1), _kill(p)))
        timer.daemon = True
        timer.start()
        timers.append(timer)
        flags.append(flag)
    results = []
    for argv, proc, timer, flag in zip(argvs, procs, timers, flags):
        out, err = proc.communicate()
        timer.cancel()
        results.append(Finished(argv, proc.returncode, to_text(out), to_text(err),
                                bool(flag)))
    return results


def run(argv, timeout, cwd=None, log=None):
    """Run one command; output appended to the open file `log` (or captured).
    Returns Finished."""
    if log is not None:
        proc = start(argv, cwd=cwd, stdout=log, stderr=log)
    else:
        proc = start(argv, cwd=cwd)
    flag = []
    timer = threading.Timer(timeout, lambda: (flag.append(1), _kill(proc)))
    timer.daemon = True
    timer.start()
    try:
        out, err = proc.communicate()
    finally:
        timer.cancel()
    return Finished(argv, proc.returncode, to_text(out or b''), to_text(err or b''),
                    bool(flag))
