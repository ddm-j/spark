# -*- coding: utf-8 -*-
"""Behaviour tests for detached runs: supervisor, stop, kill, ls, attach."""
from __future__ import absolute_import, division, print_function, unicode_literals

import os
import shutil
import signal
import subprocess
import sys
import time
import unittest

from tests import helpers

from spark import jobstate, sitecfg, supervisor
from spark.errors import SparkError

FAST_SETTINGS = """[supervisor]
heartbeat = 0.5
lost_after = 5
kill_grace = 1
status_poll = 0
busy_retry = 0.5
keep_finished_days = 7
"""


def log_lines(path):
    return helpers.read(path).splitlines() if os.path.exists(path) else []


class Detached(unittest.TestCase):
    def setUp(self):
        self.tmp_ctx = helpers.TempDir()
        self.tmp = self.tmp_ctx.__enter__()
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
        for name in ('dyn.k', 'd3plot01', 'status_report.txt'):
            helpers.write(os.path.join(self.run_dir, name), '')
        self.pids = []

    def tearDown(self):
        state = jobstate.read_state(self.run_dir) or {}
        for key in ('mpirun_pgid',):
            if state.get(key):
                try:
                    os.killpg(state[key], signal.SIGKILL)
                except OSError:
                    pass
        if state.get('supervisor_pid'):
            try:
                os.kill(state['supervisor_pid'], signal.SIGKILL)
            except OSError:
                pass
        self.tmp_ctx.__exit__(None, None, None)

    def env(self, **extra):
        base = dict(HOME=self.home, SPARK_DYNA_HOME=self.site)
        base.update(extra)
        return helpers.stub_env(self.log, **base)

    def spark(self, *args, **extra):
        cwd = extra.pop('cwd', self.run_dir)
        return helpers.run_spark(args, cwd, self.env(**extra))

    def state(self):
        return jobstate.read_state(self.run_dir) or {}

    def wait_state(self, pred, timeout=30):
        ok = helpers.wait_for(lambda: pred(self.state()), timeout=timeout)
        self.assertTrue(ok, 'state never matched: %r' % self.state())
        return self.state()

    def wait_finished(self, timeout=30):
        return self.wait_state(lambda s: s.get('status') == 'finished', timeout)

    def start_long(self, **extra):
        env = dict(SPARK_STUB_DYNA_STEPS='600', SPARK_STUB_DYNA_PACE='0.05')
        env.update(extra)
        res = self.spark('run', '-y', '-d', **env)
        self.assertEqual(res.rc, 0, res)
        self.wait_state(lambda s: s.get('status') == 'running')
        self.assertTrue(helpers.wait_for(
            lambda: any(l.startswith('fake_dyna start') for l in log_lines(self.log))))
        return res

    # ------------------------------------------------------------------
    def test_detached_run_to_normal_end(self):
        res = self.spark('run', '-y', '-d')
        self.assertEqual(res.rc, 0, res)
        self.assertIn('started by supervisor pid', res.out)
        state = self.wait_finished()
        self.assertEqual(state['outcome'], 'normal', state)
        self.assertEqual(state['exit_code'], 0)
        self.assertTrue(state['license'][-1].startswith('lstc_qkill '), state)
        self.assertIn('N o r m a l', helpers.read(os.path.join(self.run_dir, 'spark.log')))
        # strict cleanup: LS-DYNA output removed, user file kept
        self.assertFalse(os.path.exists(os.path.join(self.run_dir, 'd3plot01')))
        self.assertTrue(os.path.exists(os.path.join(self.run_dir, 'status_report.txt')))
        self.assertFalse(os.path.exists(os.path.join(self.run_dir, 'appfile')))
        res = self.spark('ls')
        self.assertIn(state['job_id'], res.out)
        self.assertIn('normal', res.out)
        res = self.spark('attach')
        self.assertEqual(res.rc, 0, res)
        self.assertIn('[spark] finished: normal', res.out)

    def test_follow_mode_streams_and_returns(self):
        res = self.spark('run', '-y')
        self.assertEqual(res.rc, 0, res)
        self.assertIn('[spark] running', res.out)
        self.assertIn('N o r m a l    t e r m i n a t i o n', res.out)
        self.assertIn('[spark] finished: normal', res.out)
        self.assertIn('[spark] license: lstc_qkill', res.out)

    def test_closing_the_terminal_does_not_touch_the_job(self):
        env = self.env(SPARK_STUB_DYNA_STEPS='60', SPARK_STUB_DYNA_PACE='0.05')
        proc = subprocess.Popen([sys.executable, helpers.SPARK, 'run', '-y'],
                                cwd=self.run_dir, env=env, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, preexec_fn=os.setsid)
        self.wait_state(lambda s: s.get('status') == 'running')
        state = self.state()
        # the supervisor and mpirun live in sessions of their own
        self.assertNotEqual(os.getsid(state['supervisor_pid']), proc.pid)
        self.assertNotEqual(os.getpgid(state['mpirun_pid']), proc.pid)
        os.killpg(proc.pid, signal.SIGHUP)        # terminal hangs up
        os.killpg(proc.pid, signal.SIGKILL)       # ...and everything in it dies
        proc.communicate()
        state = self.wait_finished()
        self.assertEqual(state['outcome'], 'normal', state)
        self.assertIn('N o r m a l', helpers.read(os.path.join(self.run_dir, 'spark.log')))

    def test_stop_writes_d3kil_exactly_once(self):
        self.start_long(SPARK_STUB_DYNA_D3KIL_EVERY='40')
        res = self.spark('stop', '-y')
        self.assertEqual(res.rc, 0, res)
        self.assertIn('sw1. written to d3kil', res.out)
        res = self.spark('stop', '-y')
        self.assertEqual(res.rc, 0, res)
        self.assertIn('already stopping', res.out)
        state = self.wait_finished()
        self.assertEqual(state['outcome'], 'stopped', state)
        self.assertEqual([w[1] for w in state['d3kil_writes']], ['sw1.'])
        self.assertEqual(log_lines(self.log).count('fake_dyna d3kil sw1.'), 1)
        self.assertTrue(os.path.exists(os.path.join(self.run_dir, 'd3dump01')))
        self.assertFalse(os.path.exists(os.path.join(self.run_dir, 'd3kil')))

    def test_status_polling_shares_d3kil_with_stop(self):
        helpers.write(os.path.join(self.site, 'spark.ini'),
                      FAST_SETTINGS.replace('status_poll = 0', 'status_poll = 0.3'))
        self.start_long(SPARK_STUB_DYNA_D3KIL_EVERY='10')
        self.assertTrue(helpers.wait_for(
            lambda: os.path.exists(os.path.join(self.run_dir, 'status.out'))))
        self.assertEqual(self.spark('stop', '-y').rc, 0)
        state = self.wait_finished()
        self.assertEqual(state['outcome'], 'stopped', state)
        writes = [w[1] for w in state['d3kil_writes']]
        self.assertIn('file', writes)
        self.assertEqual(writes.count('sw1.'), 1)
        self.assertEqual(writes[-1], 'sw1.')          # nothing written after the stop
        self.assertIn('fake_dyna d3kil sw1.', log_lines(self.log))

    def test_kill_kills_process_group_then_cleans_license(self):
        self.start_long()
        res = self.spark('kill', '-y')
        self.assertEqual(res.rc, 0, res)
        self.assertIn('Ctrl-C (SIGINT) sent to mpirun process group', res.out)
        self.assertIn('finished: killed', res.out)
        state = self.state()
        self.assertEqual(state['outcome'], 'killed')
        # like Ctrl-C twice at the terminal: the 1st only reaches the
        # sense-switch prompt, the 2nd makes mpiexec abort
        self.assertEqual(state['kill_signals'], [signal.SIGINT, signal.SIGINT])
        with open(os.path.join(self.run_dir, 'spark.log')) as fh:
            self.assertIn('Ctrl-C caught... cleaning up processes', fh.read())
        log = log_lines(self.log)
        self.assertIn('fake_dyna sigint 2', log)
        self.assertTrue(log[-1].startswith('lstc_qkill '), log)

    def test_kill_escalates_when_sigint_is_ignored(self):
        self.start_long(SPARK_STUB_DYNA_IGNORE_SIGINT='1')
        res = self.spark('kill', '-y')
        self.assertEqual(res.rc, 0, res)
        state = self.state()
        self.assertEqual(state['outcome'], 'killed', state)
        self.assertEqual(state['kill_signals'],
                         [signal.SIGINT, signal.SIGINT, signal.SIGTERM])
        self.assertEqual(state['exit_code'], 143)

    def test_unconsumed_d3kil_is_removed(self):
        self.start_long(SPARK_STUB_DYNA_IGNORE_D3KIL='1')
        self.assertEqual(self.spark('stop', '-y').rc, 0)
        self.assertTrue(os.path.exists(os.path.join(self.run_dir, 'd3kil')))
        self.assertEqual(self.spark('kill', '-y').rc, 0)
        self.assertEqual(self.state()['outcome'], 'killed')
        self.assertFalse(os.path.exists(os.path.join(self.run_dir, 'd3kil')))

    def test_waits_for_busy_nodes_then_cleans_and_runs(self):
        flag = os.path.join(self.tmp, 'busy')
        helpers.write(flag, '')
        res = self.spark('run', '-y', '-d', SPARK_STUB_BUSY='n005', SPARK_STUB_BUSY_WHILE=flag)
        self.assertEqual(res.rc, 0, res)
        self.assertIn('waiting for busy nodes: n005 busy', res.out)
        state = self.wait_state(lambda s: s.get('status') == 'waiting'
                                and s.get('waiting_on'))
        self.assertIn('n005 busy', state['waiting_on'][0])
        self.assertTrue(os.path.exists(os.path.join(self.run_dir, 'd3plot01')))
        os.remove(flag)
        state = self.wait_finished()
        self.assertEqual(state['outcome'], 'normal', state)
        self.assertFalse(os.path.exists(os.path.join(self.run_dir, 'd3plot01')))

    def test_stop_while_waiting_cancels(self):
        res = self.spark('run', '-y', '-d', SPARK_STUB_BUSY='n006')
        self.assertEqual(res.rc, 0, res)
        self.wait_state(lambda s: s.get('waiting_on'))
        res = self.spark('stop', '-y')
        self.assertIn('cancelled', res.out)
        state = self.wait_finished()
        self.assertEqual(state['outcome'], 'cancelled')
        self.assertFalse([l for l in log_lines(self.log) if l.startswith('mpirun')])
        self.assertTrue(os.path.exists(os.path.join(self.run_dir, 'd3plot01')))

    def test_unreachable_node_refused_before_anything(self):
        res = self.spark('run', '-y', '-d', SPARK_STUB_DOWN='n005')
        self.assertEqual(res.rc, 1, res)
        self.assertIn('n005 unreachable', res.err)
        self.assertIsNone(jobstate.read_state(self.run_dir))
        self.assertTrue(os.path.exists(os.path.join(self.run_dir, 'd3plot01')))

    def test_second_run_in_same_directory_refused(self):
        self.start_long()
        res = self.spark('run', '-y', '-d')
        self.assertEqual(res.rc, 1, res)
        self.assertIn('is already running in this directory', res.err)
        self.assertEqual(self.spark('kill', '-y').rc, 0)

    def test_lost_supervisor(self):
        self.start_long()
        state = self.state()
        os.kill(state['supervisor_pid'], signal.SIGKILL)
        self.assertTrue(helpers.wait_for(
            lambda: not jobstate.same_process(state['supervisor_pid'],
                                              state['supervisor_starttime'])))
        self.assertIn('running (supervisor lost)', self.spark('ls').out)
        res = self.spark('stop', '-y')
        self.assertEqual(res.rc, 1)
        self.assertIn('supervisor of job %s is gone' % state['job_id'], res.err)
        res = self.spark('run', '-y', '-d')
        self.assertIn('supervisor is gone', res.err)
        res = self.spark('kill', '-y')
        self.assertEqual(res.rc, 0, res)
        self.assertIn('killing directly', res.out)
        state = self.state()
        self.assertEqual(state['outcome'], 'killed', state)
        log = log_lines(self.log)
        self.assertIn('fake_dyna sigint 2', log)
        self.assertTrue(log[-1].startswith('lstc_qkill '), log)
        # the next run works again
        res = self.spark('run', '-y', '-d')
        self.assertEqual(res.rc, 0, res)
        self.wait_finished()

    def test_new_run_keeps_previous_log(self):
        self.assertEqual(self.spark('run', '-y').rc, 0)
        first = self.state()['job_id']
        helpers.write(os.path.join(self.run_dir, 'runjob.cfg'),
                      helpers.example_cfg().replace('restart: N', 'restart: Y'))
        helpers.write(os.path.join(self.run_dir, 'd3dump01'), '')
        res = self.spark('run', '-y')
        self.assertEqual(res.rc, 0, res)
        self.assertIn('r=d3dump01', self.state()['command'])
        self.assertTrue(os.path.exists(jobstate.path(self.run_dir, 'logs/%s.log' % first)))

    def test_restart_ignores_stale_kill_by_pid(self):
        helpers.write(os.path.join(self.run_dir, 'runjob.cfg'),
                      helpers.example_cfg().replace('restart: N', 'restart: Y'))
        helpers.write(os.path.join(self.run_dir, 'd3dump01'), '')
        helpers.write(os.path.join(self.run_dir, 'kill_by_pid'), 'ssh -x n009 kill -9 1\n')
        res = self.spark('run', '-y', SPARK_STUB_MPIRUN_MODE='quick',
                         SPARK_STUB_KILL_LINE='none')
        self.assertEqual(res.rc, 1, res)             # outcome unknown: no termination line
        state = self.state()
        self.assertEqual(state['outcome'], 'unknown')
        self.assertIn('not written by this run', state['license'][0])
        self.assertFalse([l for l in log_lines(self.log) if 'n009' in l])

    def test_errors_without_a_job(self):
        for cmd in ('stop', 'kill', 'attach'):
            res = self.spark(cmd, '-y') if cmd != 'attach' else self.spark(cmd)
            self.assertEqual(res.rc, 1, res)
            self.assertIn('no spark job in %s' % self.run_dir, res.err)
        self.assertIn('no spark jobs', self.spark('ls').out)

    def test_ls_forgets_removed_directories(self):
        self.assertEqual(self.spark('run', '-y').rc, 0)
        self.assertEqual(len(os.listdir(os.path.join(self.home, '.spark', 'jobs'))), 1)
        shutil.rmtree(self.run_dir)
        self.assertIn('no spark jobs', self.spark('ls', cwd=self.tmp).out)
        self.assertEqual(os.listdir(os.path.join(self.home, '.spark', 'jobs')), [])

    def test_dry_run(self):
        res = self.spark('run', '-y', '-n')
        self.assertEqual(res.rc, 0, res)
        self.assertIn('cleanup would delete 1 entries:\n  d3plot01\n', res.out)
        self.assertIsNone(jobstate.read_state(self.run_dir))

    def test_missing_runjob_cfg_gets_the_default(self):
        cfg_path = os.path.join(self.run_dir, 'runjob.cfg')
        os.remove(cfg_path)
        default = os.path.join(self.site, 'defaults.cfg')
        res = self.spark('run', '-y', '-n')               # dry run: nothing copied
        self.assertEqual(res.rc, 0, res)
        self.assertIn('no runjob.cfg here; would copy the default from %s' % default, res.out)
        self.assertNotIn('comes from', res.out)
        self.assertFalse(os.path.exists(cfg_path))
        res = self.spark('run', '-y')
        self.assertEqual(res.rc, 0, res)
        self.assertIn('no runjob.cfg here; copied the default from %s' % default, res.out)
        self.assertEqual(helpers.read(cfg_path), helpers.read(default))   # byte for byte

    def test_default_cfg_setting(self):
        os.remove(os.path.join(self.run_dir, 'runjob.cfg'))
        mine = os.path.join(self.tmp, 'team.cfg')
        helpers.write(mine, helpers.example_cfg().replace('memory: 500', 'memory: 800'))
        helpers.write(os.path.join(self.site, 'spark.ini'),
                      FAST_SETTINGS + '\n[run]\ndefault_cfg = ../team.cfg\n')
        res = self.spark('run', '-y', '-n')
        self.assertEqual(res.rc, 0, res)
        self.assertIn('would copy the default from %s' % mine, res.out)
        self.assertIn('memory=800M', res.out)

    def test_broken_default_is_refused(self):
        os.remove(os.path.join(self.run_dir, 'runjob.cfg'))
        helpers.write(os.path.join(self.site, 'defaults.cfg'), 'nodes: 5\nmemory: 500\n')
        res = self.spark('run', '-y')
        self.assertEqual(res.rc, 1, res)
        self.assertIn('the default runjob.cfg %s' % os.path.join(self.site, 'defaults.cfg'),
                      res.err)
        self.assertFalse(os.path.exists(os.path.join(self.run_dir, 'runjob.cfg')))

    def test_no_deck_no_copy(self):
        os.remove(os.path.join(self.run_dir, 'runjob.cfg'))
        os.remove(os.path.join(self.run_dir, 'dyn.k'))
        res = self.spark('run', '-y')
        self.assertEqual(res.rc, 1, res)
        self.assertIn('no dyn.k and no runjob.cfg', res.err)
        self.assertFalse(os.path.exists(os.path.join(self.run_dir, 'runjob.cfg')))


class Units(unittest.TestCase):
    def test_classify(self):
        c = supervisor.classify
        self.assertEqual(c(0, ' N o r m a l    t e r m i n a t i o n', False, False), 'normal')
        self.assertEqual(c(0, ' N o r m a l    t e r m i n a t i o n', True, False), 'stopped')
        self.assertEqual(c(0, ' E r r o r   t e r m i n a t i o n', False, False), 'error')
        self.assertEqual(c(1, ' N o r m a l    t e r m i n a t i o n', False, False), 'error')
        self.assertEqual(c(0, 'nothing', False, False), 'unknown')
        self.assertEqual(c(0, ' N o r m a l    t e r m i n a t i o n', False, True), 'killed')

    def test_classify_real_logs(self):
        art = os.path.join(helpers.HERE, 'artifacts', 'r14_2')

        def tail(name):
            return supervisor.read_tail(os.path.join(art, name))
        c = supervisor.classify
        # stopped with a hand-written `echo sw1. > d3kil`: no spark request
        self.assertEqual(c(0, tail('stdout_sw1_stop.log'), False, False), 'stopped')
        self.assertEqual(c(0, tail('d3hsp.tail'), False, False), 'normal')
        # Ctrl-C under rj: output just stops
        self.assertEqual(c(0, tail('stdout_ctrlc.log'), False, False), 'unknown')
        self.assertEqual(c(130, tail('stdout_ctrlc.log'), False, False), 'error')

    def test_liveness(self):
        now = time.time()
        other = {'host': 'not-' + jobstate.short_host(), 'heartbeat': now - 10}
        self.assertEqual(jobstate.liveness(other, 60, now), jobstate.UNVERIFIED)
        self.assertEqual(jobstate.liveness(other, 5, now), jobstate.LOST)
        me = {'host': jobstate.short_host(), 'supervisor_pid': os.getpid(),
              'supervisor_starttime': jobstate.proc_starttime(os.getpid())}
        self.assertEqual(jobstate.liveness(me), jobstate.ALIVE)
        me['supervisor_starttime'] += 1               # pid reused by another process
        self.assertEqual(jobstate.liveness(me), jobstate.LOST)

    def test_settings(self):
        with helpers.TempDir() as tmp:
            os.environ['SPARK_DYNA_HOME'] = tmp
            try:
                self.assertEqual(sitecfg.load_settings(), sitecfg.SETTING_DEFAULTS)
                helpers.write(os.path.join(tmp, 'spark.ini'), '[supervisor]\nkill_grace = 3\n')
                self.assertEqual(sitecfg.load_settings()['kill_grace'], 3.0)
                for bad in ('[supervisor]\nnope = 1\n', '[supervisor]\nheartbeat = x\n',
                            '[supervisor]\nheartbeat = -1\n'):
                    helpers.write(os.path.join(tmp, 'spark.ini'), bad)
                    with self.assertRaises(SparkError):
                        sitecfg.load_settings()
            finally:
                del os.environ['SPARK_DYNA_HOME']

    def test_shipped_site_settings_are_the_defaults(self):
        old = os.environ.pop('SPARK_DYNA_HOME', None)
        try:
            self.assertEqual(sitecfg.load_settings(), sitecfg.SETTING_DEFAULTS)
        finally:
            if old is not None:
                os.environ['SPARK_DYNA_HOME'] = old
