# -*- coding: utf-8 -*-
"""Run the real runjob v2.08 (compiled from legacy/runjob.f) against the stub
cluster and report what it did.  Development tool: needs gfortran and runs
under Python 3 on the development host (not part of the 2.7.5 test suite).
"""
from __future__ import absolute_import, division, print_function, unicode_literals

import os
import shutil
import subprocess
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))
STUBS = os.path.join(REPO, 'tests', 'stubs')
SOURCE = os.path.join(REPO, 'legacy', 'runjob.f')

# The fixed run directory used for golden output (it appears in the commands).
GOLDEN_RUN_DIR = '/tmp/spark-golden/run'


def compile_reference(outdir):
    exe = os.path.join(outdir, 'runjob_v208')
    subprocess.check_call(['gfortran', '-std=legacy', '-O0', '-o', exe, SOURCE])
    return exe


class Outcome(object):
    def __init__(self, kind, detail, qkill=None, remaining=None, output=''):
        self.kind = kind          # APPFILE | STOP | CRASH | TIMEOUT
        self.detail = detail      # appfile line / stop message / error message
        self.qkill = qkill        # lstc_qkill argument string, if it was called
        self.remaining = remaining
        self.output = output

    def __repr__(self):
        return 'Outcome(%s, %r, qkill=%r)' % (self.kind, self.detail, self.qkill)


class Reference(object):
    def __init__(self, exe, run_dir=GOLDEN_RUN_DIR):
        self.exe = exe
        self.run_dir = run_dir
        self.log = os.path.join(os.path.dirname(run_dir), 'stub.log')

    def _reset(self):
        if os.path.isdir(self.run_dir):
            shutil.rmtree(self.run_dir)
        os.makedirs(self.run_dir)
        open(self.log, 'w').close()

    def run(self, cfg_bytes, kill_line=None, files=(), dirs=(), timeout=20):
        """Run runjob in a fresh run dir containing runjob.cfg = cfg_bytes."""
        self._reset()
        with open(os.path.join(self.run_dir, 'runjob.cfg'), 'wb') as fh:
            fh.write(cfg_bytes)
        for d in dirs:
            os.makedirs(os.path.join(self.run_dir, d))
        for f in files:
            open(os.path.join(self.run_dir, f), 'w').close()

        env = dict(os.environ)
        env['PATH'] = STUBS + os.pathsep + env.get('PATH', '')
        env['SPARK_STUB_LOG'] = self.log
        env['SPARK_STUB_MPIRUN_MODE'] = 'quick'
        if kill_line is not None:
            env['SPARK_STUB_KILL_LINE'] = kill_line
        else:
            env.pop('SPARK_STUB_KILL_LINE', None)
        env.pop('SPARK_STUB_BUSY', None)
        env.pop('SPARK_STUB_DOWN', None)

        try:
            proc = subprocess.run([self.exe], cwd=self.run_dir, env=env,
                                  stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                  stderr=subprocess.STDOUT, timeout=timeout)
        except subprocess.TimeoutExpired:
            return Outcome('TIMEOUT', '')
        output = proc.stdout.decode('latin-1')

        with open(self.log) as fh:
            log = fh.read().splitlines()
        qkill = None
        for line in log:
            if line.startswith('lstc_qkill '):
                qkill = line[len('lstc_qkill '):]

        remaining = sorted(os.listdir(self.run_dir))
        appfile = os.path.join(self.run_dir, 'appfile')
        if 'Fortran runtime error' in output:
            msg = [l for l in output.splitlines() if 'Fortran runtime error' in l][0]
            kind, detail = 'CRASH', msg.split('Fortran runtime error:', 1)[1].strip()
        elif os.path.exists(appfile):
            with open(appfile, 'rb') as fh:
                data = fh.read().decode('latin-1')
            assert data.endswith('\n') and data.count('\n') == 1, repr(data)
            kind, detail = 'APPFILE', data[:-1]
        else:
            msgs = [l.strip() for l in output.splitlines() if l.strip()]
            kind, detail = 'STOP', (msgs[-1] if msgs else '')
        if kind == 'CRASH' and os.path.exists(appfile):
            # crashed after writing the command (e.g. during license cleanup)
            with open(appfile, 'rb') as fh:
                detail = 'after appfile: ' + detail
        return Outcome(kind, detail, qkill, remaining, output)


def make_workspace():
    return tempfile.mkdtemp(prefix='spark-ref-')
