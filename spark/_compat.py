# -*- coding: utf-8 -*-
"""Python 2/3 compatibility helpers.

Target interpreter is the RHEL/OL7 system Python 2.7.5; the code also runs
under Python 3 so a later port is a matter of deleting this module.
"""
from __future__ import absolute_import, division, print_function, unicode_literals

import os
import sys

PY2 = sys.version_info[0] == 2

if PY2:  # pragma: no cover - exercised on the 2.7.5 test container
    import ConfigParser as configparser  # noqa: F401
    from pipes import quote as shell_quote  # noqa: F401
    text_type = unicode  # noqa: F821
    string_types = (str, unicode)  # noqa: F821

    def getcwd():
        return os.getcwdu()
else:
    import configparser  # noqa: F401
    from shlex import quote as shell_quote  # noqa: F401
    text_type = str
    string_types = (str,)
    getcwd = os.getcwd


def read_config_file(parser, fh, name):
    """ConfigParser.read_file (py3) / readfp (py2)."""
    if hasattr(parser, 'read_file'):
        parser.read_file(fh, name)
    else:  # pragma: no cover
        parser.readfp(fh, name)


def to_text(value, encoding='utf-8'):
    """Return value as text (unicode on py2)."""
    if isinstance(value, bytes):
        return value.decode(encoding, 'replace')
    return text_type(value)


def show(value):
    """Quote a value for a user message: 'text', non-printables escaped.
    (Avoids %r, which prints u'...' on Python 2.)"""
    out = []
    for ch in to_text(value):
        if ' ' <= ch <= '~':
            out.append(ch)
        elif ch == '\t':
            out.append('\\t')
        elif ord(ch) < 256:
            out.append('\\x%02x' % ord(ch))
        else:
            out.append('\\u%04x' % ord(ch))
    return "'" + ''.join(out) + "'"
