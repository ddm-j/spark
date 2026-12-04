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


#: Supervisor settings: defaults, overridable in $SPARK_DYNA_HOME/spark.ini
#: ([supervisor] section) and then in ~/.spark/spark.ini.
SETTING_DEFAULTS = {
    'heartbeat': 5.0,        # seconds between supervisor heartbeats in state.json
    'lost_after': 60.0,      # heartbeat age after which another host calls it lost
    'kill_grace': 15.0,      # seconds after the 2nd SIGINT before SIGTERM, then SIGKILL
    'status_poll': 0.0,      # seconds between "file" writes to d3kil (0 = off)
    'busy_retry': float(BUSY_RETRY_SECONDS),
    'keep_finished_days': 7.0,   # spark ls forgets finished jobs after this
    'data_poll': 30.0,       # seconds between measurements of the data a run has written
}


def load_settings():
    """Merged supervisor settings (floats).  Unknown keys are an error."""
    import io
    from ._compat import configparser, read_config_file
    from .errors import SparkError

    settings = dict(SETTING_DEFAULTS)
    for path in (site_file('spark.ini'), user_file('spark.ini')):
        if not os.path.isfile(path):
            continue
        parser = configparser.RawConfigParser()
        try:
            with io.open(path, encoding='utf-8') as fh:
                read_config_file(parser, fh, path)
        except configparser.Error as exc:
            raise SparkError('cannot read %s: %s' % (path, exc))
        if not parser.has_section('supervisor'):
            continue
        for key, value in parser.items('supervisor'):
            if key not in SETTING_DEFAULTS:
                raise SparkError('%s: unknown setting "%s"' % (path, key),
                                 hint='Known: %s' % ', '.join(sorted(SETTING_DEFAULTS)))
            try:
                settings[key] = float(value)
            except ValueError:
                raise SparkError('%s: %s must be a number' % (path, key))
            if settings[key] < 0:
                raise SparkError('%s: %s must not be negative' % (path, key))
    return settings
