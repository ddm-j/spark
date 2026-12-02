# -*- coding: utf-8 -*-
"""Post-run license cleanup (runjob.f subroutine clean_license).

runjob v2.08 always runs ./kill_by_pid, then parses its first line with
read(12,'(A7,A4,A9)',advance='no') + a list-directed integer and calls
``lstc_qkill <pid>@<node>.cae.local``.  spark does the same, but:

* only if kill_by_pid was written by *this* run (it may be left over from
  a previous run, possibly started by rj, e.g. on a restart);
* never crashes on a missing or odd file: it reports what it skipped;
* refuses to call lstc_qkill with a node name that is not nXXX (the real
  kill_by_pid format is still to be confirmed, KICKOFF.md section 8).
"""
from __future__ import absolute_import, division, print_function, unicode_literals

import io
import os
import re

from . import proc, sitecfg
from ._compat import show
from .fortran import (VALUE, Ambiguous, EndOfFile, FortranFile, ReadError,
                      records)

KILL_FILE = 'kill_by_pid'
KILL_TIMEOUT = 60
QKILL_TIMEOUT = 60


def snapshot(path):
    """Identity of a file (None if absent) to detect a rewrite later."""
    try:
        st = os.stat(path)
    except OSError:
        return None
    return (st.st_ino, st.st_size, st.st_mtime, st.st_ctime)


def written_since(before, path):
    after = snapshot(path)
    return after is not None and after != before


def parse_kill_line_legacy(text):
    """What runjob v2.08 extracts from kill_by_pid: (node, pid), with node
    exactly the 4 characters at columns 8-11.  Raises ValueError where
    runjob would crash."""
    unit = FortranFile(records(text))
    try:
        if not unit.records:
            raise EndOfFile()
        rec = unit.records[0]
        if len(rec) < 20:
            raise ReadError('End of record')
        node = rec[7:11]
        kind, value, _ = unit.list_item(20, integer=True)
        if kind != VALUE:
            raise ValueError('no PID after the node name (runjob v2.08 would use '
                             'an uninitialized PID)')
        return node, value
    except EndOfFile:
        raise ValueError('kill_by_pid is empty (runjob v2.08 would crash)')
    except (ReadError, Ambiguous) as exc:
        raise ValueError('runjob v2.08 would crash reading kill_by_pid (%s)' % exc)


def qkill_target(node, pid):
    return '%d@%s.%s' % (pid, node, sitecfg.LICENSE_DOMAIN)


def cleanup(cwd, before, log_path):
    """Run kill_by_pid and lstc_qkill as runjob does.  `before` is the
    snapshot taken just before launch.  Returns a list of messages."""
    path = os.path.join(cwd, KILL_FILE)
    if not os.path.lexists(path):
        return ['no kill_by_pid was written; nothing to clean up']
    if not written_since(before, path):
        return ['kill_by_pid was not written by this run (left over from an earlier '
                'run); not running it and not calling lstc_qkill']

    msgs = []
    with io.open(path, encoding='latin-1', newline='') as fh:
        text = fh.read()
    with open(log_path, 'ab') as log:
        log.write(b'--- sh ./kill_by_pid\n')
        log.flush()
        res = proc.run(['sh', './' + KILL_FILE], KILL_TIMEOUT, cwd=cwd, log=log)
        if res.timed_out:
            msgs.append('kill_by_pid did not finish within %d s (stopped it)' % KILL_TIMEOUT)
        else:
            msgs.append('ran kill_by_pid (exit code %d)' % res.returncode)

        try:
            node, pid = parse_kill_line_legacy(text)
        except ValueError as exc:
            msgs.append('lstc_qkill skipped: %s; first line: %s' % (exc, show(text.split('\n')[0])))
            return msgs
        target = qkill_target(node, pid)
        if not re.match(r'^n\d{3}$', node) or pid <= 0:
            msgs.append('lstc_qkill skipped: kill_by_pid first line %s gives %s, which '
                        'is not "<pid>@nXXX" (runjob v2.08 would call lstc_qkill %s)'
                        % (show(text.split('\n')[0]), show(target), target))
            return msgs
        log.write(('--- lstc_qkill %s\n' % target).encode('latin-1'))
        log.flush()
        try:
            res = proc.run(['lstc_qkill', target], QKILL_TIMEOUT, cwd=cwd, log=log)
        except Exception as exc:  # noqa: B902 - report, never crash here
            msgs.append('lstc_qkill %s failed: %s' % (target, exc))
            return msgs
        if res.timed_out:
            msgs.append('lstc_qkill %s did not finish within %d s' % (target, QKILL_TIMEOUT))
        else:
            msgs.append('lstc_qkill %s (exit code %d)' % (target, res.returncode))
    return msgs
