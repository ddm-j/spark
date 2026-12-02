# -*- coding: utf-8 -*-
"""Parsers for LS-DYNA output, written against real R14.2 MPP captures
(tests/artifacts/r14_2/).

Everything here is tolerant: unknown lines are ignored, malformed numbers
become None, and no input can raise.  Feed stdout (spark.log) one line at a
time to `Progress.feed`.

What stdout gives us (real examples):

  cycle line   "   16501 t 1.9536E-03 dt 1.18E-07 write d3dump01 file          12/02/26 14:52:03"
  end time     " termination time                  = 6.500E-02"
  estimates    " estimated clock time to complete  =     90701 sec (      25 hrs 11 mins)"
  warnings     " *** Warning 40487 (SOL+487) (processor # 62)"
  stop         " *** Sense switch: sw1. detected in kill file"
               " *** termination due to sense switch: sw1. ***"
  end          " N o r m a l    t e r m i n a t i o n                          12/02/26 14:52:06"
  Ctrl-C       "[mpiexec@host] Sending Ctrl-C to processes as requested"
               " .enter sense switch:"
               "Ctrl-C caught... cleaning up processes"
"""
from __future__ import absolute_import, division, print_function, unicode_literals

import calendar
import collections
import re

NORMAL_RE = re.compile(r'N\s*o\s*r\s*m\s*a\s*l\s+t\s*e\s*r\s*m\s*i\s*n\s*a\s*t\s*i\s*o\s*n')
ERROR_RE = re.compile(r'E\s*r\s*r\s*o\s*r\s+t\s*e\s*r\s*m\s*i\s*n\s*a\s*t\s*i\s*o\s*n')
SENSE_STOP_RE = re.compile(r'termination due to sense switch:\s*sw[1d]\.')

_CYCLE_RE = re.compile(r'^\s*(\d+)\s+t\s+(\S+)\s+dt\s+(\S+)\s*(.*?)\s*'
                       r'(\d\d)/(\d\d)/(\d\d)\s+(\d\d):(\d\d):(\d\d)\s*$')
_TERM_RE = re.compile(r'^\s*termination time\s*=\s*(\S+)')
_EST_RE = re.compile(r'^\s*estimated (total cpu time|cpu time to complete|total clock time|'
                     r'clock time to complete)\s*=\s*(\d+)\s*sec')
_BANNER_RE = re.compile(r'^\s*\|\s*(Version|Revision|Precision|Hostname)\s*:\s*(.*?)\s*\|\s*$')
_PROCS_RE = re.compile(r'MPP execution with\s+(\d+)\s+procs')
_DATE_RE = re.compile(r'^\s*Date:\s*(\d\d)/(\d\d)/(\d{4})\s+Time:\s*(\d\d):(\d\d):(\d\d)')
_WARN_RE = re.compile(r'\*\*\*\s*Warning\s+(\d+)\s*\(([A-Za-z]+\+\d+)\)')
_ERR_RE = re.compile(r'\*\*\*\s*Error\s+(\d+)\s*\(([A-Za-z]+\+\d+)\)')
_ERR_ANY_RE = re.compile(r'\*\*\*\s*Error\b')
_SENSE_RE = re.compile(r'Sense switch:\s*(\S+)\s+detected')
_D3HSP_TERM_RE = re.compile(r'^\s*termination time\.{3,}\s*(\S+)\s*$')
_FORTRAN_EXP_RE = re.compile(r'^([-+]?(?:\d+\.?\d*|\.\d+))([-+]\d+)$')

EST_KEYS = {
    'total cpu time': 'cpu_total',
    'cpu time to complete': 'cpu_left',
    'total clock time': 'clock_total',
    'clock time to complete': 'clock_left',
}

RUNNING, ENDED_NORMAL, ENDED_STOP, ENDED_ERROR, ABORTED = (
    'running', 'normal', 'stopped', 'error', 'aborted')


def fortran_float(text):
    """'1.9536E-03', '1.9536-103' (Fortran drops the E) or '0.65E-1'; None
    if it is not a number."""
    try:
        return float(text)
    except (TypeError, ValueError):
        pass
    m = _FORTRAN_EXP_RE.match(text or '')
    if m:
        try:
            return float(m.group(1)) * 10.0 ** int(m.group(2))
        except (ValueError, OverflowError):
            return None
    return None


def _stamp(mm, dd, yy, hh, mi, ss):
    """Seconds for a cycle-line stamp.  Only differences are used, so the
    time zone does not matter."""
    year = int(yy)
    year += 2000 if year < 100 else 0
    try:
        return calendar.timegm((year, int(mm), int(dd), int(hh), int(mi), int(ss), 0, 0, 0))
    except (ValueError, OverflowError):
        return None


class Progress(object):
    """Run progress built incrementally from LS-DYNA stdout."""

    HISTORY = 4000
    EVENTS = 12

    def __init__(self):
        self.lines = 0
        self.banner = {}               # Version / Revision / Precision / Hostname
        self.procs = None
        self.started = None            # 'MM/DD/YYYY HH:MM:SS' from the Date: line
        self.term_time = None
        self.cycle = None
        self.t = None
        self.dt = None
        self.event = None
        self.stamp = None              # text of the last cycle-line stamp
        self.points = collections.deque(maxlen=self.HISTORY)   # (seconds, t, cycle)
        self.dts = collections.deque(maxlen=self.HISTORY)      # dt per cycle line
        self.d3plots = 0
        self.dumps = 0
        self.estimates = {}            # cpu_total, cpu_left, clock_total, clock_left
        self.estimates_t = None        # problem time when the estimates were printed
        self.warnings = collections.Counter()   # '40487 (SOL+487)' -> count
        self.capped = set()            # codes LS-DYNA stopped printing (> 50)
        self.errors = collections.Counter()
        self.events = collections.deque(maxlen=self.EVENTS)    # notable lines
        self.ending = RUNNING
        self.sense_switch = None       # last sense switch LS-DYNA reported
        self.ctrl_c = 0                # Ctrl-Cs mpiexec passed on
        self.at_prompt = False         # LS-DYNA waiting at "enter sense switch:"

    # -- input ---------------------------------------------------------------
    def feed(self, line):
        """Take one stdout line (text, without or with its newline)."""
        try:
            self._feed(line.rstrip('\r\n'))
        except Exception:              # never let odd output break the TUI
            pass
        self.lines += 1

    def feed_text(self, text):
        for line in text.splitlines():
            self.feed(line)

    def _note(self, text):
        self.events.append((self.stamp, text.strip()))

    def _feed(self, line):
        s = line.lstrip()
        if not s:
            return
        head = s[:1]
        if head.isdigit():
            m = _CYCLE_RE.match(line)
            if m:
                self._cycle(m)
                return
        if head == '*':
            m = _WARN_RE.match(s)
            if m:
                self.warnings['%s (%s)' % (m.group(1), m.group(2))] += 1
                return
            m = _ERR_RE.match(s)
            if m:
                self.errors['%s (%s)' % (m.group(1), m.group(2))] += 1
                self._note(s)
                return
            if _ERR_ANY_RE.match(s):
                self.errors['other'] += 1
                self._note(s)
                return
            m = _SENSE_RE.search(s)
            if m:
                self.sense_switch = m.group(1)
                self._note(s)
                return
            if 'termination due to sense switch' in s:
                self._note(s)
                if SENSE_STOP_RE.search(s):
                    self.ending = ENDED_STOP
                return
        if head == '|':
            m = _BANNER_RE.match(line)
            if m:
                self.banner.setdefault(m.group(1), m.group(2))
            return
        if s.startswith('Message ') and 'exceeds' in s:
            m = re.match(r'Message\s+(\d+)\s*\(([A-Za-z]+\+\d+)\)', s)
            if m:
                self.capped.add('%s (%s)' % (m.group(1), m.group(2)))
            return
        if s.startswith('termination time'):
            m = _TERM_RE.match(line)
            if m:
                value = fortran_float(m.group(1))
                if value:
                    self.term_time = value
            return
        if s.startswith('estimated '):
            m = _EST_RE.match(line)
            if m:
                self.estimates[EST_KEYS[m.group(1)]] = int(m.group(2))
                self.estimates_t = self.t
            return
        if s.startswith('MPP execution'):
            m = _PROCS_RE.search(s)
            if m:
                self.procs = int(m.group(1))
            return
        if s.startswith('Date:') and self.started is None:
            m = _DATE_RE.match(line)
            if m:
                self.started = '%s/%s/%s %s:%s:%s' % m.groups()
            return
        if NORMAL_RE.search(s):
            if self.ending == RUNNING:
                self.ending = ENDED_NORMAL
                self._note('Normal termination')
            return
        if ERROR_RE.search(s):
            self.ending = ENDED_ERROR
            self._note('Error termination')
            return
        if 'Sending Ctrl-C to processes' in s:
            self.ctrl_c += 1
            self._note('mpiexec: Ctrl-C passed to LS-DYNA')
            return
        if 'enter sense switch:' in s:
            # the abort message can follow on the same line:
            # " .enter sense switch:Ctrl-C caught... cleaning up processes"
            self.at_prompt = True
            self._note('LS-DYNA is waiting at its sense-switch prompt')
        if 'Ctrl-C caught' in s or 'APPLICATION TERMINATED' in s:
            if self.ending == RUNNING:
                self.ending = ABORTED
            self._note(s[s.find('Ctrl-C caught'):] if 'Ctrl-C caught' in s else s)
            return

    def _cycle(self, m):
        cycle = int(m.group(1))
        t = fortran_float(m.group(2))
        dt = fortran_float(m.group(3))
        if t is None:
            return
        self.cycle, self.t = cycle, t
        if dt is not None:
            self.dt = dt
            self.dts.append(dt)
        self.event = m.group(4).strip() or None
        self.stamp = '%s/%s/%s %s:%s:%s' % m.groups()[4:10]
        seconds = _stamp(*m.groups()[4:10])
        if seconds is not None:
            self.points.append((seconds, t, cycle))
        event = self.event or ''
        if 'd3plot' in event:
            self.d3plots += 1
        elif 'd3dump' in event or 'runrsf' in event:
            self.dumps += 1

    # -- derived -------------------------------------------------------------
    def fraction(self):
        """Problem time / termination time in [0, 1], or None."""
        if self.t is None or not self.term_time:
            return None
        return max(0.0, min(1.0, self.t / self.term_time))

    def rate(self, window=1800):
        """Problem time per wall second, over the last `window` seconds of
        cycle lines (all of them if that is too few)."""
        if len(self.points) < 2:
            return None
        last = self.points[-1]
        first = None
        for p in self.points:
            if p[0] >= last[0] - window:
                first = p
                break
        if first is None or last[0] - first[0] <= 0 or first is last:
            first = self.points[0]
        span = last[0] - first[0]
        if span <= 0 or last[1] <= first[1]:
            return None
        return (last[1] - first[1]) / span

    def eta(self):
        """Wall seconds left from the last cycle line, from the observed
        rate; None when unknown."""
        rate = self.rate()
        if rate is None or not self.term_time or self.t is None:
            return None
        return max(0.0, (self.term_time - self.t) / rate)

    def dt_range(self):
        if not self.dts:
            return None
        return min(self.dts), max(self.dts)

    def top_warnings(self, n=3):
        return self.warnings.most_common(n)


def parse_estimates(text):
    """status.out (or any text): {'clock_left': seconds, ...}."""
    out = {}
    for line in text.splitlines():
        m = _EST_RE.match(line)
        if m:
            out[EST_KEYS[m.group(1)]] = int(m.group(2))
    return out


def d3hsp_termination_time(path, max_bytes=16 * 1024 * 1024):
    """The *CONTROL_TERMINATION echo in d3hsp ("termination time.....  0.6500E-01"),
    or None.  Only a fallback: stdout normally has it."""
    try:
        with open(path, 'rb') as fh:
            read = 0
            for raw in fh:
                read += len(raw)
                if read > max_bytes:
                    return None
                if b'termination time.' not in raw:
                    continue
                m = _D3HSP_TERM_RE.match(raw.decode('latin-1'))
                if m:
                    return fortran_float(m.group(1))
    except (IOError, OSError):
        return None
    return None
