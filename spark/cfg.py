# -*- coding: utf-8 -*-
"""runjob.cfg parsing.

Two parsers:

* ``parse_legacy`` reproduces exactly what runjob v2.08 reads, quirks
  included (KICKOFF.md section 3.4).  It emulates the gfortran record /
  list-directed reads in runjob.f subroutine ``input`` and is checked against
  the real binary (tests/golden, tests/tools/fuzz_compat.py).  Where runjob
  would crash or use an uninitialized variable it raises instead.

* ``parse_strict`` is spark's own parser: case-insensitive keywords, any
  indentation, ``!``/``#`` comments, nodes separated by spaces or commas,
  exact version keys, and clear errors for everything else.  Missing keys
  are filled from defaults files by ``resolve``.
"""
from __future__ import absolute_import, division, print_function, unicode_literals

import io
import os
import re

from . import sitecfg
from ._compat import show
from .errors import ConfigError, LegacyCrash, LegacyStop, LegacyUndefined
from .fortran import (VALUE as _VALUE, Ambiguous as _Ambiguous,
                      EndOfFile as _EndOfFile, FortranFile as _FortranFile,
                      ReadError as _ReadError, records as _records, INT_MAX as _INT_MAX)

FIELDS = ('nodes', 'version', 'memory', 'infmak', 'restart', 'cleand')
FLAG_FIELDS = ('infmak', 'restart', 'cleand')

#: Version keys in the order runjob.f tests them (its version ids 1..39).
#: runjob uses substring tests and the LAST matching key wins.
LEGACY_VERSION_KEYS = (
    '1010s', '1010d', '1100s', '1100d', '1110s', '1110d', '910s', '910d',
    '1020s', '1020d', '1010su', '1110su', '1200s', '1200su', '1122s', '1300s',
    '1210s', '1210d', '1400s', '1310s', '1400d', '1122d', '1311s', '1311d',
    '1110du', '1200du', '1122du', '1400du', '1311du', '1311su', '1400su',
    '1410s', '1502s', '1410d', '1502d', '1420s', '1420d', '1610s', '1610d',
)

LEGACY_STOP_NO_FILE = 'runjob.cfg File Missing, Stopping!'
LEGACY_STOP_NO_NODES = '0 Nodes Requested, Stopping!'
LEGACY_STOP_BAD_VERSION = 'MPP LS-DYNA Version Not Properly Selected, Stopping!'


class RunConfig(object):
    """The six runjob.cfg settings."""

    def __init__(self, nodes, version, memory, infmak=False, restart=False,
                 cleand=True):
        self.nodes = sorted(nodes)
        self.version = version
        self.memory = memory          # megawords
        self.infmak = bool(infmak)
        self.restart = bool(restart)
        self.cleand = bool(cleand)

    def as_dict(self):
        return dict((f, getattr(self, f)) for f in FIELDS)

    def __eq__(self, other):
        return isinstance(other, RunConfig) and self.as_dict() == other.as_dict()

    def __ne__(self, other):
        return not self == other

    def __repr__(self):
        return 'RunConfig(%s)' % ', '.join('%s=%r' % (f, getattr(self, f))
                                           for f in FIELDS)


class LegacyConfig(RunConfig):
    """What runjob v2.08 reads, plus where it read it from."""

    def __init__(self, nodes, version, memory, infmak, restart, cleand,
                 lines=None, warnings=None):
        RunConfig.__init__(self, nodes, version, memory, infmak, restart, cleand)
        self.lines = lines or {}          # field -> 1-based line number used
        self.warnings = warnings or []


def read_cfg_text(path):
    """Read a cfg file byte-for-byte (latin-1 keeps columns == bytes, and
    newline='' keeps CR characters for the legacy emulation)."""
    with io.open(path, encoding='latin-1', newline='') as fh:
        return fh.read()


# ---------------------------------------------------------------------------
# Legacy (runjob v2.08) emulation
# ---------------------------------------------------------------------------

# keyword -> (variable, width of the non-advancing A read, integer?)
_LEGACY_VALUE_KEYWORDS = {
    'infmak:': ('infmak', 7, False),
    'cleand:': ('cleand', 7, False),
    'restart:': ('restart', 8, False),
    'memory:': ('memory', 7, True),
}


def _ambiguous(line_no):
    return LegacyUndefined(
        'runjob.cfg line %d contains ";" where runjob reads a value; its meaning '
        'depends on the Fortran compiler runjob was built with' % line_no,
        hint='Remove the ";".')


def parse_legacy(text):
    """Interpret runjob.cfg text exactly like runjob v2.08.

    Returns a LegacyConfig, or raises LegacyStop (runjob's own stop message),
    LegacyCrash (runjob would abort with a Fortran runtime error) or
    LegacyUndefined (runjob would use an uninitialized variable).
    """
    unit = _FortranFile(_records(text))
    keyword = None
    var = dict(nodes=None, version=None, memory=None, infmak=None, cleand=None,
               restart=None)
    lines = {}

    while True:
        # read(12,*,iostat=eof) keyword  -- any error or EOF ends the loop
        try:
            kind, value, _ = unit.list_item()
        except (_EndOfFile, _ReadError):
            break
        except _Ambiguous:
            raise _ambiguous(unit.pos)
        if kind == _VALUE:
            keyword = value[:100]
        kw = keyword.rstrip(' ') if keyword is not None else None

        if kw in ('nodes:', 'version:'):
            name = 'nodes' if kw == 'nodes:' else 'version'
            unit.backspace()
            lines[name] = unit.pos + 1
            var[name] = unit.read_a(100)
        elif kw in _LEGACY_VALUE_KEYWORDS:
            name, width, integer = _LEGACY_VALUE_KEYWORDS[kw]
            unit.backspace()
            line_no = unit.pos + 1
            try:
                col = unit.skip_nonadvancing(width)
                kind, value, rec = unit.list_item(col, integer=integer)
            except _EndOfFile:
                raise LegacyCrash(
                    'runjob v2.08 would crash: end of file while reading the value '
                    'for "%s" (line %d)' % (kw, line_no),
                    hint='Put the value on the same line, e.g. "%s 500".' % kw)
            except _Ambiguous:
                raise _ambiguous(line_no)
            except _ReadError as exc:
                raise LegacyCrash(
                    'runjob v2.08 would crash reading "%s" on line %d (%s)'
                    % (kw, line_no, exc),
                    hint='%s must start in column 1 and %s' % (
                        kw, 'be a plain integer, e.g. "memory: 500"' if integer
                        else 'be followed by Y or N'))
            if kind == _VALUE:
                var[name] = value if integer else value[:100]
                lines[name] = rec + 1

    if var['nodes'] is None:
        raise LegacyUndefined('runjob.cfg has no "nodes:" line runjob v2.08 can read',
                              hint='Add a line such as "nodes: 5 6" (lowercase, '
                                   'keyword first on the line).')
    padded = var['nodes']
    nodes = [n for n in range(5, 10) if ' %d ' % n in padded]
    nodes += [n for n in range(10, 13) if '%d' % n in padded]
    if not nodes:
        raise LegacyStop(LEGACY_STOP_NO_NODES,
                         hint='Nodes must be numbers 5-12 separated by spaces, '
                              'e.g. "nodes: 5 6".')

    if var['version'] is None:
        raise LegacyUndefined('runjob.cfg has no "version:" line runjob v2.08 can read',
                              hint='Add a line such as "version: 1420s".')
    version = None
    for key in LEGACY_VERSION_KEYS:
        if key in var['version']:
            version = key
    if version is None:
        raise LegacyStop(LEGACY_STOP_BAD_VERSION,
                         hint='Use one of the keys listed by "spark versions".')

    if var['memory'] is None:
        raise LegacyUndefined('runjob.cfg has no usable "memory:" value',
                              hint='Add a line such as "memory: 500" starting in '
                                   'column 1.')

    flags = {}
    for name in FLAG_FIELDS:
        value = var[name]
        if value is None:
            raise LegacyUndefined(
                'runjob.cfg has no usable "%s:" value (runjob v2.08 would use an '
                'uninitialized variable)' % name,
                hint='Add a line "%s: N" (or Y) starting in column 1.' % name)
        flags[name] = 'Y' in value or 'y' in value

    return LegacyConfig(nodes, version, var['memory'], flags['infmak'],
                        flags['restart'], flags['cleand'], lines)


def load_legacy(path):
    """parse_legacy on a file; a missing file is runjob's own stop."""
    if not os.path.isfile(path):
        raise LegacyStop(LEGACY_STOP_NO_FILE)
    return parse_legacy(read_cfg_text(path))


# ---------------------------------------------------------------------------
# Strict parser
# ---------------------------------------------------------------------------

_YES = ('y', 'yes', 'true', 'on', '1')
_NO = ('n', 'no', 'false', 'off', '0')


def _parse_nodes(value):
    nodes = []
    tokens = [t for t in re.split(r'[\s,]+', value) if t]
    if not tokens:
        raise ValueError('no nodes given (e.g. "nodes: 5 6")')
    for tok in tokens:
        m = re.match(r'^n?(\d+)(?:-n?(\d+))?$', tok, re.I)
        if not m:
            raise ValueError('%s is not a node number' % show(tok))
        first = int(m.group(1))
        last = int(m.group(2)) if m.group(2) else first
        if last < first:
            raise ValueError('bad node range %s' % show(tok))
        for n in range(first, last + 1):
            if n not in sitecfg.NODES:
                raise ValueError('node %d is not a compute node (valid: %d-%d)'
                                 % (n, sitecfg.NODES[0], sitecfg.NODES[-1]))
            if n in nodes:
                raise ValueError('node %d is listed twice' % n)
            nodes.append(n)
    return sorted(nodes)


def _parse_version(value):
    tokens = value.split()
    if len(tokens) != 1:
        raise ValueError('expected exactly one version key (e.g. "version: 1420s")')
    return tokens[0].lower()


def _parse_memory(value):
    m = re.match(r'^(\d+)\s*[mM]?$', value)
    if not m:
        raise ValueError('memory must be a whole number of megawords (e.g. 500)')
    memory = int(m.group(1))
    if memory <= 0:
        raise ValueError('memory must be greater than zero')
    if memory > _INT_MAX:
        raise ValueError('memory is too large')
    return memory


def _parse_flag(value):
    v = value.strip().lower()
    if v in _YES:
        return True
    if v in _NO:
        return False
    raise ValueError('expected Y or N, not %s' % show(value))


_STRICT_PARSERS = {
    'nodes': _parse_nodes,
    'version': _parse_version,
    'memory': _parse_memory,
    'infmak': _parse_flag,
    'restart': _parse_flag,
    'cleand': _parse_flag,
}


def parse_strict(text, source='runjob.cfg'):
    """Parse cfg text.  Returns (values, lines): dicts keyed by field for the
    fields present.  Raises ConfigError naming the file and line."""
    values = {}
    lines = {}
    for line_no, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if not line or line[0] in '!#*':
            continue
        line = re.split(r'[!#]', line, maxsplit=1)[0].strip()
        if ':' not in line:
            raise ConfigError('%s line %d: expected "keyword: value", got %s'
                              % (source, line_no, show(raw.strip())))
        key, value = line.split(':', 1)
        key = key.strip().lower()
        if key not in _STRICT_PARSERS:
            raise ConfigError('%s line %d: unknown keyword %s' % (source, line_no, show(key)),
                              hint='Valid keywords: %s' % ', '.join(FIELDS))
        if key in values:
            raise ConfigError('%s line %d: "%s" is already set on line %d'
                              % (source, line_no, key, lines[key]))
        try:
            values[key] = _STRICT_PARSERS[key](value.strip())
        except ValueError as exc:
            raise ConfigError('%s line %d: %s: %s' % (source, line_no, key, exc))
        lines[key] = line_no
    return values, lines


def load_strict(path, label=None):
    return parse_strict(read_cfg_text(path), label or path)


#: Used only when no cfg/defaults file sets the flag.
BUILTIN_DEFAULTS = {'infmak': False, 'restart': False, 'cleand': True}


def default_layers():
    """Defaults files, highest priority first: [(label, path)].  There is one:
    the default runjob.cfg (see spark.defaults)."""
    from .defaults import default_cfg
    path, _ = default_cfg()
    return [('default runjob.cfg %s' % path, path)]


def resolve(layers, registry=None):
    """Merge [(label, values)] (highest priority first) into a RunConfig.

    Returns (RunConfig, provenance) where provenance maps field -> label.
    """
    merged = {}
    provenance = {}
    for label, values in list(layers) + [('built-in default', BUILTIN_DEFAULTS)]:
        for field in FIELDS:
            if field not in merged and field in values:
                merged[field] = values[field]
                provenance[field] = label
    missing = [f for f in FIELDS if f not in merged]
    if missing:
        raise ConfigError('no value for %s in %s' % (
            ', '.join(missing), ', '.join(label for label, _ in layers) or 'any file'))
    if registry is not None and merged['version'] not in registry:
        raise ConfigError('unknown LS-DYNA version %s (from %s)'
                          % (show(merged['version']), provenance['version']),
                          hint='Known versions: %s' % ', '.join(registry.keys()))
    return RunConfig(**merged), provenance


def load_layered(cfg_path, registry=None):
    """./runjob.cfg (if present) > the default runjob.cfg > built-in."""
    layers = []
    if cfg_path and os.path.isfile(cfg_path):
        layers.append((cfg_path, load_strict(cfg_path)[0]))
    for label, path in default_layers():
        if os.path.isfile(path):
            layers.append((label, load_strict(path, label)[0]))
    return resolve(layers, registry)
