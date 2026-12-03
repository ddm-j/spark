# -*- coding: utf-8 -*-
"""The default runjob.cfg, copied into a run directory that has none.

Where it comes from (first found):
  ~/.spark/spark.ini              [run] default_cfg = PATH
  $SPARK_DYNA_HOME/spark.ini      [run] default_cfg = PATH
  $SPARK_DYNA_HOME/defaults.cfg

PATH may use ~ and $VARS; a relative PATH is relative to that spark.ini.
The file must be a complete runjob.cfg that runjob v2.08 and spark read
the same way, since the copy is what both tools will use.
"""
from __future__ import absolute_import, division, print_function, unicode_literals

import io
import os
import shutil

from . import cfg, sitecfg
from ._compat import configparser, read_config_file
from .errors import ConfigError, PreflightError, SparkError

CFG_NAME = 'runjob.cfg'
RUN_KEYS = ('default_cfg',)


def _ini_value(path, key):
    if not os.path.isfile(path):
        return None
    parser = configparser.RawConfigParser()
    try:
        with io.open(path, encoding='utf-8') as fh:
            read_config_file(parser, fh, path)
    except configparser.Error as exc:
        raise SparkError('cannot read %s: %s' % (path, exc))
    if not parser.has_section('run'):
        return None
    for name, _ in parser.items('run'):
        if name not in RUN_KEYS:
            raise SparkError('%s: unknown setting "%s" in [run]' % (path, name),
                             hint='Known: %s' % ', '.join(RUN_KEYS))
    if not parser.has_option('run', key):
        return None
    value = parser.get('run', key).strip()
    if not value:
        return None
    value = os.path.expanduser(os.path.expandvars(value))
    if not os.path.isabs(value):
        value = os.path.join(os.path.dirname(os.path.abspath(path)), value)
    return os.path.normpath(value)


def default_cfg():
    """(path, where the setting came from)."""
    for ini in (sitecfg.user_file('spark.ini'), sitecfg.site_file('spark.ini')):
        value = _ini_value(ini, 'default_cfg')
        if value:
            return value, ini
    return sitecfg.site_file('defaults.cfg'), None


def check_default(registry=None):
    """The default runjob.cfg as a LegacyConfig, after checking that it is
    usable by both tools.  Raises ConfigError naming the file otherwise."""
    path, origin = default_cfg()
    where = ' (default_cfg in %s)' % origin if origin else ''
    if not os.path.isfile(path):
        raise ConfigError('the default runjob.cfg %s does not exist%s' % (path, where),
                          hint='Set [run] default_cfg in spark.ini to an existing '
                               'runjob.cfg, or create a runjob.cfg in this directory.')
    try:
        legacy = cfg.load_legacy(path)
        strict, _ = cfg.load_strict(path)
    except ConfigError as exc:
        raise ConfigError('the default runjob.cfg %s%s cannot be used: %s'
                          % (path, where, exc.message), hint=exc.hint)
    missing = [f for f in cfg.FIELDS if f not in strict]
    differ = [f for f in cfg.FIELDS if f in strict and strict[f] != getattr(legacy, f)]
    if missing or differ:
        raise ConfigError('the default runjob.cfg %s%s is not a complete runjob.cfg that '
                          'rj and spark read the same way (%s)'
                          % (path, where, ', '.join(
                              ['missing ' + f for f in missing] +
                              ['%s read differently' % f for f in differ])),
                          hint='Check it with: spark check %s' % path)
    if registry is not None and legacy.version not in registry:
        raise ConfigError('the default runjob.cfg %s%s names LS-DYNA version %s, which is '
                          'not in the version registry' % (path, where, legacy.version),
                          hint='Known versions: %s' % ', '.join(registry.keys()))
    return path, legacy


def ensure_cfg(cwd, registry=None, dry_run=False):
    """Make sure cwd has a runjob.cfg, copying the default in if needed.

    Returns None if runjob.cfg was already there, else the default's path
    (copied, or for a dry run, would be copied).  Needs dyn.k first: without
    an input deck nothing is copied.
    """
    target = os.path.join(cwd, CFG_NAME)
    if os.path.exists(target):
        return None
    if not os.path.isfile(os.path.join(cwd, sitecfg.INPUT_DECK)):
        raise PreflightError('no %s and no %s in %s' % (sitecfg.INPUT_DECK, CFG_NAME, cwd),
                             hint='Run spark in the directory with your input deck (%s).'
                                  % sitecfg.INPUT_DECK)
    path, _ = check_default(registry)
    if not dry_run:
        shutil.copyfile(path, target)
    return path
