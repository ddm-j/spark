# -*- coding: utf-8 -*-
"""Write settings back into runjob.cfg in runjob v2.08's own layout, so the
old Fortran `rj` keeps reading the file during the changeover.

Only the keyword lines change ("nodes: 5 6", "memory: 500", ...; keyword
first, lowercase, plain values, Y/N); comments and everything else stay as
they were.  The result is always re-read with both parsers -- runjob v2.08's
rules and spark's strict ones -- and must give exactly the requested
settings.  If an unusual existing file makes that impossible, the file is
rebuilt from the default runjob.cfg instead.  The previous file is kept in
.spark/runjob.cfg.bak.
"""
from __future__ import absolute_import, division, print_function, unicode_literals

import io
import os
import re

from . import cfg, jobstate
from .errors import ConfigError

# comment written above a keyword the file did not have
_COMMENTS = {
    'nodes': '! DYNAMITE Nodes to Use for Simulation [5 through 12]',
    'version': '! Version of MPP LS-DYNA to Use for Simulation',
    'memory': '! LS-DYNA Memory to Use for Simulation [Megabites]',
    'infmak': '! Infmak File Required for Run [N or Y]',
    'restart': '! Restart Old Job (d3dump01) [N or Y]',
    'cleand': '! Run Cleanjob Command prior to running [N or Y]',
}
_KEY_RE = re.compile(r'^\s*([A-Za-z]+)\s*:')


def value_line(field, conf):
    value = getattr(conf, field)
    if field == 'nodes':
        text = ' '.join('%d' % n for n in sorted(value))
    elif field == 'memory':
        text = '%d' % value
    elif field in cfg.FLAG_FIELDS:
        text = 'Y' if value else 'N'
    else:
        text = value
    return '%s: %s' % (field, text)


def _keyword(line):
    """The field a line sets for either parser, or None (comments too)."""
    stripped = line.strip()
    if not stripped or stripped[0] in '!#*':
        return None
    m = _KEY_RE.match(line)
    if m and m.group(1).lower() in cfg.FIELDS:
        return m.group(1).lower()
    return None


def update_text(text, conf):
    """text with conf's values on the keyword lines (see module doc)."""
    newline = '\r\n' if text.count('\r\n') > text.count('\n') // 2 and '\r\n' in text else '\n'
    lines = text.splitlines()
    seen = set()
    out = []
    for line in lines:
        field = _keyword(line)
        if field is None:
            out.append(line)
        elif field in seen:
            # runjob takes the last occurrence, spark refuses duplicates:
            # keep one, and leave the old one visible as a comment
            out.append('! (spark: duplicate removed) ' + line.strip())
        else:
            seen.add(field)
            out.append(value_line(field, conf))
    for field in cfg.FIELDS:
        if field not in seen:
            if out and out[-1].strip():
                out.append('')
            out += [_COMMENTS[field], value_line(field, conf)]
    return newline.join(out) + newline


def reads_as(text, conf):
    """True if both runjob v2.08 and spark read exactly conf from text."""
    try:
        legacy = cfg.parse_legacy(text)
        strict, _ = cfg.parse_strict(text)
    except ConfigError:
        return False
    for field in cfg.FIELDS:
        want = getattr(conf, field)
        if getattr(legacy, field) != want or strict.get(field) != want:
            return False
    return True


def render(conf, current_text=None, template_text=None):
    """(new text, how): how is 'edited' (current file, values changed),
    'rebuilt' (from the template) or 'new' (no current file)."""
    if current_text is not None:
        text = update_text(current_text, conf)
        if reads_as(text, conf):
            return text, 'edited'
    if template_text is not None:
        text = update_text(template_text, conf)
        if reads_as(text, conf):
            return text, 'rebuilt' if current_text is not None else 'new'
    text = '\n'.join(['            *** RUNJOB v2.08 Input File ***', '',
                      '!', '! NOTE: A Space is Requied After All Keywords (Words with ":")',
                      '!', '']) + '\n'
    text = update_text(text, conf)
    if reads_as(text, conf):
        return text, 'rebuilt' if current_text is not None else 'new'
    raise ConfigError('cannot write a runjob.cfg that runjob v2.08 and spark both read '
                      'as %r' % (conf,))


def save(cwd, conf, template_path=None):
    """Write cwd/runjob.cfg for conf.  Returns 'unchanged', 'edited',
    'rebuilt' or 'new'."""
    path = os.path.join(cwd, 'runjob.cfg')
    current = cfg.read_cfg_text(path) if os.path.exists(path) else None
    template = cfg.read_cfg_text(template_path) if template_path and \
        os.path.isfile(template_path) else None
    if current is not None and reads_as(current, conf):
        return 'unchanged'
    text, how = render(conf, current, template)
    if current is not None:
        jobstate.ensure_dir(jobstate.state_dir(cwd))
        with io.open(jobstate.path(cwd, 'runjob.cfg.bak'), 'w', encoding='latin-1',
                     newline='') as fh:
            fh.write(current)
    tmp = path + '.spark-tmp'
    with io.open(tmp, 'w', encoding='latin-1', newline='') as fh:
        fh.write(text)
    os.rename(tmp, path)
    return how
