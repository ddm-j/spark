# -*- coding: utf-8 -*-
"""Checks shared by compat and detached runs; all raise before anything
in the run directory is touched."""
from __future__ import absolute_import, division, print_function, unicode_literals

import os

from . import sitecfg
from .errors import PreflightError


def check_run_files(cwd, conf):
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


def binary_warnings(version):
    if os.path.exists(version.path):
        return []
    return ['LS-DYNA binary not visible from this host: %s '
            '(fine if it only exists on the compute nodes)' % version.path]
