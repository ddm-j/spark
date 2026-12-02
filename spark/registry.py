# -*- coding: utf-8 -*-
"""LS-DYNA version registry ($SPARK_DYNA_HOME/versions.ini).

The registry maps a runjob.cfg version key (e.g. "1420s") to the binary
directory, binary name and extra arguments.  It replaces the hard-coded
table in runjob.f: paths are data, not code.
"""
from __future__ import absolute_import, division, print_function, unicode_literals

import io
import os
import re
from collections import OrderedDict

from . import sitecfg
from ._compat import configparser, read_config_file, show
from .errors import RegistryError

_KEY_RE = re.compile(r'^[A-Za-z0-9_.-]+$')
_PRECISION = {'single': 4, 's': 4, 'double': 8, 'd': 8}


class Version(object):
    """One registry entry."""

    def __init__(self, key, label, precision, directory, binary, args):
        self.key = key
        self.label = label
        self.precision = precision        # 'single' | 'double'
        self.directory = directory
        self.binary = binary
        self.args = list(args)

    @property
    def path(self):
        return self.directory.rstrip('/') + '/' + self.binary

    @property
    def bytes_per_word(self):
        return _PRECISION[self.precision]

    def __repr__(self):
        return 'Version(%r, %r)' % (self.key, self.path)


class Registry(object):
    def __init__(self, versions, source):
        self._versions = OrderedDict((v.key, v) for v in versions)
        self.source = source

    def __contains__(self, key):
        return key in self._versions

    def __iter__(self):
        return iter(self._versions.values())

    def __len__(self):
        return len(self._versions)

    def keys(self):
        return list(self._versions.keys())

    def get(self, key):
        try:
            return self._versions[key]
        except KeyError:
            raise RegistryError(
                'LS-DYNA version %s is not in the version registry %s'
                % (show(key), self.source),
                hint='Known versions: %s' % ', '.join(self.keys()))


def default_path():
    return sitecfg.site_file('versions.ini')


def load(path=None):
    """Load and validate versions.ini (default: $SPARK_DYNA_HOME/versions.ini)."""
    path = path or default_path()
    if not os.path.isfile(path):
        raise RegistryError('version registry not found: %s' % path,
                            hint='Set SPARK_DYNA_HOME to the spark site directory.')
    parser = configparser.RawConfigParser()
    try:
        with io.open(path, encoding='utf-8') as fh:
            read_config_file(parser, fh, path)
    except (configparser.Error, UnicodeDecodeError) as exc:
        raise RegistryError('cannot read version registry %s: %s' % (path, exc))

    versions = []
    for key in parser.sections():
        where = '%s [%s]' % (path, key)
        if not _KEY_RE.match(key):
            raise RegistryError('%s: invalid version key' % where)

        def get(option, required=True):
            if parser.has_option(key, option):
                return parser.get(key, option).strip()
            if required:
                raise RegistryError('%s: missing "%s"' % (where, option))
            return ''

        precision = get('precision').lower()
        if precision not in _PRECISION:
            raise RegistryError('%s: precision must be single or double, not %s'
                                % (where, show(precision)))
        precision = 'single' if _PRECISION[precision] == 4 else 'double'
        directory = get('dir')
        binary = get('binary')
        if not directory.startswith('/'):
            raise RegistryError('%s: dir must be an absolute path' % where)
        if not binary or '/' in binary or re.search(r'\s', binary):
            raise RegistryError('%s: invalid binary name %s' % (where, show(binary)))
        versions.append(Version(key, get('label', required=False) or key, precision,
                                directory, binary, get('args', required=False).split()))
    if not versions:
        raise RegistryError('version registry %s defines no versions' % path)
    return Registry(versions, path)
