# -*- coding: utf-8 -*-
"""Runlists (docs/RUNLIST.md): parsing, validation, and the queue runner on
the stub cluster."""
from __future__ import absolute_import, division, print_function, unicode_literals

import os
import shutil
import signal
import time
import unittest

from tests import helpers

from spark import cfg, datarate, jobstate, qstate, runlist
from spark.errors import SparkError

FAST_SETTINGS = """[supervisor]
heartbeat = 0.5
lost_after = 5
kill_grace = 1
status_poll = 0
busy_retry = 0.5
keep_finished_days = 7
data_poll = 0.2
"""
LONG = dict(SPARK_STUB_DYNA_STEPS='600', SPARK_STUB_DYNA_PACE='0.05')


class ReadRunlist(unittest.TestCase):
    def test_absolute_relative_blank(self):
        with helpers.TempDir() as tmp:
            for name in ('a', 'b'):
                os.mkdir(os.path.join(tmp, name))
            path = os.path.join(tmp, 'runlist.dat')
            helpers.write(path, '%s/a\n\n  b  \n' % tmp)
            self.assertEqual(runlist.read_runlist(path),
                             [os.path.join(tmp, 'a'), os.path.join(tmp, 'b')])

    def test_relative_to_the_runlist_not_cwd(self):
        with helpers.TempDir() as tmp:
            os.mkdir(os.path.join(tmp, 'lists'))
            path = os.path.join(tmp, 'lists', 'rl.dat')
            helpers.write(path, '../case\n')
            self.assertEqual(runlist.read_runlist(path), [os.path.join(tmp, 'case')])

    def test_duplicates_refused(self):
        with helpers.TempDir() as tmp:
            path = os.path.join(tmp, 'runlist.dat')
            helpers.write(path, '%s/a\na\n' % tmp)
            with self.assertRaises(SparkError) as ctx:
                runlist.read_runlist(path)
            self.assertIn('line 2 repeats line 1', ctx.exception.message)

    def test_empty_refused(self):
        with helpers.TempDir() as tmp:
            path = os.path.join(tmp, 'runlist.dat')
            helpers.write(path, '\n\n')
            self.assertRaises(SparkError, runlist.read_runlist, path)


class Queue(unittest.TestCase):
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
        self.jobs = os.path.join(self.tmp, 'jobs')
        os.mkdir(self.jobs)
        self.dirs = []
        for i in range(1, 4):
            d = os.path.join(self.jobs, 'case%02d' % i)
            os.mkdir(d)
            helpers.write(os.path.join(d, 'dyn.k'), '')
            self.dirs.append(d)
        self.runlist = os.path.join(self.jobs, 'runlist.dat')
        helpers.write(self.runlist, ''.join(os.path.basename(d) + '\n' for d in self.dirs))
        self.qdir = qstate.queue_dir(self.runlist)

    def tearDown(self):
        queue = qstate.read_queue(self.qdir) or {}
        if queue.get('runner_pid'):
            try:
                os.kill(queue['runner_pid'], signal.SIGKILL)
            except OSError:
                pass
        for d in self.dirs + [os.path.join(self.jobs, 'extra')]:
            state = jobstate.read_state(d) or {}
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
        cwd = extra.pop('cwd', self.jobs)
        return helpers.run_spark(args, cwd, self.env(**extra))

    def queue(self):
        return qstate.read_queue(self.qdir) or {}

    def wait_queue(self, pred, timeout=40):
        ok = helpers.wait_for(lambda: pred(self.queue()), timeout=timeout)
        self.assertTrue(ok, 'queue never matched: %r' % self.queue())
        return self.queue()

    def wait_ended(self, timeout=40):
        return self.wait_queue(lambda q: q.get('status') in ('finished', 'failed'), timeout)

    def wait_entry(self, n, pred, timeout=40):
        return self.wait_queue(lambda q: pred(q['entries'][n - 1]), timeout)

    def wait_job_running(self, run_dir):
        self.assertTrue(helpers.wait_for(
            lambda: (jobstate.read_state(run_dir) or {}).get('status') == 'running', 30),
            jobstate.read_state(run_dir))

    def start(self, *args, **env):
        res = self.spark('rl', '-y', '-d', *(args + ('runlist.dat',)), **env)
        self.assertEqual(res.rc, 0, res)
        return res

    def statuses(self, queue=None):
        return [(e['status'], e.get('outcome')) for e in (queue or self.queue())['entries']]

    # ------------------------------------------------------------------
    def test_runs_all_and_writes_each_runjob_cfg(self):
        # case02 has a runjob.cfg with other settings: it is unified
        other = helpers.example_cfg().replace('memory: 500', 'memory: 800')
        self.assertIn('memory: 800', other)
        helpers.write(os.path.join(self.dirs[1], 'runjob.cfg'), other)
        res = self.spark('rl', '-n', 'runlist.dat')
        self.assertEqual(res.rc, 0, res)
        self.assertIn('runjob.cfg differs: memory 800', res.out)
        self.assertIn('no runjob.cfg (one is written when it starts)', res.out)
        self.assertFalse(os.path.exists(self.qdir))
        res = self.start(SPARK_STUB_DYNA_STATE_BYTES='1000')
        self.assertIn('started by runner pid', res.out)
        q = self.wait_ended()
        self.assertEqual(q['status'], 'finished', q)
        self.assertEqual(self.statuses(q), [('done', 'normal')] * 3)
        # the data each run wrote: 6 d3plot states, the first 5 times bigger
        for e in q['entries']:
            self.assertGreaterEqual(e['data'], 10000, e)
            self.assertTrue(datarate.read_samples(e['path'], e['job_id']))
        for d in self.dirs:
            conf, _ = cfg.load_layered(os.path.join(d, 'runjob.cfg'))
            legacy = cfg.load_legacy(os.path.join(d, 'runjob.cfg'))
            self.assertEqual(conf.memory, 500)
            self.assertEqual(legacy.memory, 500)
            job = jobstate.read_job(d)
            self.assertEqual(job['queue']['queue_id'], q['queue_id'])
        self.assertIn('memory: 800',
                      helpers.read(os.path.join(self.dirs[1], '.spark', 'runjob.cfg.bak')))
        # in order, one at a time
        starts = [jobstate.read_state(d)['started_at'] for d in self.dirs]
        ends = [jobstate.read_state(d)['finished_at'] for d in self.dirs]
        self.assertTrue(starts[1] >= ends[0] and starts[2] >= ends[1], (starts, ends))
        res = self.spark('queue')
        self.assertEqual(res.rc, 0, res)
        self.assertIn('3 runs: 3 ok', res.out)
        res = self.spark('ls')
        self.assertIn(q['queue_id'], res.out)
        self.assertIn('3/3', res.out)

    def test_invalid_entry_refuses_the_start(self):
        os.remove(os.path.join(self.dirs[1], 'dyn.k'))
        res = self.spark('rl', '-n')                # runlist.dat by default, like rl
        self.assertEqual(res.rc, 1, res)
        self.assertIn('! dyn.k not found', res.out)
        res = self.spark('rl', '-y', 'runlist.dat')
        self.assertEqual(res.rc, 1, res)
        self.assertIn('1 of 3 runs cannot start', res.err)
        self.assertIsNone(qstate.read_queue(self.qdir))
        self.assertFalse(os.path.exists(os.path.join(self.dirs[0], 'runjob.cfg')))

    def test_default_runlist_missing(self):
        res = self.spark('rl', '-n', cwd=self.dirs[0])
        self.assertEqual(res.rc, 1, res)
        self.assertIn('no runlist.dat in', res.err)

    def test_unreachable_node_refuses_the_start(self):
        res = self.spark('rl', '-y', 'runlist.dat', SPARK_STUB_DOWN='n006')
        self.assertEqual(res.rc, 1, res)
        self.assertIn('n006 unreachable', res.err)
        self.assertIsNone(qstate.read_queue(self.qdir))

    def test_d3plot_results_need_confirmation(self):
        helpers.write(os.path.join(self.dirs[2], 'd3plot'), '')
        res = self.spark('rl', '-y', 'runlist.dat')
        self.assertEqual(res.rc, 1, res)
        self.assertIn('1 run has d3plot results that the cleanup will DELETE (#3)', res.err)
        self.assertIsNone(qstate.read_queue(self.qdir))
        self.assertTrue(os.path.exists(os.path.join(self.dirs[2], 'd3plot')))
        # a restart entry has no cleanup, so it does not count
        res = self.spark('rl', '-n', '--restart', '3', 'runlist.dat')
        self.assertIn('! d3dump01 not found', res.out)
        self.start('--delete-results')
        self.wait_ended()
        self.assertFalse(os.path.exists(os.path.join(self.dirs[2], 'd3plot')))

    def test_queue_goes_on_after_errors(self):
        self.start(SPARK_STUB_DYNA_EXIT='3')
        q = self.wait_ended()
        self.assertEqual(q['status'], 'finished')
        self.assertEqual(self.statuses(q), [('done', 'error')] * 3)
        res = self.spark('queue', 'status')
        self.assertIn('FAIL', res.out)
        self.assertIn('error termination', res.out)
        self.assertIn('3 runs: 3 failed', res.out)

    def test_refused_entry_fails_and_queue_goes_on(self):
        self.start('--paused')
        os.remove(os.path.join(self.dirs[1], 'dyn.k'))
        res = self.spark('queue', 'resume')
        self.assertEqual(res.rc, 0, res)
        q = self.wait_ended()
        self.assertEqual(q['status'], 'finished')
        self.assertEqual(self.statuses(q), [('done', 'normal'), ('failed', None),
                                            ('done', 'normal')])
        self.assertIn('dyn.k not found', q['entries'][1]['detail'])
        res = self.spark('queue')
        self.assertIn('not started: dyn.k not found', res.out)

    def test_stop_current_job_queue_goes_on(self):
        self.start(**LONG)
        self.wait_job_running(self.dirs[0])
        res = self.spark('stop', '-y', cwd=self.dirs[0])
        self.assertEqual(res.rc, 0, res)
        self.wait_entry(1, lambda e: e['status'] == 'done')
        self.wait_job_running(self.dirs[1])
        self.assertEqual(self.queue()['entries'][0]['outcome'], 'stopped')
        res = self.spark('kill', '-y', cwd=self.dirs[1])
        self.assertEqual(res.rc, 0, res)
        self.wait_entry(2, lambda e: e['status'] == 'done')
        self.assertEqual(self.queue()['entries'][1]['outcome'], 'killed')
        self.wait_job_running(self.dirs[2])

    def test_pause_resume_and_halt(self):
        self.start(**LONG)
        self.wait_job_running(self.dirs[0])
        res = self.spark('queue', 'pause')
        self.assertEqual(res.rc, 0, res)
        self.assertIn('pausing', res.out)
        self.assertIn('pausing (after the current job)', self.spark('queue').out)
        self.spark('stop', '-y', cwd=self.dirs[0])
        self.wait_entry(1, lambda e: e['status'] == 'done')
        q = self.queue()
        self.assertEqual(q['status'], 'running')
        self.assertTrue(q['paused'])
        self.assertIsNone(jobstate.read_state(self.dirs[1]))
        self.assertIn('paused', self.spark('queue').out)
        res = self.spark('queue', 'resume')
        self.assertEqual(res.rc, 0, res)
        self.wait_job_running(self.dirs[1])
        # halt: stop the current job AND pause
        res = self.spark('queue', 'halt', '-y')
        self.assertEqual(res.rc, 0, res)
        self.assertIn('stop (sw1.) sent', res.out)
        q = self.wait_entry(2, lambda e: e['status'] == 'done')
        self.assertEqual(q['entries'][1]['outcome'], 'stopped')
        self.assertTrue(q['paused'])
        self.assertEqual(q['entries'][2]['status'], 'pending')
        res = self.spark('queue', 'end')
        self.assertEqual(res.rc, 0, res)
        q = self.wait_ended()
        self.assertEqual(q['status'], 'finished')
        self.assertIsNone(jobstate.read_state(self.dirs[2]))
        # end refuses later requests; resume continues with case03
        res = self.spark('queue', 'pause')
        self.assertEqual(res.rc, 1, res)
        res = self.spark('rl', '-y', '-d', '--resume', 'runlist.dat')
        self.assertEqual(res.rc, 0, res)
        q = self.wait_ended()
        self.assertEqual(q['entries'][2]['outcome'], 'normal')

    def test_unreachable_node_fails_the_queue_and_resume(self):
        flag = os.path.join(self.tmp, 'node-down')
        self.start(SPARK_STUB_DOWN='n006', SPARK_STUB_DOWN_WHILE=flag, **LONG)
        self.wait_job_running(self.dirs[0])
        helpers.write(flag, '')
        self.spark('stop', '-y', cwd=self.dirs[0])
        q = self.wait_ended()
        self.assertEqual(q['status'], 'failed')
        self.assertIn('n006 unreachable', q['reason'])
        self.assertEqual(self.statuses(q), [('done', 'stopped'), ('failed', None),
                                            ('skipped', None)])
        self.assertEqual(q['entries'][1]['failure'], 'nodes')
        self.assertIsNone(jobstate.read_state(self.dirs[1]))
        res = self.spark('queue')
        self.assertIn('FAILED: n006 unreachable', res.out)
        self.assertIn('not started: n006 unreachable', res.out)
        self.assertIn('skip', res.out)
        self.assertIn('FAILED', self.spark('ls').out)
        # still down: resume is refused up front
        res = self.spark('rl', '-y', '--resume', 'runlist.dat', SPARK_STUB_DOWN='n006')
        self.assertEqual(res.rc, 1, res)
        os.remove(flag)
        res = self.spark('rl', '-y', '-d', '--resume', 'runlist.dat')
        self.assertEqual(res.rc, 0, res)
        q = self.wait_ended()
        self.assertEqual(q['status'], 'finished')
        self.assertEqual(self.statuses(q), [('done', 'stopped'), ('done', 'normal'),
                                            ('done', 'normal')])

    def test_node_down_while_job_waits_fails_the_queue(self):
        # the supervisor sees the node die while waiting for a busy node
        busy, down = os.path.join(self.tmp, 'busy'), os.path.join(self.tmp, 'down')
        helpers.write(busy, '')
        self.start(SPARK_STUB_BUSY='n005', SPARK_STUB_BUSY_WHILE=busy,
                   SPARK_STUB_DOWN='n006', SPARK_STUB_DOWN_WHILE=down)
        self.assertTrue(helpers.wait_for(
            lambda: (jobstate.read_state(self.dirs[0]) or {}).get('status') == 'waiting'))
        helpers.write(down, '')
        q = self.wait_ended()
        self.assertEqual(q['status'], 'failed')
        self.assertEqual(self.statuses(q), [('failed', None), ('skipped', None),
                                            ('skipped', None)])

    def test_edit_pending_entries(self):
        extra = os.path.join(self.jobs, 'extra')
        os.mkdir(extra)
        self.start('--paused', **LONG)
        res = self.spark('rl', '-n', 'runlist.dat')
        self.assertEqual(res.rc, 1, res)        # already running
        self.assertIn('already', res.err)
        res = self.spark('queue', 'add', extra)
        self.assertEqual(res.rc, 1, res)
        self.assertIn('refused', res.out)
        self.assertIn('dyn.k not found', res.out)
        helpers.write(os.path.join(extra, 'dyn.k'), '')
        res = self.spark('queue', 'add', 'extra', '--at', '1')
        self.assertEqual(res.rc, 0, res)
        self.assertIn('as #1', res.out)
        res = self.spark('queue', 'mv', 'case01', '--to', '4')
        self.assertEqual(res.rc, 0, res)
        res = self.spark('queue', 'rm', '2')       # case02
        self.assertEqual(res.rc, 0, res)
        q = self.queue()
        self.assertEqual([os.path.basename(e['path']) for e in q['entries']],
                         ['extra', 'case03', 'case01'])
        self.assertEqual(q['removed'][0]['path'], self.dirs[1])
        res = self.spark('queue', 'flags', 'case01', '--infmak')
        self.assertEqual(res.rc, 1, res)
        self.assertIn('infmak not found', res.out)
        res = self.spark('queue', 'settings', '--memory', '700', '--nodes', '7,8')
        self.assertEqual(res.rc, 0, res)
        self.assertIn('n007 n008  1420s  700 Mwords', res.out)
        res = self.spark('queue', 'export')
        self.assertEqual(res.out.splitlines(), [extra, self.dirs[2], self.dirs[0]])
        res = self.spark('queue', 'resume')
        self.wait_job_running(extra)
        conf, _ = cfg.load_layered(os.path.join(extra, 'runjob.cfg'))
        self.assertEqual((conf.nodes, conf.memory), ([7, 8], 700))
        res = self.spark('queue', 'rm', '1')
        self.assertEqual(res.rc, 1, res)
        self.assertIn('has started', res.out)
        res = self.spark('queue', 'mv', '3', '--to', '1')
        self.assertEqual(res.rc, 1, res)
        self.assertIn('outside the runs that have not started (2-3)', res.out)

    def test_restart_flag_needs_a_dump(self):
        res = self.spark('rl', '-y', '--restart', '3', 'runlist.dat')
        self.assertEqual(res.rc, 1, res)
        helpers.write(os.path.join(self.dirs[2], 'd3dump01'), '')
        helpers.write(os.path.join(self.dirs[2], 'd3plot'), '')
        self.start('--restart', '3')
        q = self.wait_ended()
        self.assertEqual(self.statuses(q), [('done', 'normal')] * 3)
        conf = cfg.load_legacy(os.path.join(self.dirs[2], 'runjob.cfg'))
        self.assertTrue(conf.restart)
        self.assertFalse(cfg.load_legacy(os.path.join(self.dirs[0], 'runjob.cfg')).restart)
        self.assertTrue(os.path.exists(os.path.join(self.dirs[2], 'd3plot')))

    def test_directory_in_two_queues_refused(self):
        self.start('--paused')
        other = os.path.join(self.jobs, 'other.dat')
        helpers.write(other, 'case02\n')
        res = self.spark('rl', '-y', 'other.dat')
        self.assertEqual(res.rc, 1, res)
        self.assertIn('already in the active runlist', res.out)
        # from inside a run directory, `spark queue` finds its queue
        res = self.spark('queue', cwd=self.dirs[1])
        self.assertIn(self.runlist, res.out)

    def test_lost_runner_resume_adopts_the_running_job(self):
        self.start(**LONG)
        self.wait_job_running(self.dirs[0])
        q = self.queue()
        os.kill(q['runner_pid'], signal.SIGKILL)
        self.assertTrue(helpers.wait_for(lambda: 'runner lost' in self.spark('queue').out))
        res = self.spark('queue', 'pause')
        self.assertEqual(res.rc, 1, res)
        self.assertIn('runner', res.err)
        self.assertEqual(jobstate.read_state(self.dirs[0])['status'], 'running')
        res = self.spark('rl', '-y', '-d', '--resume', 'runlist.dat')
        self.assertEqual(res.rc, 0, res)
        self.spark('stop', '-y', cwd=self.dirs[0])
        self.wait_entry(1, lambda e: e['status'] == 'done')
        self.assertEqual(self.queue()['entries'][0]['outcome'], 'stopped')
        self.wait_job_running(self.dirs[1])


    # -- runs on nodes of their own (docs/RUNLIST.md section 7.1) ---------
    def names(self, q=None):
        return [os.path.basename(e['path']) for e in (q or self.queue())['entries']]

    def test_own_nodes_run_alongside(self):
        self.start(**LONG)
        self.wait_job_running(self.dirs[0])
        res = self.spark('queue', 'nodes', '3', '--nodes', '7,8')
        self.assertEqual(res.rc, 0, res)
        self.assertIn('on n007 n008', res.out)
        self.wait_job_running(self.dirs[2])
        self.assertEqual(jobstate.read_state(self.dirs[0])['status'], 'running')
        q = self.wait_queue(lambda q: len(q['running']) == 2)
        # started runs move up, above the runs not started
        self.assertEqual(self.names(q), ['case01', 'case03', 'case02'])
        self.assertEqual(sorted(q['running']), [1, 3])
        conf, _ = cfg.load_layered(os.path.join(self.dirs[2], 'runjob.cfg'))
        self.assertEqual(conf.nodes, [7, 8])
        self.assertEqual(jobstate.read_job(self.dirs[2])['queue']['number'], 2)
        res = self.spark('queue', 'status')
        self.assertIn('on n007 n008', res.out)
        self.assertIn('job %s' % q['entries'][1]['job_id'], res.out)
        self.assertIn('5,6,7,8', self.spark('ls').out)
        # case02 is on the queue's nodes: it waits for case01, not case03
        self.assertIsNone(jobstate.read_state(self.dirs[1]))
        self.spark('stop', '-y', cwd=self.dirs[0])
        self.wait_job_running(self.dirs[1])
        self.assertEqual(jobstate.read_state(self.dirs[2])['status'], 'running')
        conf, _ = cfg.load_layered(os.path.join(self.dirs[1], 'runjob.cfg'))
        self.assertEqual(conf.nodes, [5, 6])
        # halt stops every running job
        res = self.spark('queue', 'halt', '-y')
        self.assertEqual(res.rc, 0, res)
        self.assertIn('the 2 running jobs', res.out)
        q = self.wait_queue(lambda q: not q['running'])
        self.assertEqual(self.statuses(q), [('done', 'stopped')] * 3)
        self.assertTrue(q['paused'])

    def test_queue_nodes_changed_mid_run_still_one_at_a_time(self):
        self.start(**LONG)
        self.wait_job_running(self.dirs[0])
        self.wait_queue(lambda q: q['running'] == [1])
        self.assertEqual(self.queue()['entries'][0]['ran_on'], [5, 6])
        res = self.spark('queue', 'settings', '--nodes', '7,8')
        self.assertEqual(res.rc, 0, res)
        time.sleep(2)
        self.assertIsNone(jobstate.read_state(self.dirs[1]))
        self.assertIn('5,6,7,8', self.spark('ls').out)
        self.spark('stop', '-y', cwd=self.dirs[0])
        self.wait_job_running(self.dirs[1])
        conf, _ = cfg.load_layered(os.path.join(self.dirs[1], 'runjob.cfg'))
        self.assertEqual(conf.nodes, [7, 8])

    def test_waiting_run_holds_its_place(self):
        self.start('--paused', **LONG)
        self.spark('queue', 'nodes', '2', '--nodes', '6,7')
        self.spark('queue', 'nodes', '3', '--nodes', '7,8')
        res = self.spark('queue', 'resume')
        self.assertEqual(res.rc, 0, res)
        self.wait_job_running(self.dirs[0])
        # case02 waits for n006; case03 would fit on n007 n008, but case02
        # was first and needs n007, so case03 waits too
        time.sleep(2)
        self.assertIsNone(jobstate.read_state(self.dirs[1]))
        self.assertIsNone(jobstate.read_state(self.dirs[2]))
        self.spark('stop', '-y', cwd=self.dirs[0])
        self.wait_job_running(self.dirs[1])
        self.assertIsNone(jobstate.read_state(self.dirs[2]))
        self.spark('stop', '-y', cwd=self.dirs[1])
        self.wait_job_running(self.dirs[2])

    def test_nodes_back_to_the_queues(self):
        self.start('--paused')
        res = self.spark('queue', 'nodes', 'case02', '--nodes', '7')
        self.assertEqual(res.rc, 0, res)
        self.assertEqual(self.queue()['entries'][1]['nodes'], [7])
        res = self.spark('queue', 'nodes', '2', '--default')
        self.assertEqual(res.rc, 0, res)
        self.assertIn("(the queue's nodes)", res.out)
        self.assertIsNone(self.queue()['entries'][1]['nodes'])
        res = self.spark('queue', 'nodes', '2', '--nodes', '99')
        self.assertEqual(res.rc, 1, res)
        self.assertIn('not on this cluster', res.out)
        res = self.spark('queue', 'nodes', '2')
        self.assertEqual(res.rc, 1, res)
        # a queue settings change leaves runs with their own nodes alone
        self.spark('queue', 'nodes', '3', '--nodes', '9,10')
        self.spark('queue', 'settings', '--nodes', '7,8')
        q = self.queue()
        self.assertEqual(q['entries'][2]['nodes'], [9, 10])
        self.assertEqual(qstate.entry_nodes(q, q['entries'][1]), [7, 8])

    def test_unreachable_node_fails_only_its_runs(self):
        flag = os.path.join(self.tmp, 'node-down')
        helpers.write(flag, '')
        self.start(SPARK_STUB_DOWN='n007', SPARK_STUB_DOWN_WHILE=flag, **LONG)
        self.wait_job_running(self.dirs[0])
        res = self.spark('queue', 'nodes', '2', '--nodes', '7,8')
        self.assertEqual(res.rc, 0, res)
        q = self.wait_entry(2, lambda e: e['status'] == 'failed')
        self.assertEqual(q['entries'][1]['failure'], 'nodes')
        self.assertIn('n007 unreachable', q['entries'][1]['detail'])
        # the queue and the run on n005 n006 go on
        self.assertEqual(q['status'], 'running')
        self.assertEqual(q['entries'][2]['status'], 'pending')
        self.assertEqual(jobstate.read_state(self.dirs[0])['status'], 'running')
        self.assertIn('n007 unreachable', self.spark('queue', 'status').out)
        # node back: retry puts it back in the queue while case01 runs
        os.remove(flag)
        res = self.spark('queue', 'retry')
        self.assertEqual(res.rc, 0, res)
        self.assertIn('1 run back in the queue', res.out)
        self.wait_job_running(self.dirs[1])
        self.assertIsNone(self.queue()['node_failure'])
        self.spark('stop', '-y', cwd=self.dirs[0])
        self.spark('stop', '-y', cwd=self.dirs[1])
        q = self.wait_ended()
        self.assertEqual(q['status'], 'finished', q)
        self.assertEqual(sorted(self.statuses(q)), [('done', 'normal'), ('done', 'stopped'),
                                                    ('done', 'stopped')])

    def test_queue_node_down_others_finish_then_failed(self):
        # n006 dies: the runs on the queue's nodes are skipped, the run on
        # its own nodes finishes, then the queue ends as failed
        flag = os.path.join(self.tmp, 'node-down')
        extra = os.path.join(self.jobs, 'extra')
        os.mkdir(extra)
        helpers.write(os.path.join(extra, 'dyn.k'), '')
        self.start(SPARK_STUB_DOWN='n006', SPARK_STUB_DOWN_WHILE=flag, **LONG)
        self.wait_job_running(self.dirs[0])
        self.spark('queue', 'add', 'extra')
        self.spark('queue', 'nodes', 'extra', '--nodes', '9')
        self.wait_job_running(extra)
        helpers.write(flag, '')
        self.spark('stop', '-y', cwd=self.dirs[0])
        q = self.wait_entry(4, lambda e: e['status'] == 'skipped')
        self.assertEqual(q['status'], 'running')
        self.assertEqual(self.names(q), ['case01', 'extra', 'case02', 'case03'])
        self.assertEqual(self.statuses(q)[2:], [('failed', None), ('skipped', None)])
        self.spark('stop', '-y', cwd=extra)
        q = self.wait_ended()
        self.assertEqual(q['status'], 'failed')
        self.assertIn('n006 unreachable', q['reason'])
        os.remove(flag)
        res = self.spark('rl', '-y', '-d', '--resume', 'runlist.dat')
        self.assertEqual(res.rc, 0, res)
        q = self.wait_ended()
        self.assertEqual(q['status'], 'finished', q)
        self.assertEqual(self.statuses(q)[2:], [('done', 'normal')] * 2)

    def test_lost_runner_resume_adopts_every_running_job(self):
        self.start(**LONG)
        self.wait_job_running(self.dirs[0])
        self.spark('queue', 'nodes', '3', '--nodes', '7,8')
        self.wait_job_running(self.dirs[2])
        self.wait_queue(lambda q: len(q['running']) == 2)
        os.kill(self.queue()['runner_pid'], signal.SIGKILL)
        self.assertTrue(helpers.wait_for(lambda: 'runner lost' in self.spark('queue').out))
        res = self.spark('rl', '-y', '-d', '--resume', 'runlist.dat')
        self.assertEqual(res.rc, 0, res)
        self.assertEqual(sorted(self.queue()['running']), [1, 3])
        self.spark('stop', '-y', cwd=self.dirs[2])
        q = self.wait_entry(2, lambda e: e['status'] == 'done')
        self.assertEqual(q['entries'][1]['outcome'], 'stopped')
        self.assertEqual(jobstate.read_state(self.dirs[0])['status'], 'running')
        self.assertIsNone(jobstate.read_state(self.dirs[1]))

    def test_resume_reads_an_older_queue_json(self):
        # a queue started before parallel runs: `current`, no `running`
        self.start(**LONG)
        self.wait_job_running(self.dirs[0])
        self.wait_queue(lambda q: q['running'] == [1])
        os.kill(self.queue()['runner_pid'], signal.SIGKILL)
        q = self.queue()
        q['current'] = q.pop('running')[0]
        q.pop('node_failure', None)
        qstate.write_queue(self.qdir, q)
        self.assertIn('running', self.spark('queue', 'status').out)
        self.assertTrue(helpers.wait_for(lambda: 'runner lost' in self.spark('queue').out))
        res = self.spark('rl', '-y', '-d', '--resume', 'runlist.dat')
        self.assertEqual(res.rc, 0, res)
        q = self.queue()
        self.assertEqual(q['running'], [1])
        self.assertNotIn('current', q)
        self.spark('stop', '-y', cwd=self.dirs[0])
        self.wait_job_running(self.dirs[1])


if __name__ == '__main__':
    unittest.main()
