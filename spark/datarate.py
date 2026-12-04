# -*- coding: utf-8 -*-
"""How much data a run writes, and whether it fits on the disk.

LS-DYNA writes its output on problem-time intervals (a d3plot state every
dt of simulation time), so a run's data grows with problem time.  The
supervisor samples (wall, problem time, bytes) while the run goes; the
views project the final size from the recent slope (bytes per unit of
problem time), which leaves out the large first d3plot state (geometry),
and compare what is still to come with the free space on the data disk
(/work, re-measured every DISK_EVERY seconds: other people write there too).
"""
from __future__ import absolute_import, division, print_function, unicode_literals

import io
import os
import time

from . import jobstate, parse_dyna, sitecfg

SAMPLES_NAME = 'data.json'
MAX_SAMPLES = 400              # older samples are thinned out beyond this
DISK_EVERY = 30.0              # seconds between free-space measurements in a view
DEFAULT_DISK = '/work'
TIGHT = 0.8                    # yellow once the data to come needs this share of the free space

MEASURING = 'measuring'
OK = 'ok'
TIGHT_FIT = 'tight'
NO_FIT = 'nofit'


# -- measuring (the supervisor) ------------------------------------------------
def output_bytes(run_dir, since):
    """Bytes in the files directly in run_dir written since `since` (the
    run's start): everything the run writes, results or not."""
    total = 0
    try:
        names = os.listdir(run_dir)
    except OSError:
        return 0
    for name in names:
        if name == jobstate.STATE_DIR:
            continue
        try:
            st = os.lstat(os.path.join(run_dir, name))
        except OSError:
            continue
        if (st.st_mode & 0o170000) == 0o100000 and st.st_mtime >= since - 2:
            total += st.st_size
    return total


def last_problem_time(log_path, size=65536):
    """Problem time of the last cycle line in the tail of spark.log."""
    try:
        with open(log_path, 'rb') as fh:
            fh.seek(0, 2)
            end = fh.tell()
            fh.seek(max(0, end - size))
            text = fh.read().decode('latin-1')
    except (IOError, OSError):
        return None
    p = parse_dyna.Progress()
    p.feed_text(text)
    return p.t


def samples_path(run_dir):
    return jobstate.path(run_dir, SAMPLES_NAME)


def read_samples(run_dir, job_id=None):
    """[(wall, t, bytes)] for job_id (any job when None)."""
    data = jobstate.read_json(samples_path(run_dir))
    if not data or (job_id and data.get('job_id') != job_id):
        return []
    return [tuple(s) for s in data.get('samples') or []]


def add_sample(run_dir, job_id, sample, old=None):
    samples = list(old if old is not None else read_samples(run_dir, job_id))
    if samples and sample[1] is None:
        sample = (sample[0], samples[-1][1], sample[2])
    samples.append(sample)
    if len(samples) > MAX_SAMPLES:              # keep the first and every other one after
        samples = samples[:1] + samples[1:-1][::2] + samples[-1:]
    jobstate.write_json(samples_path(run_dir), {'job_id': job_id,
                                                'samples': [list(s) for s in samples]})
    return samples


# -- projecting -----------------------------------------------------------------
class RunData(object):
    """written: bytes so far; final: projected bytes at the end (None while
    measuring); per_hour: bytes per wall hour (None while measuring)."""

    def __init__(self, written=0, final=None, per_hour=None):
        self.written = written
        self.final = final
        self.per_hour = per_hour

    @property
    def to_come(self):
        if self.final is None:
            return None
        return max(0, self.final - self.written)


def project(samples, term_time):
    """RunData from (wall, t, bytes) samples and the termination time."""
    samples = [s for s in samples if s[1] is not None]
    if not samples:
        return RunData()
    last = samples[-1]
    data = RunData(written=last[2])
    # the reference: the first sample after the first growth (state 0, the
    # geometry, is written by then), so the slope is the per-state rate
    ref = None
    for s in samples:
        if s[2] > samples[0][2]:
            ref = s
            break
    if ref is None or ref is last:
        return data
    grew = len(set(s[2] for s in samples if s[0] >= ref[0]))
    dt, dw = last[1] - ref[1], last[0] - ref[0]
    if grew < 3 or dt <= 0 or dw <= 0 or last[2] <= ref[2]:
        return data
    data.per_hour = (last[2] - ref[2]) / dw * 3600.0
    if term_time and term_time > last[1]:
        data.final = last[2] + (last[2] - ref[2]) / dt * (term_time - last[1])
    elif term_time:
        data.final = last[2]
    return data


def fit(to_come, free):
    """OK / TIGHT_FIT / NO_FIT / MEASURING for data still to come against
    the free space (both bytes)."""
    if to_come is None or free is None:
        return MEASURING
    if to_come > free:
        return NO_FIT
    if to_come > TIGHT * free:
        return TIGHT_FIT
    return OK


# -- the disk ---------------------------------------------------------------------
def disk_setting():
    """[data] disk = PATH in spark.ini (site, then user); /work by default."""
    from ._compat import configparser, read_config_file
    value = DEFAULT_DISK
    for path in (sitecfg.site_file('spark.ini'), sitecfg.user_file('spark.ini')):
        if not os.path.isfile(path):
            continue
        parser = configparser.RawConfigParser()
        try:
            with io.open(path, encoding='utf-8') as fh:
                read_config_file(parser, fh, path)
        except (configparser.Error, IOError, OSError):
            continue
        if parser.has_option('data', 'disk'):
            value = parser.get('data', 'disk').strip() or value
    return value


def disk_path(run_dir):
    """The disk to measure: the setting, or the run's own filesystem where
    that does not exist (e.g. off the cluster)."""
    path = disk_setting()
    return path if os.path.isdir(path) else run_dir


def free_bytes(path):
    try:
        st = os.statvfs(path)
    except (OSError, AttributeError):
        return None
    return st.f_bavail * st.f_frsize


class Disk(object):
    """Free space on the data disk, measured again every DISK_EVERY seconds."""

    def __init__(self, run_dir, every=DISK_EVERY):
        self.path = disk_path(run_dir)
        self.every = every
        self.free = None
        self.at = 0.0

    def refresh(self, now=None):
        """True when a new measurement differs from the last one."""
        now = now or time.time()
        if self.at and now - self.at < self.every:
            return False
        old, self.free, self.at = self.free, free_bytes(self.path), now
        return old is not None and old != self.free


def results_bytes(run_dir):
    """Bytes the cleanup at the start of this run will free (its old results)."""
    from . import cleanup
    total = 0
    try:
        names = cleanup.strict_targets(run_dir)
    except OSError:
        return 0
    for name in names:
        p = os.path.join(run_dir, name)
        try:
            if os.path.isfile(p) and not os.path.islink(p):
                total += os.path.getsize(p)
            elif os.path.isdir(p) and not os.path.islink(p):
                for root, _, files in os.walk(p):
                    for f in files:
                        try:
                            total += os.lstat(os.path.join(root, f)).st_size
                        except OSError:
                            pass
        except OSError:
            pass
    return total


def size_text(n):
    if n is None:
        return '--'
    for unit, div in (('TB', 1e12), ('GB', 1e9), ('MB', 1e6), ('kB', 1e3)):
        if n >= div:
            v = n / div
            return '%.0f %s' % (v, unit) if v >= 100 else '%.1f %s' % (v, unit)
    return '%d B' % n
