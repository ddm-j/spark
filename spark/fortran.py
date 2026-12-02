# -*- coding: utf-8 -*-
"""Emulation of the gfortran (libgfortran) sequential formatted reads used by
runjob.f: Aw reads, non-advancing Aw reads, BACKSPACE and single-item
list-directed reads.  Verified against real binaries by tests/golden and
tests/tools/fuzz_compat.py (reference: gfortran 13; constructs whose
meaning differs between Fortran runtimes, such as ';', raise Ambiguous).
"""
from __future__ import absolute_import, division, print_function, unicode_literals

import re


class EndOfFile(Exception):
    pass


class ReadError(Exception):
    pass


class Ambiguous(Exception):
    """Input whose meaning depends on the Fortran compiler/runtime version
    (e.g. ';', an error with gfortran >= 9, a separator with older ones)."""


NULL = 'null'
SLASH = 'slash'
VALUE = 'value'
INT_MIN, INT_MAX = -2 ** 31, 2 ** 31 - 1
LIST_SEPARATORS = ' \t,/'


def records(text):
    """Split text into Fortran records the way gfortran reads them on Linux
    (a trailing CR before LF is dropped)."""
    if not text:
        return []
    recs = text.split('\n')
    if text.endswith('\n'):
        recs.pop()
    return [r[:-1] if r.endswith('\r') else r for r in recs]


class FortranFile(object):
    """Just enough of a gfortran sequential formatted unit for runjob.f."""

    def __init__(self, records):
        self.records = records
        self.pos = 0                       # index of the next record

    def backspace(self):
        if self.pos > 0:
            self.pos -= 1

    def read_a(self, width):
        """read(u,'(Aw)') -> blank-padded first `width` chars of a record."""
        if self.pos >= len(self.records):
            raise EndOfFile()
        rec = self.records[self.pos]
        self.pos += 1
        return rec[:width].ljust(width)

    def skip_nonadvancing(self, width):
        """read(u,'(Aw)',advance='no'): returns the column reached."""
        if self.pos >= len(self.records):
            raise EndOfFile()
        if len(self.records[self.pos]) < width:
            raise ReadError('End of record')
        return width

    def list_item(self, col=0, integer=False):
        """One list-directed item (gfortran rules), starting at column `col`
        of the current record.  Returns (kind, value, record_index); the unit
        is left at the record after the one the item ended in."""
        i = self.pos
        crossed = False          # did the search pass an end of record?
        while True:
            if i >= len(self.records):
                raise EndOfFile()
            rec = self.records[i]
            while col < len(rec) and rec[col] in ' \t':
                col += 1
            if col < len(rec):
                if crossed and rec[col] == ',':
                    # After an end of record gfortran's finish_separator()
                    # eats one comma as a separator, not as a null value.
                    col += 1
                    while col < len(rec) and rec[col] in ' \t':
                        col += 1
                    if col >= len(rec):
                        i += 1
                        col = 0
                        continue
                break
            crossed = True
            i += 1
            col = 0
        self.pos = i + 1
        ch = rec[col]
        if ch == ';':
            raise Ambiguous()
        if ch == ',':
            return NULL, None, i
        if ch == '/':
            return SLASH, None, i
        if ch in '\'"':
            if integer:
                raise ReadError('Bad integer for item 1 in list input')
            value, last = self._delimited(i, col)
            self.pos = last + 1
            return VALUE, value, min(last, len(self.records) - 1)
        end = col
        while end < len(rec) and rec[end] not in LIST_SEPARATORS:
            end += 1
        token = rec[col:end]
        if ';' in token:
            raise Ambiguous()
        m = re.match(r'(\d+)\*(.*)\Z', token)
        if m:
            if int(m.group(1)) == 0:
                raise ReadError('Zero repeat count in item 1 of list input')
            token = m.group(2)
            if token == '':
                return NULL, None, i
        if integer:
            if not re.match(r'[+-]?\d+\Z', token):
                raise ReadError('Bad integer for item 1 in list input')
            value = int(token)
            if not INT_MIN <= value <= INT_MAX:
                raise ReadError('Integer overflow while reading item 1')
            return VALUE, value, i
        return VALUE, token, i

    def _delimited(self, i, col):
        """Quoted string; may span records (record ends are dropped).
        Returns (value, index of the record it ended in).  At end of file
        gfortran keeps what it has and leaves the unit at end of file."""
        quote = self.records[i][col]
        col += 1
        out = []
        while True:
            rec = self.records[i]
            while col < len(rec):
                ch = rec[col]
                if ch == quote:
                    if col + 1 < len(rec) and rec[col + 1] == quote:
                        out.append(quote)
                        col += 2
                        continue
                    # gfortran requires a value separator after the closing quote
                    if col + 1 < len(rec) and rec[col + 1] not in LIST_SEPARATORS:
                        raise ReadError('Bad character after delimited string')
                    return ''.join(out), i
                out.append(ch)
                col += 1
            i += 1
            col = 0
            if i >= len(self.records):
                return ''.join(out), len(self.records) - 1
