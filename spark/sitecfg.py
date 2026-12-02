# -*- coding: utf-8 -*-
"""Site constants and site/user file locations.

Every site path is resolved through $SPARK_DYNA_HOME.  When it is not set,
the `site/` directory of this checkout is used, so a fresh clone works
without any setup.  (SPARK_DYNA_HOME, not SPARK_HOME: avoids Apache Spark.)
"""
from __future__ import absolute_import, division, print_function, unicode_literals

import os

PACKAGE_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

#: Compute nodes spark may use (hostnames n005..n012).
NODES = tuple(range(5, 13))
#: MPI ranks per node (-ppn).
PPN = 32
#: Domain appended to the node name for lstc_qkill (pid@n005.cae.local).
LICENSE_DOMAIN = 'cae.local'
#: The input deck LS-DYNA is always started on (as in runjob).
INPUT_DECK = 'dyn.k'
#: Seconds runjob waits before re-checking busy nodes.
BUSY_RETRY_SECONDS = 30
#: ssh options for node queries (never prompt, fail fast on dead nodes).
SSH_OPTIONS = ('-o', 'BatchMode=yes', '-o', 'ConnectTimeout=5')
#: Hard limit for one node query, seconds.
SSH_TIMEOUT = 20


def hostname(node):
    """5 -> 'n005'."""
    return 'n%03d' % node


def spark_dyna_home():
    home = os.environ.get('SPARK_DYNA_HOME')
    if home:
        return home
    return os.path.join(PACKAGE_ROOT, 'site')


def site_file(name):
    return os.path.join(spark_dyna_home(), name)


def user_dir():
    return os.path.join(os.path.expanduser('~'), '.spark')


def user_file(name):
    return os.path.join(user_dir(), name)
