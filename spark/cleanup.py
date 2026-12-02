# -*- coding: utf-8 -*-
"""Pre-run cleanup of old LS-DYNA output.

LEGACY: the exact `rm -rf` pattern list from runjob v2.08.  It is greedy:
``scr*`` deletes a ``scripts/`` directory, ``status*`` deletes
``status_report.txt`` and ``d3plot*`` deletes a ``d3plot_old/`` directory
(tests/golden/clean_expected.txt).  Used only by compat mode.

STRICT: spark's own list.  Exact LS-DYNA output names; regular files only,
except the two scratch directories LS-DYNA itself creates.  The form shows
the exact list before anything is deleted.  NOTE: the exact name formats are
a proposal to be confirmed against a real run directory on the cluster.
"""
from __future__ import absolute_import, division, print_function, unicode_literals

import glob
import os
import re
import shutil

LEGACY_PATTERNS = (
    'part_des', 'adptmp', 'disk8*', 'd3plot*', 'dbout*', 'scr*', 'runrsf*',
    'mes0*', 'binout*', 'd3ful*', 'glst*', 'd3dump*', 'd3hsp*', 'runfu*',
    'alevfrc.*', 'bg_*', 'status*', 'matsum', 'rbdout', 'elout', 'd3forc',
    'dbfsi', 'd3iff*', 'ndout', 'lspost.cfile', 'lspost.msg', 'kill_by*',
    'dyna.lsda*', 'mppt*', 'switch.rd', 'spooles.*', 'messag', 'd3drlf*',
    'd3eigv*', './EROSION',
)

# (regex for the whole name, directory allowed?)
STRICT_RULES = (
    (r'part_des', False),
    (r'adptmp', True),
    (r'EROSION', True),
    (r'disk8(_\d+)?', False),
    (r'd3plot(\d+)?', False),
    (r'dbout(\d+)?', False),
    (r'scr\d{4,}(\.\w+)?', False),
    (r'runrsf(\d+)?', False),
    (r'mes\d{4,}', False),
    (r'binout(\d+)?', False),
    (r'd3full(\d+)?', False),
    (r'glstat', False),
    (r'd3dump(\d+)?', False),
    (r'd3hsp', False),
    (r'runfull', False),
    (r'alevfrc\.\w+', False),
    (r'bg_switch', False),
    (r'status\.out', False),
    (r'matsum', False),
    (r'rbdout', False),
    (r'elout', False),
    (r'd3forc', False),
    (r'dbfsi', False),
    (r'd3iff(\d+)?', False),
    (r'nodout', False),
    (r'ndout', False),
    (r'lspost\.cfile', False),
    (r'lspost\.msg', False),
    (r'kill_by_pid', False),
    (r'dyna\.lsda\w*', False),
    (r'mpptimer\w*', False),
    (r'switch\.rd', False),
    (r'spooles\.\w+', False),
    (r'messag', False),
    (r'd3drlf(\d+)?', False),
    (r'd3eigv(\d+)?', False),
)
_STRICT = [(re.compile(r'\A%s\Z' % rx), d) for rx, d in STRICT_RULES]


def legacy_targets(cwd):
    """Names `rm -rf <LEGACY_PATTERNS>` would remove in cwd (shell globbing:
    hidden names never match).  Returns sorted names relative to cwd."""
    found = set()
    for pattern in LEGACY_PATTERNS:
        name = pattern[2:] if pattern.startswith('./') else pattern
        for path in glob.glob(os.path.join(_glob_escape(cwd), name)):
            found.add(os.path.basename(path))
    return sorted(found)


def strict_targets(cwd):
    """Names spark's own cleanup would remove in cwd."""
    found = []
    for name in sorted(os.listdir(cwd)):
        path = os.path.join(cwd, name)
        for rx, dir_ok in _STRICT:
            if rx.match(name):
                if os.path.islink(path) or os.path.isfile(path):
                    found.append(name)
                elif dir_ok and os.path.isdir(path):
                    found.append(name)
                break
    return found


def remove(cwd, names):
    """rm -rf each name in cwd.  Returns a list of (name, error) failures."""
    failures = []
    for name in names:
        path = os.path.join(cwd, name)
        try:
            if os.path.islink(path) or not os.path.isdir(path):
                os.remove(path)
            else:
                shutil.rmtree(path)
        except OSError as exc:
            if os.path.lexists(path):
                failures.append((name, exc.strerror or str(exc)))
    return failures


def _glob_escape(path):
    """glob.escape for Python 2."""
    return re.sub(r'([*?[])', r'[\1]', path)
