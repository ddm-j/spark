# -*- coding: utf-8 -*-
"""Build the mpirun command line.

``build_legacy_line`` reproduces the one-line command runjob v2.08 writes to
./appfile, byte for byte (tests/golden/runjob_golden_commands.txt).
``legacy_argv`` turns it into an argv list after checking that splitting on
spaces is exactly what /bin/sh would have done, so spark never needs a shell.
"""
from __future__ import absolute_import, division, print_function, unicode_literals

import re

from ._compat import show
from .errors import PreflightError

LEGACY_PPN = 32
#: runjob reads the command back with read(12,'(A500)'): longer lines are
#: silently truncated by v2.08.  spark refuses them instead.
LEGACY_MAX_LINE = 500
LEGACY_MPIRUN = 'mpirun -r ssh -genv I_MPI_DYNAMIC_CONNECTION=0 -hosts '

# Characters that /bin/sh treats specially; a path containing any of them
# (or whitespace / non-ASCII) would be mangled by runjob's unquoted command.
_SHELL_SAFE = re.compile(r'^[A-Za-z0-9_./+@%:,=-]+$')


def legacy_hostname(node):
    """runjob writes 'n00' + I1 for nodes < 10, else 'n0' + I2."""
    return ('n00%d' if node < 10 else 'n0%d') % node


def build_legacy_line(cfg, version, path):
    """The exact appfile line runjob v2.08 would write.

    cfg: RunConfig/LegacyConfig; version: registry.Version; path: physical
    run directory (``pwd -P``).
    """
    nodes = sorted(cfg.nodes)
    parts = [LEGACY_MPIRUN, ','.join(legacy_hostname(n) for n in nodes),
             ' -ppn %d -np %d' % (LEGACY_PPN, len(nodes) * LEGACY_PPN),
             ' ', version.path]
    for arg in version.args:
        parts += [' ', arg]
    parts += [' i=', path, '/dyn.k ']
    if cfg.infmak:
        parts.append('l=infmak ')
    if cfg.restart:
        parts.append('r=d3dump01 ')
    parts.append('memory=%dM memory2=%dM' % (cfg.memory, cfg.memory))
    return ''.join(parts)


def check_legacy_path(path):
    """Refuse run directories runjob's unquoted shell command would break."""
    if not _SHELL_SAFE.match(path):
        bad = sorted(set(c for c in path if not _SHELL_SAFE.match(c)))
        raise PreflightError(
            'run directory path contains characters the legacy command line '
            'cannot carry: %s' % ' '.join(show(c) for c in bad),
            hint='Path: %s\nrunjob passes the path to /bin/sh unquoted; use a '
                 'directory name made of letters, digits and . _ - /' % path)


def legacy_argv(line, max_len=LEGACY_MAX_LINE):
    """Split a legacy command line into argv (what /bin/sh would do).
    max_len=None skips runjob's 500-character limit (detached runs)."""
    if max_len is not None and len(line) > max_len:
        raise PreflightError(
            'the command line is %d characters; runjob v2.08 silently truncates '
            'it at %d' % (len(line), max_len),
            hint='Use a shorter run directory path (compat mode refuses rather '
                 'than launching a truncated command).')
    argv = line.split(' ')
    if '' in argv:
        raise PreflightError('internal error: empty argument in command %s' % show(line))
    for arg in argv:
        if not _SHELL_SAFE.match(arg):
            raise PreflightError('argument %s would be interpreted by the shell' % show(arg))
    return argv
