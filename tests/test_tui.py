# -*- coding: utf-8 -*-
"""Headless TUI tests: the job view runs in a tmux pane; keys go in with
send-keys and the screen comes back with capture-pane.

Needs tmux on the machine running the tests.  The pane runs spark either
with this interpreter, or -- with SPARK_TUI_DOCKER=<container> -- inside a
running CentOS 7 container (Python 2.7.5) that mounts the repository and
/tmp at the same paths (tests/run_tests.sh tui sets this up).  The fake job
then also runs in that container, so hostnames and paths agree.
"""
from __future__ import absolute_import, division, print_function, unicode_literals

import os
import shutil
import signal
import subprocess
import sys
import time
import unittest

from tests import helpers
from tests.test_detached import FAST_SETTINGS

from spark import cfg, jobstate, qstate, registry
from spark._compat import shell_quote

TMUX = shutil.which('tmux') if hasattr(shutil, 'which') else None
if TMUX is None:
    for d in os.environ.get('PATH', '').split(os.pathsep):
        if os.path.exists(os.path.join(d, 'tmux')):
            TMUX = os.path.join(d, 'tmux')
DOCKER = os.environ.get('SPARK_TUI_DOCKER')
WIDTH, HEIGHT = 110, 34
CONTAINER_PATH = '/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin'


class TuiHarness(object):
    """Run spark in tmux panes against the stub cluster (no tests here)."""

    def setUp(self):
        self.tmp_ctx = helpers.TempDir(prefix='spark-tui-')
        self.tmp = self.tmp_ctx.__enter__()
        os.chmod(self.tmp, 0o777)
        self.log = os.path.join(self.tmp, 'stub.log')
        self.home = os.path.join(self.tmp, 'home')
        os.mkdir(self.home)
        self.site = os.path.join(self.tmp, 'site')
        os.mkdir(self.site)
        for name in ('versions.ini', 'defaults.cfg'):
            shutil.copy(os.path.join(helpers.REPO, 'site', name), self.site)
        helpers.write(os.path.join(self.site, 'spark.ini'), FAST_SETTINGS)
        self.run_dir = os.path.join(self.tmp, 'run')
        os.mkdir(self.run_dir)
        helpers.write(os.path.join(self.run_dir, 'runjob.cfg'), helpers.example_cfg())
        helpers.write(os.path.join(self.run_dir, 'dyn.k'), '')
        self.sock = os.path.join(self.tmp, 'tmux.sock')
        self.panes = 0

    def tearDown(self):
        subprocess.call([TMUX, '-S', self.sock, 'kill-server'],
                        stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        state = jobstate.read_state(self.run_dir) or {}
        if state.get('status') in jobstate.ACTIVE:
            self.spark_cmd('kill', '-y')
            helpers.wait_for(lambda: self.state().get('status') == jobstate.FINISHED, 20)
        self.tmp_ctx.__exit__(None, None, None)

    # -- running spark (here or in the container) ------------------------------
    def env(self, **extra):
        env = {'HOME': self.home, 'SPARK_DYNA_HOME': self.site, 'SPARK_STUB_LOG': self.log,
               'TERM': 'xterm', 'LANG': 'C', 'USER': 'tester'}
        if DOCKER:
            env['PATH'] = helpers.STUBS + ':' + CONTAINER_PATH
            env['SPARK_STUB_PYTHON'] = 'python'
        else:
            env['PATH'] = helpers.STUBS + os.pathsep + os.environ.get('PATH', '')
            env['SPARK_STUB_PYTHON'] = sys.executable
        env.update(extra)
        return env

    def argv(self, args, env, tty=False):
        if DOCKER:
            cmd = ['docker', 'exec', '-it' if tty else '-i', '-w', self.run_dir]
            for k in sorted(env):
                cmd += ['-e', '%s=%s' % (k, env[k])]
            return cmd + [DOCKER, 'python', helpers.SPARK] + list(args)
        return [sys.executable, helpers.SPARK] + list(args)

    def spark_cmd(self, *args, **extra):
        env = self.env(**extra)
        full = dict(os.environ)
        full.update(env)
        proc = subprocess.Popen(self.argv(args, env), cwd=self.run_dir, env=full,
                                stdin=open(os.devnull), stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE)
        out, err = proc.communicate()
        return proc.returncode, out.decode('latin-1') + err.decode('latin-1')

    def start_job(self, steps='600', pace='0.1', **extra):
        rc, out = self.spark_cmd('run', '-y', '-d', SPARK_STUB_DYNA_STEPS=steps,
                                 SPARK_STUB_DYNA_PACE=pace, **extra)
        self.assertEqual(rc, 0, out)
        self.wait_state(lambda s: s.get('status') == jobstate.RUNNING)

    def state(self):
        return jobstate.read_state(self.run_dir) or {}

    def wait_state(self, pred, timeout=30):
        self.assertTrue(helpers.wait_for(lambda: pred(self.state()), timeout),
                        'state never matched: %r' % self.state())

    # -- tmux --------------------------------------------------------------------
    def tmux(self, *args):
        return subprocess.check_output([TMUX, '-S', self.sock] + list(args)).decode(
            'utf-8', 'replace')

    def open_pane(self, *args, **extra):
        """Run spark ARGS in a fresh tmux window; returns its target."""
        env = self.env(**extra)
        cmd = ' '.join(shell_quote(a) for a in self.argv(args, env, tty=True))
        if not DOCKER:
            cmd = 'cd %s && env %s %s' % (shell_quote(self.run_dir), ' '.join(
                shell_quote('%s=%s' % kv) for kv in sorted(env.items())), cmd)
        # keep the pane after spark exits, so its last words can be read
        cmd += '; echo "[exit $?]"; sleep 60'
        self.panes += 1
        name = 'w%d' % self.panes
        if self.panes == 1:
            self.tmux('new-session', '-d', '-s', 't', '-n', name, '-x', str(WIDTH),
                      '-y', str(HEIGHT), cmd)
        else:
            self.tmux('new-window', '-t', 't', '-n', name, cmd)
        return 't:' + name

    def screen(self, target):
        return self.tmux('capture-pane', '-p', '-t', target)

    def keys(self, target, *keys):
        for k in keys:
            self.tmux('send-keys', '-t', target, k)
            time.sleep(0.15)

    def wait_screen(self, target, text, timeout=20, absent=False):
        def check():
            return (text in self.screen(target)) != absent
        ok = helpers.wait_for(check, timeout, 0.2)
        self.assertTrue(ok, '%r %s on screen:\n%s' % (
            text, 'still' if absent else 'never', self.screen(target)))



@unittest.skipIf(TMUX is None, 'tmux not installed')
class Tui(TuiHarness, unittest.TestCase):
    def test_interpreter(self):
        """The panes really run the interpreter this run is meant to test."""
        pane = self.open_pane('--version')
        self.wait_screen(pane, '[exit 0]')
        code = ['-c', 'import sys; print(sys.version.split()[0])']
        if DOCKER:
            # the same `docker exec ... python` the panes use, minus bin/spark
            argv = self.argv([], self.env())[:-1] + code
        else:
            argv = [sys.executable] + code
        out = subprocess.check_output(argv).decode().strip()
        if DOCKER:
            self.assertEqual(out, '2.7.5')
        else:
            self.assertEqual(out, sys.version.split()[0])

    def test_attach_shows_progress_and_tabs(self):
        self.start_job()
        pane = self.open_pane('attach')
        job = self.state()['job_id']
        self.wait_screen(pane, job)
        self.wait_screen(pane, 'State     running')
        self.wait_screen(pane, 'of 1.000E+00')          # termination time from stdout
        scr = self.screen(pane)
        for text in ('Progress  [', 'Cycle', 'n005,n006  (64 ranks)', 'ETA',
                     'q quit (job keeps running)', 's stop (sw1.)', 'K kill'):
            self.assertIn(text, scr)
        self.keys(pane, '2')
        self.wait_screen(pane, 'spark.log  lines')
        self.wait_screen(pane, 'following')
        log = os.path.join(self.run_dir, 'spark.log')
        self.assertTrue(helpers.wait_for(          # more than a screenful to scroll
            lambda: len(helpers.read(log).splitlines()) > 2 * HEIGHT, 30))
        self.keys(pane, 'PPage')
        self.wait_screen(pane, 'scrolled up')
        self.keys(pane, 'End')
        self.wait_screen(pane, 'following')
        self.keys(pane, '1')
        self.wait_screen(pane, 'Progress  [')

    def test_quit_and_ctrl_c_leave_the_job_running(self):
        self.start_job()
        pane = self.open_pane('attach')
        self.wait_screen(pane, 'State     running')
        self.keys(pane, 'q')
        self.wait_screen(pane, '[exit 0]')
        self.assertIn('left job %s running' % self.state()['job_id'], self.screen(pane))
        self.assertEqual(self.state()['status'], jobstate.RUNNING)
        # re-attach, then leave with Ctrl-C this time
        pane = self.open_pane('attach')
        self.wait_screen(pane, 'State     running')
        self.keys(pane, 'C-c')
        self.wait_screen(pane, '[exit 0]')
        time.sleep(0.5)
        self.assertEqual(self.state()['status'], jobstate.RUNNING)

    def test_stop_asks_then_writes_sw1(self):
        self.start_job()
        pane = self.open_pane('attach')
        self.wait_screen(pane, 'State     running')
        self.keys(pane, 's')
        self.wait_screen(pane, 'Stop the job gracefully?')
        self.keys(pane, 'n')                             # anything but y goes back
        self.wait_screen(pane, 'nothing done')
        self.wait_screen(pane, 'Stop the job gracefully?', absent=True)
        time.sleep(0.5)
        self.assertEqual(self.state()['status'], jobstate.RUNNING)
        self.keys(pane, 's')
        self.wait_screen(pane, 'Stop the job gracefully?')
        self.keys(pane, 'y')
        self.wait_screen(pane, 'finished: stopped')
        state = self.state()
        self.assertEqual(state['outcome'], jobstate.STOPPED)
        self.assertEqual([w[1] for w in state['d3kil_writes']].count('sw1.'), 1)
        self.keys(pane, 's')                             # nothing left to stop
        self.wait_screen(pane, 'Job already finished')

    def test_kill_asks_then_kills(self):
        self.start_job()
        pane = self.open_pane('attach')
        self.wait_screen(pane, 'State     running')
        self.keys(pane, 'k')                             # lower case does nothing
        self.wait_screen(pane, 'capital K')
        self.keys(pane, 'K')
        self.wait_screen(pane, 'Force kill the job?')
        self.keys(pane, 'y')
        self.wait_screen(pane, 'finished: killed')
        self.assertEqual(self.state()['outcome'], jobstate.KILLED)
        self.assertIn('Ctrl-C caught', helpers.read(os.path.join(self.run_dir, 'spark.log')))
        self.keys(pane, '2')
        self.wait_screen(pane, 'Ctrl-C caught')

    def test_resize(self):
        self.start_job()
        pane = self.open_pane('attach')
        self.wait_screen(pane, 'State     running')
        self.tmux('resize-window', '-t', pane, '-x', '60', '-y', '16')
        self.wait_screen(pane, 'Progress  [')
        self.tmux('resize-window', '-t', pane, '-x', '40', '-y', '10')
        self.wait_screen(pane, 'terminal too small')
        self.tmux('resize-window', '-t', pane, '-x', str(WIDTH), '-y', str(HEIGHT))
        self.wait_screen(pane, 'State     running')
        self.wait_screen(pane, 'terminal too small', absent=True)

    def test_run_opens_the_job_view_and_cancel_while_waiting(self):
        busy = os.path.join(self.tmp, 'busy')
        helpers.write(busy, '')
        pane = self.open_pane('run', '-y', SPARK_STUB_DYNA_STEPS='600',
                              SPARK_STUB_DYNA_PACE='0.1', SPARK_STUB_BUSY='n006',
                              SPARK_STUB_BUSY_WHILE=busy)
        self.wait_screen(pane, 'waiting for nodes')
        self.assertIn('s cancel', self.screen(pane))
        self.keys(pane, 's')
        self.wait_screen(pane, 'Cancel this job?')
        self.keys(pane, 'y')
        self.wait_screen(pane, 'finished: cancelled')
        self.assertFalse(os.path.exists(os.path.join(self.run_dir, 'kill_by_pid')))

    # -- the config form ------------------------------------------------------
    def test_form_edit_save_and_run(self):
        pane = self.open_pane('run', SPARK_STUB_DYNA_STEPS='600', SPARK_STUB_DYNA_PACE='0.1')
        self.wait_screen(pane, 'spark run  ' + self.run_dir)
        self.wait_screen(pane, '[x] n005  free')               # live node check
        self.wait_screen(pane, '[ ] n012  free')
        self.keys(pane, 'Down', 'Down', 'Space')               # + n007
        self.wait_screen(pane, '3 nodes, 96 ranks')
        self.keys(pane, *(['Down'] * 7))                        # Memory
        self.keys(pane, 'BSpace', 'BSpace', 'BSpace', '2', '5', '0')
        self.wait_screen(pane, '250_ Mwords')
        self.wait_screen(pane, '-hosts n005,n006,n007')
        self.keys(pane, 'Up', 'Space')                          # version list
        self.wait_screen(pane, 'LS-DYNA version')
        self.keys(pane, 'Down', 'Enter')
        self.wait_screen(pane, 'LS-DYNA version', absent=True)
        self.keys(pane, 'Enter')                                # save and run
        self.wait_screen(pane, 'State     running')
        self.wait_screen(pane, 'n005,n006,n007  (96 ranks)')
        path = os.path.join(self.run_dir, 'runjob.cfg')
        legacy = cfg.load_legacy(path)
        self.assertEqual((legacy.nodes, legacy.memory), ([5, 6, 7], 250))
        keys = registry.load().keys()
        self.assertEqual(legacy.version, keys[keys.index('1420s') + 1])
        self.assertEqual(cfg.load_strict(path)[0]['memory'], 250)
        self.assertEqual(helpers.read(jobstate.path(self.run_dir, 'runjob.cfg.bak')),
                         helpers.example_cfg())
        self.keys(pane, 'q')
        self.wait_screen(pane, '[exit 0]')
        self.assertIn('saved runjob.cfg', self.screen(pane))

    def test_form_busy_node_confirm_and_quit(self):
        busy = os.path.join(self.tmp, 'busy')
        helpers.write(busy, '')
        pane = self.open_pane('run', SPARK_STUB_BUSY='n006', SPARK_STUB_BUSY_WHILE=busy)
        self.wait_screen(pane, '[x] n006  busy: ls-dyna')
        self.keys(pane, 'Enter')
        self.wait_screen(pane, 'Busy node selected')
        self.keys(pane, 'n')
        self.wait_screen(pane, 'Busy node selected', absent=True)
        self.keys(pane, 'Space')                                # drop n005: now changed
        self.keys(pane, 'q')
        self.wait_screen(pane, 'Quit without saving?')
        self.keys(pane, 'y')
        self.wait_screen(pane, '[exit 0]')
        self.assertIn('nothing saved', self.screen(pane))
        self.assertEqual(helpers.read(os.path.join(self.run_dir, 'runjob.cfg')),
                         helpers.example_cfg())
        self.assertIsNone(jobstate.read_state(self.run_dir))

    def test_form_without_runjob_cfg_saves_the_default(self):
        os.remove(os.path.join(self.run_dir, 'runjob.cfg'))
        pane = self.open_pane('run')
        self.wait_screen(pane, 'starting from the default')
        self.keys(pane, 'w')
        self.wait_screen(pane, '[exit 0]')
        self.assertIn('created runjob.cfg from the default', self.screen(pane))
        self.assertEqual(cfg.load_legacy(os.path.join(self.run_dir, 'runjob.cfg')),
                         cfg.load_legacy(os.path.join(self.site, 'defaults.cfg')))

    def test_replay_of_real_log(self):
        log = os.path.join(helpers.HERE, 'artifacts', 'r14_2', 'stdout_sw1_stop.log')
        self.start_job(pace='0.02', SPARK_STUB_DYNA_REPLAY=log)
        pane = self.open_pane('attach')
        self.wait_screen(pane, 'of 6.500E-02')
        self.wait_screen(pane, '40487 (SOL+487) x')
        self.wait_screen(pane, 'R14.2-53-g05f4004db4')
        self.wait_screen(pane, 'finished: normal', timeout=40)
        self.assertIn('restart dump', self.screen(pane))



@unittest.skipIf(TMUX is None, 'tmux not installed')
class QueueTui(TuiHarness, unittest.TestCase):
    """The queue view (spark rl / spark queue) in tmux."""

    def setUp(self):
        TuiHarness.setUp(self)
        self.cases = []
        for i in range(1, 4):
            d = os.path.join(self.run_dir, 'case%02d' % i)
            os.mkdir(d)
            os.chmod(d, 0o777)
            helpers.write(os.path.join(d, 'dyn.k'), '')
            self.cases.append(d)
        os.remove(os.path.join(self.run_dir, 'runjob.cfg'))
        helpers.write(os.path.join(self.run_dir, 'runlist.dat'), 'case01\ncase02\ncase03\n')
        self.qdir = qstate.queue_dir(os.path.join(self.run_dir, 'runlist.dat'))

    def tearDown(self):
        subprocess.call([TMUX, '-S', self.sock, 'kill-server'],
                        stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        queue = qstate.read_queue(self.qdir) or {}
        if queue.get('status') in qstate.ACTIVE:
            self.spark_cmd('queue', 'pause')
            for d in self.cases:
                if (jobstate.read_state(d) or {}).get('status') in jobstate.ACTIVE:
                    self.spark_cmd('kill', '-y', d)
            helpers.wait_for(lambda: not qstate.running_ids(qstate.read_queue(self.qdir)
                                                             or {}), 20)
            self.spark_cmd('queue', 'end')
        self.tmp_ctx.__exit__(None, None, None)

    def queue(self):
        return qstate.read_queue(self.qdir) or {}

    def wait_queue(self, pred, timeout=30):
        self.assertTrue(helpers.wait_for(lambda: pred(self.queue()), timeout),
                        'queue never matched: %r' % self.queue())

    def order(self):
        return [os.path.basename(e['path']) for e in self.queue()['entries']]

    def test_rl_opens_the_view_edit_and_job_view(self):
        pane = self.open_pane('rl', '-y', 'runlist.dat', SPARK_STUB_DYNA_STEPS='600',
                              SPARK_STUB_DYNA_PACE='0.1')
        self.wait_screen(pane, 'spark queue  ' + os.path.join(self.run_dir, 'runlist.dat'))
        self.wait_screen(pane, 'Current    #1 case01')
        self.wait_screen(pane, 'ETA')
        self.wait_screen(pane, 'Queue ETA  ~')           # from the current run
        self.assertIn('from the current run', self.screen(pane))
        # case03 up one place
        self.keys(pane, 'Down', 'Down', 'u')
        self.wait_screen(pane, 'to #2')
        self.assertEqual(self.order(), ['case01', 'case03', 'case02'])
        # remove case02 (now #3), after the popup
        self.keys(pane, 'Down', 'x')
        self.wait_screen(pane, 'Remove run #3 from the queue?')
        self.keys(pane, 'y')
        self.wait_screen(pane, 'removed #3')
        self.assertEqual(self.order(), ['case01', 'case03'])
        # add it back after case03
        self.keys(pane, 'a', 'c', 'a', 's', 'e', '0', '2')
        self.wait_screen(pane, 'Add directory: case02_')
        self.keys(pane, 'Enter')
        self.wait_screen(pane, 'as #3')
        self.assertEqual(self.order(), ['case01', 'case03', 'case02'])
        # restart flag needs a dump: refused, shown in the view
        self.keys(pane, 'r')
        self.wait_screen(pane, 'refused')
        # the running run cannot move
        self.keys(pane, 'Home', 'd')
        self.wait_screen(pane, 'only runs that have not started can change')
        # Enter: the job view of run 1; q comes back to the queue
        self.keys(pane, 'Enter')
        self.wait_screen(pane, 'runlist 1/3')
        self.wait_screen(pane, 'State     running')
        self.keys(pane, 'q')
        self.wait_screen(pane, 'Current    #1 case01')
        # q: the queue keeps going
        self.keys(pane, 'q')
        self.wait_screen(pane, '[exit 0]')
        self.assertIn('left queue', self.screen(pane))
        self.assertEqual(self.queue()['status'], 'running')

    def test_stop_kill_pause_halt_from_the_view(self):
        rc, out = self.spark_cmd('rl', '-y', '-d', 'runlist.dat', SPARK_STUB_DYNA_STEPS='600',
                                 SPARK_STUB_DYNA_PACE='0.1')
        self.assertEqual(rc, 0, out)
        pane = self.open_pane('queue')
        self.wait_screen(pane, 'Current    #1 case01')
        self.wait_screen(pane, 't 1.')                     # running, with progress
        # K: run 1 killed, the queue goes on
        self.keys(pane, 'K')
        self.wait_screen(pane, 'Force kill run #1?')
        self.keys(pane, 'y')
        self.wait_screen(pane, 'Current    #2 case02')
        self.assertIn('killed', self.screen(pane))
        self.assertIn('FAIL', self.screen(pane))
        # p: pausing after this run; s stops run 2; then the queue waits
        self.keys(pane, 'p')
        self.wait_screen(pane, 'pausing after this run')
        self.keys(pane, 's')
        self.wait_screen(pane, 'Stop run #2 gracefully?')
        self.keys(pane, 'y')
        self.wait_screen(pane, 'stopped (sw1.)')
        self.wait_screen(pane, 'no run going')
        self.wait_screen(pane, 'p resume')
        self.assertIsNone(jobstate.read_state(self.cases[2]))
        # p resumes; H halts run 3 and pauses again
        self.keys(pane, 'p')
        self.wait_screen(pane, 'Current    #3 case03')
        self.wait_screen(pane, 't 1.')
        self.keys(pane, 'H')
        self.wait_screen(pane, 'Halt the queue?')
        self.keys(pane, 'y')
        self.wait_queue(lambda q: q['entries'][2].get('outcome') == 'stopped')
        self.wait_screen(pane, 'finished')    # no runs left after it: the queue ends
        self.keys(pane, 'q')
        self.wait_screen(pane, '[exit 0]')
        self.assertIn('3 runs: 2 ok, 1 failed', self.screen(pane))

    def test_nodes_from_the_view_two_runs_at_once(self):
        rc, out = self.spark_cmd('rl', '-y', '-d', 'runlist.dat', SPARK_STUB_DYNA_STEPS='600',
                                 SPARK_STUB_DYNA_PACE='0.1')
        self.assertEqual(rc, 0, out)
        pane = self.open_pane('queue')
        self.wait_screen(pane, 'Current    #1 case01')
        self.wait_screen(pane, 't 1.')
        # n on case03: n007 n008 instead of the queue's n005 n006
        self.keys(pane, 'Down', 'Down', 'n')
        self.wait_screen(pane, 'nodes of run #3')
        self.wait_screen(pane, 'in use now by this queue: n005 by #1')
        self.keys(pane, 'Space', 'Right', 'Space', 'Right', 'Space', 'Right', 'Space')
        self.wait_screen(pane, 'own nodes: starts as soon as')
        self.keys(pane, 'Enter')
        self.wait_screen(pane, 'Running    #1')
        self.wait_screen(pane, '#2  case03')
        self.wait_queue(lambda q: len(q['running']) == 2)
        self.assertEqual(self.order(), ['case01', 'case03', 'case02'])
        self.assertIn('on n007 n008', self.screen(pane))
        # s needs a running run selected when two are going
        self.keys(pane, 'End', 's')
        self.wait_screen(pane, 'select the one to stop')
        self.keys(pane, 'Home', 's')
        self.wait_screen(pane, 'Stop run #1 gracefully?')
        self.keys(pane, 'y')
        self.wait_screen(pane, '#3  case02')              # next on n005 n006
        self.assertEqual(jobstate.read_state(self.cases[2])['status'], 'running')
        # H stops both and pauses
        self.keys(pane, 'H')
        self.wait_screen(pane, 'Stops the 2 running runs')
        self.keys(pane, 'y')
        self.wait_queue(lambda q: not q['running'] and q['entries'][2].get('outcome'))
        self.wait_screen(pane, 'finished')
        self.keys(pane, 'q')
        self.wait_screen(pane, '[exit 0]')

    def test_halt_with_kill_then_end(self):
        rc, out = self.spark_cmd('rl', '-y', '-d', 'runlist.dat', SPARK_STUB_DYNA_STEPS='600',
                                 SPARK_STUB_DYNA_PACE='0.1')
        self.assertEqual(rc, 0, out)
        pane = self.open_pane('queue')
        self.wait_screen(pane, 't 1.')
        self.keys(pane, 'H')
        self.wait_screen(pane, 'K = kill')
        self.keys(pane, 'K')
        self.wait_queue(lambda q: q['entries'][0].get('outcome') == 'killed'
                        and not qstate.running_ids(q))
        self.assertTrue(self.queue()['paused'])
        self.assertEqual(self.queue()['entries'][1]['status'], 'pending')
        self.wait_screen(pane, 'E end')
        self.keys(pane, 'E')
        self.wait_screen(pane, '2 runs not started stay pending')
        self.keys(pane, 'y')
        self.wait_queue(lambda q: q.get('status') == 'finished')

    def test_end_a_paused_queue_then_start_a_new_one(self):
        rc, out = self.spark_cmd('rl', '-y', '-d', '--paused', 'runlist.dat')
        self.assertEqual(rc, 0, out)
        rc, out = self.spark_cmd('rl', '-y', '-d', 'runlist.dat')
        self.assertEqual(rc, 1, out)
        self.assertIn('spark queue end', out)
        pane = self.open_pane('queue')
        self.wait_screen(pane, 'E end')
        self.keys(pane, 'E')
        self.wait_screen(pane, 'End the queue?')
        self.wait_screen(pane, '3 runs not started stay pending')
        self.keys(pane, 'y')
        self.wait_queue(lambda q: q.get('status') == 'finished')
        self.keys(pane, 'q')
        self.wait_screen(pane, '[exit 0]')
        rc, out = self.spark_cmd('rl', '-y', '-d', '--paused', 'runlist.dat')
        self.assertEqual(rc, 0, out)

    def test_rl_form_leave_then_start(self):
        pane = self.open_pane('rl', 'runlist.dat', SPARK_STUB_DYNA_STEPS='600',
                              SPARK_STUB_DYNA_PACE='0.1')
        self.wait_screen(pane, 'spark rl  ' + os.path.join(self.run_dir, 'runlist.dat'))
        self.wait_screen(pane, '[x] n005 free')
        self.wait_screen(pane, '3 runs, 3 without runjob.cfg')
        self.keys(pane, 'q')
        self.wait_screen(pane, '[exit 1]')
        self.assertIn('not started; nothing was written', self.screen(pane))
        self.assertEqual(self.queue(), {})
        # again: drop case02 (the 13th row: 8 nodes, 3 settings, run 2), start
        pane = self.open_pane('rl', 'runlist.dat', SPARK_STUB_DYNA_STEPS='600',
                              SPARK_STUB_DYNA_PACE='0.1')
        self.wait_screen(pane, '[x] n005 free')
        self.keys(pane, *(['Down'] * 12))
        self.keys(pane, 'x')
        self.wait_screen(pane, 'removed #2 case02')
        self.keys(pane, 'Enter')
        self.wait_screen(pane, 'spark queue  ')
        self.wait_screen(pane, 'Current    #1 case01')
        self.assertEqual(self.order(), ['case01', 'case03'])

    def test_c_changes_the_settings_of_runs_not_started(self):
        rc, out = self.spark_cmd('rl', '-y', '-d', '--paused', 'runlist.dat')
        self.assertEqual(rc, 0, out)
        pane = self.open_pane('queue')
        self.wait_screen(pane, 'n005 n006  1420s  500 Mwords')
        self.keys(pane, 'c')
        self.wait_screen(pane, 'settings for the 3 runs not started yet')
        self.wait_screen(pane, '[x] n005 free')
        self.keys(pane, *(['Down'] * 9))                       # Memory
        self.keys(pane, 'BSpace', 'BSpace', 'BSpace', '7', '0', '0')
        self.wait_screen(pane, '700_ Mwords')
        self.keys(pane, 'Enter')
        self.wait_screen(pane, 'n005 n006  1420s  700 Mwords')
        self.assertEqual(self.queue()['settings']['memory'], 700)


if __name__ == '__main__':
    unittest.main()
