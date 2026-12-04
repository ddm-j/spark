#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Try the job view without LS-DYNA: a fake job on the fake cluster.

    tests/demo.py                  start a demo job and open the job view
    tests/demo.py --replay         replay the real R14.2 log (warnings etc.),
                                   then carry on with the same dt
    tests/demo.py --busy 20        n006 is "busy" for 20 s first (try s = cancel)
    tests/demo.py --pace 0.2       seconds per cycle line (default 0.5)
    tests/demo.py --steps 600      cycle lines in the synthetic run (default 1800)
    tests/demo.py --form           open the config form first (as plain `spark run`)
    tests/demo.py --runlist        a runlist of 5 short fake runs, in the queue view
                                   (run 3 loses its dyn.k after the start: FAIL)

    tests/demo.py queue            the queue view again (or any `spark queue ...`)

    tests/demo.py attach           any spark command, run against the demo job
    tests/demo.py stop | kill | ls

Safe on the head node: the fake ssh, mpirun and lstc_qkill from tests/stubs
come first on PATH, so nothing reaches the real nodes or the license server.
Everything lives in /tmp/spark-demo-$USER (HOME is redirected there too, so
your real ~/.spark is not touched).  Works with Python 2.7.5 and 3.
"""
from __future__ import absolute_import, division, print_function

import argparse
import getpass
import os
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
SPARK = os.path.join(REPO, 'bin', 'spark')
STUBS = os.path.join(HERE, 'stubs')
REPLAY_LOG = os.path.join(HERE, 'artifacts', 'r14_2', 'stdout_sw1_stop.log')
PASSTHROUGH = ('attach', 'stop', 'kill', 'ls', 'queue')
RUNLIST_CASES = 5

SETTINGS = """[supervisor]
heartbeat = 2
lost_after = 30
kill_grace = 5
status_poll = 0
busy_retry = 2
keep_finished_days = 1
data_poll = 2
"""


def demo_dir():
    return '/tmp/spark-demo-%s' % getpass.getuser()


def env_for(base):
    env = dict(os.environ)
    env.update({
        'PATH': STUBS + os.pathsep + os.environ.get('PATH', ''),
        'HOME': os.path.join(base, 'home'),
        'SPARK_DYNA_HOME': os.path.join(base, 'site'),
        'SPARK_STUB_LOG': os.path.join(base, 'stub.log'),
        'SPARK_STUB_PYTHON': sys.executable,
    })
    for key in ('SPARK_STUB_BUSY', 'SPARK_STUB_BUSY_WHILE', 'SPARK_STUB_DOWN',
                'SPARK_STUB_MPIRUN_MODE', 'SPARK_STUB_DYNA_REPLAY'):
        env.pop(key, None)
    return env


def spark(base, args, extra=None, cwd=None):
    env = env_for(base)
    env.update(extra or {})
    return subprocess.call([sys.executable, SPARK] + list(args),
                           cwd=cwd or os.path.join(base, 'run'), env=env)


def end_runlist(base):
    """Stop a demo queue left from last time: pause it, kill its runs."""
    rl = os.path.join(base, 'rl')
    if not os.path.isdir(os.path.join(rl, '.spark')):
        return
    devnull = open(os.devnull, 'w')
    env = env_for(base)
    subprocess.call([sys.executable, SPARK, 'queue', 'pause'], cwd=rl, env=env,
                    stdout=devnull, stderr=devnull)
    for i in range(1, RUNLIST_CASES + 1):
        subprocess.call([sys.executable, SPARK, 'kill', '-y', os.path.join(rl, 'case%02d' % i)],
                        cwd=rl, env=env, stdout=devnull, stderr=devnull)
    subprocess.call([sys.executable, SPARK, 'queue', 'end'], cwd=rl, env=env,
                    stdout=devnull, stderr=devnull)


def setup(base):
    if not base.startswith('/tmp/spark-demo-'):
        raise SystemExit('refusing to use %s' % base)
    if os.path.isdir(base):
        # stop a demo job (or queue) still running from last time before wiping it
        spark(base, ['kill', '-y'])
        end_runlist(base)
        shutil.rmtree(base)
    for sub in ('home', 'site', 'run'):
        os.makedirs(os.path.join(base, sub))
    for name in ('versions.ini', 'defaults.cfg'):
        shutil.copy(os.path.join(REPO, 'site', name), os.path.join(base, 'site'))
    with open(os.path.join(base, 'site', 'spark.ini'), 'w') as fh:
        fh.write(SETTINGS)
    shutil.copy(os.path.join(REPO, 'legacy', 'runjob.cfg'), os.path.join(base, 'run'))
    open(os.path.join(base, 'run', 'dyn.k'), 'w').close()


def main(argv):
    base = demo_dir()
    if argv and argv[0] in PASSTHROUGH:
        if not os.path.isdir(os.path.join(base, 'run')):
            raise SystemExit('no demo yet: run tests/demo.py first')
        if argv[0] == 'queue':
            return spark(base, argv, cwd=os.path.join(base, 'rl'))
        return spark(base, argv)

    p = argparse.ArgumentParser(description='Start a fake job and open the job view.')
    p.add_argument('--replay', action='store_true',
                   help='replay the real R14.2 log captured on the cluster')
    p.add_argument('--busy', type=float, default=0, metavar='SECONDS',
                   help='make n006 busy for this long before the job can start')
    p.add_argument('--pace', type=float, default=None, metavar='SECONDS',
                   help='seconds per cycle line (default 0.5)')
    p.add_argument('--steps', type=int, default=1800,
                   help='cycle lines in the synthetic run (default 1800)')
    p.add_argument('--form', action='store_true',
                   help='open the config form first, like a plain "spark run"')
    p.add_argument('--runlist', action='store_true',
                   help='a runlist of %d short fake runs, in the queue view' % RUNLIST_CASES)
    args = p.parse_args(argv)

    setup(base)
    if args.runlist:
        return runlist_demo(base, args)
    pace = args.pace if args.pace is not None else 0.5
    extra = {'SPARK_STUB_DYNA_PACE': str(pace), 'SPARK_STUB_DYNA_STEPS': str(args.steps),
             'SPARK_STUB_DYNA_STATE_BYTES': '200000'}
    if args.replay:
        extra['SPARK_STUB_DYNA_REPLAY'] = REPLAY_LOG
        extra['SPARK_STUB_DYNA_REPLAY_EXTEND'] = str(args.steps)
    if args.busy > 0:
        flag = os.path.join(base, 'busy')
        open(flag, 'w').close()
        extra['SPARK_STUB_BUSY'] = 'n006'
        extra['SPARK_STUB_BUSY_WHILE'] = flag
        # frees the node later, in the background
        subprocess.Popen(['sh', '-c', 'sleep %s; rm -f "%s"' % (args.busy, flag)],
                         stdin=open(os.devnull), stdout=open(os.devnull, 'w'),
                         stderr=subprocess.STDOUT, preexec_fn=os.setsid)
    print('demo run directory: %s/run (fake cluster: nothing real is touched)' % base)
    rc = spark(base, ['run'] if args.form else ['run', '-y'], extra)
    print('\nback to it:  tests/demo.py attach      end it:  tests/demo.py kill -y')
    return rc


def runlist_demo(base, args):
    rl = os.path.join(base, 'rl')
    os.makedirs(rl)
    for i in range(1, RUNLIST_CASES + 1):
        os.makedirs(os.path.join(rl, 'case%02d' % i))
        open(os.path.join(rl, 'case%02d' % i, 'dyn.k'), 'w').close()
    with open(os.path.join(rl, 'runlist.dat'), 'w') as fh:
        fh.write(''.join('case%02d\n' % i for i in range(1, RUNLIST_CASES + 1)))
    pace = args.pace if args.pace is not None else 0.25
    steps = args.steps if args.steps != 1800 else 120
    extra = {'SPARK_STUB_DYNA_PACE': str(pace), 'SPARK_STUB_DYNA_STEPS': str(steps),
             'SPARK_STUB_DYNA_STATE_BYTES': '200000'}
    # run 3 loses its dyn.k after the start: it shows as FAIL, the queue goes on
    gone = os.path.join(rl, 'case03', 'dyn.k')
    subprocess.Popen(['sh', '-c', 'sleep 5; rm -f "%s"' % gone],
                     stdin=open(os.devnull), stdout=open(os.devnull, 'w'),
                     stderr=subprocess.STDOUT, preexec_fn=os.setsid)
    print('demo runlist: %s/runlist.dat (fake cluster: nothing real is touched)' % rl)
    rc = spark(base, ['rl', '-y', 'runlist.dat'], extra, cwd=rl)
    print('\nback to it:  tests/demo.py queue      end it:  tests/demo.py queue halt -y')
    return rc


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
