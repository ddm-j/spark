# -*- coding: utf-8 -*-
"""Shared test helpers (Python 2.7.5 and 3)."""
from __future__ import absolute_import, division, print_function, unicode_literals

import io
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
STUBS = os.path.join(HERE, 'stubs')
GOLDEN = os.path.join(HERE, 'golden')
SPARK = os.path.join(REPO, 'bin', 'spark')
GOLDEN_RUN_DIR = '/tmp/spark-golden/run'

if REPO not in sys.path:
    sys.path.insert(0, REPO)


def read_golden(name):
    """Rows (lists of tab-separated fields) and header comment lines."""
    rows, header = [], []
    with io.open(os.path.join(GOLDEN, name), encoding='latin-1') as fh:
        for line in fh:
            line = line.rstrip('\n')
            if line.startswith('# '):
                header.append(line[2:])
            elif line:
                rows.append(line.split('\t'))
    return rows, header


def example_cfg():
    with io.open(os.path.join(REPO, 'legacy', 'runjob.cfg'), encoding='latin-1',
                 newline='') as fh:
        return fh.read()


class TempDir(object):
    def __init__(self, prefix='spark-test-'):
        self.path = os.path.realpath(tempfile.mkdtemp(prefix=prefix))

    def __enter__(self):
        return self.path

    def __exit__(self, *exc):
        shutil.rmtree(self.path, ignore_errors=True)


def write(path, text):
    with io.open(path, 'w', encoding='latin-1', newline='') as fh:
        fh.write(text)


def read(path):
    with io.open(path, encoding='latin-1') as fh:
        return fh.read()


def stub_env(log, **extra):
    """Environment with the stub cluster first on PATH."""
    env = dict(os.environ)
    env['PATH'] = STUBS + os.pathsep + env.get('PATH', '')
    env['SPARK_STUB_LOG'] = log
    env['SPARK_STUB_PYTHON'] = sys.executable
    env.pop('SPARK_DYNA_HOME', None)
    for key in ('SPARK_STUB_BUSY', 'SPARK_STUB_DOWN', 'SPARK_STUB_BUSY_WHILE',
                'SPARK_STUB_DOWN_WHILE',
                'SPARK_STUB_MPIRUN_MODE', 'SPARK_STUB_KILL_LINE'):
        env.pop(key, None)
    for key, value in extra.items():
        env[key] = value
    return dict((str(k), str(v)) for k, v in env.items())


class Result(object):
    def __init__(self, rc, out, err):
        self.rc, self.out, self.err = rc, out, err

    def __repr__(self):
        return 'rc=%r\n--- stdout\n%s\n--- stderr\n%s' % (self.rc, self.out, self.err)


def run_spark(args, cwd, env, timeout=60):
    """Run bin/spark to completion with a hard timeout."""
    with open(os.devnull) as devnull:
        proc = subprocess.Popen([sys.executable, SPARK] + list(args), cwd=cwd, env=env,
                                stdin=devnull, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, preexec_fn=os.setsid)
    timer = threading.Timer(timeout, lambda: os.killpg(proc.pid, signal.SIGKILL))
    timer.start()
    try:
        out, err = proc.communicate()
    finally:
        timer.cancel()
    return Result(proc.returncode, out.decode('latin-1'), err.decode('latin-1'))


def wait_for(predicate, timeout=20, interval=0.05):
    end = time.time() + timeout
    while time.time() < end:
        if predicate():
            return True
        time.sleep(interval)
    return False
