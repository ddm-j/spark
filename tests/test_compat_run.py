# -*- coding: utf-8 -*-
"""Behaviour tests: `spark run --compat -y` against the stub cluster."""
from __future__ import absolute_import, division, print_function, unicode_literals

import os
import signal
import subprocess
import sys
import time
import unittest

from tests import helpers, quirk_cases

from spark import cfg, cluster, command, license, registry


def make_run_dir(tmp, cfg_text=None, files=('dyn.k',)):
    run = os.path.join(tmp, 'run')
    os.mkdir(run)
    helpers.write(os.path.join(run, 'runjob.cfg'),
                  cfg_text if cfg_text is not None else helpers.example_cfg())
    for name in files:
        helpers.write(os.path.join(run, name), '')
    return run


def log_lines(path):
    if not os.path.exists(path):
        return []
    return helpers.read(path).splitlines()


class CompatRun(unittest.TestCase):
    def setUp(self):
        self.tmp_ctx = helpers.TempDir()
        self.tmp = self.tmp_ctx.__enter__()
        self.log = os.path.join(self.tmp, 'stub.log')

    def tearDown(self):
        self.tmp_ctx.__exit__(None, None, None)

    def env(self, **extra):
        return helpers.stub_env(self.log, **extra)

    def spark(self, run, *args, **extra):
        args = args or ('run', '--compat', '-y', '--busy-wait', '1')
        return helpers.run_spark(args, run, self.env(**extra))

    # ------------------------------------------------------------------
    def test_normal_run_matches_runjob(self):
        run = make_run_dir(self.tmp, files=('dyn.k', 'd3plot01', 'notes.txt'))
        res = self.spark(run)
        self.assertEqual(res.rc, 0, res)

        conf = cfg.parse_legacy(helpers.example_cfg())
        line = command.build_legacy_line(conf, registry.load().get('1420s'), run)
        log = log_lines(self.log)
        self.assertIn('mpirun ' + line[len('mpirun '):], log)
        self.assertEqual(helpers.read(os.path.join(run, '.spark', 'appfile')), line + '\n')
        self.assertFalse(os.path.exists(os.path.join(run, 'appfile')))  # rj's file

        pid = [l for l in log if l.startswith('fake_dyna start')][0].split('=')[1]
        self.assertIn('ssh n005 kill -9 %s 900000 900001 900002' % pid, log)  # kill_by_pid ran
        self.assertEqual(log[-1], 'lstc_qkill %s@n005.cae.local' % pid)
        self.assertFalse(os.path.exists(os.path.join(run, 'd3plot01')))
        self.assertTrue(os.path.exists(os.path.join(run, 'notes.txt')))
        self.assertIn('N o r m a l    t e r m i n a t i o n', res.out)
        self.assertIn('mpirun exited with code 0', res.out)

    def test_busy_node_waits_then_runs_and_cleans_after_wait(self):
        run = make_run_dir(self.tmp, files=('dyn.k', 'd3plot01'))
        busy_flag = os.path.join(self.tmp, 'busy')
        helpers.write(busy_flag, '')
        proc = subprocess.Popen(
            [sys.executable, helpers.SPARK, 'run', '--compat', '-y', '--busy-wait', '1'],
            cwd=run, env=self.env(SPARK_STUB_BUSY='n006', SPARK_STUB_BUSY_WHILE=busy_flag),
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, preexec_fn=os.setsid)
        try:
            self.assertTrue(helpers.wait_for(
                lambda: log_lines(self.log).count('ssh n006 ps -A') >= 2))
            # still waiting: nothing deleted, nothing launched
            self.assertTrue(os.path.exists(os.path.join(run, 'd3plot01')))
            self.assertFalse([l for l in log_lines(self.log) if l.startswith('mpirun')])
            os.remove(busy_flag)
            out, err = proc.communicate()
        finally:
            if proc.poll() is None:
                os.killpg(proc.pid, signal.SIGKILL)
        out = out.decode('latin-1')
        self.assertEqual(proc.returncode, 0, out + err.decode('latin-1'))
        self.assertIn('Node n006 Currently in Use (ls-dyna_mpp_s_R (pid 4321)', out)
        self.assertFalse(os.path.exists(os.path.join(run, 'd3plot01')))

    def test_unreachable_node_is_a_clear_error(self):
        run = make_run_dir(self.tmp, files=('dyn.k', 'd3plot01'))
        res = self.spark(run, SPARK_STUB_DOWN='n006')
        self.assertEqual(res.rc, 1, res)
        self.assertIn('n006 unreachable: ssh: connect to host n006', res.err)
        self.assertIn('Nothing was deleted or launched', res.err)
        self.assertNotIn('Traceback', res.err)
        self.assertTrue(os.path.exists(os.path.join(run, 'd3plot01')))
        self.assertFalse([l for l in log_lines(self.log) if l.startswith('mpirun')])

    def test_ctrl_c_kills_mpirun_but_spark_cleans_license(self):
        run = make_run_dir(self.tmp)
        proc = subprocess.Popen(
            [sys.executable, helpers.SPARK, 'run', '--compat', '-y'], cwd=run,
            env=self.env(SPARK_STUB_DYNA_STEPS='400', SPARK_STUB_DYNA_PACE='0.05'),
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, preexec_fn=os.setsid)
        try:
            self.assertTrue(helpers.wait_for(
                lambda: any(l.startswith('fake_dyna start') for l in log_lines(self.log))
                and os.path.exists(os.path.join(run, 'kill_by_pid'))))
            os.killpg(proc.pid, signal.SIGINT)          # terminal Ctrl-C
            # as on the cluster: LS-DYNA now waits at its sense-switch prompt
            self.assertTrue(helpers.wait_for(
                lambda: 'fake_dyna sigint 1' in log_lines(self.log)))
            time.sleep(0.5)
            self.assertIsNone(proc.poll())
            os.killpg(proc.pid, signal.SIGINT)          # Ctrl-C again: abort
            out, err = proc.communicate()
        finally:
            if proc.poll() is None:
                os.killpg(proc.pid, signal.SIGKILL)
        out = out.decode('latin-1')
        log = log_lines(self.log)
        self.assertEqual(proc.returncode, 130, out + err.decode('latin-1'))
        self.assertIn('fake_dyna sigint 2', log)
        self.assertIn('Ctrl-C caught... cleaning up processes', out)
        self.assertIn('mpirun exited with code 130', out)
        self.assertTrue(log[-1].startswith('lstc_qkill '), log)

    def test_restart_never_runs_a_stale_kill_by_pid(self):
        text = helpers.example_cfg().replace('restart: N', 'restart: Y')
        run = make_run_dir(self.tmp, text, files=('dyn.k', 'd3dump01', 'd3plot01'))
        helpers.write(os.path.join(run, 'kill_by_pid'), 'ssh -x n009 kill -9 1\n')
        res = self.spark(run, SPARK_STUB_MPIRUN_MODE='quick', SPARK_STUB_KILL_LINE='none')
        self.assertEqual(res.rc, 0, res)
        log = log_lines(self.log)
        self.assertTrue(log[-1].startswith('mpirun ') and log[-1].endswith(
            'r=d3dump01 memory=500M memory2=500M'), log)
        self.assertIn('not written by this run', res.out)
        self.assertTrue(os.path.exists(os.path.join(run, 'd3plot01')))  # no cleanup

    def test_no_kill_by_pid(self):
        run = make_run_dir(self.tmp)
        res = self.spark(run, SPARK_STUB_MPIRUN_MODE='quick', SPARK_STUB_KILL_LINE='none')
        self.assertEqual(res.rc, 0, res)
        self.assertIn('no kill_by_pid was written', res.out)
        self.assertFalse([l for l in log_lines(self.log) if l.startswith('lstc_qkill')])

    def test_unexpected_kill_line_skips_qkill(self):
        run = make_run_dir(self.tmp)
        res = self.spark(run, SPARK_STUB_MPIRUN_MODE='quick',
                         SPARK_STUB_KILL_LINE='ssh n005 kill -9 12345')
        self.assertEqual(res.rc, 0, res)
        self.assertIn("'45@5 ki.cae.local'", res.out)
        self.assertIn('lstc_qkill skipped', res.out)
        self.assertFalse([l for l in log_lines(self.log) if l.startswith('lstc_qkill')])

    def test_mpirun_failure_code_is_returned(self):
        run = make_run_dir(self.tmp)
        res = self.spark(run, SPARK_STUB_MPIRUN_MODE='quick', SPARK_STUB_MPIRUN_EXIT='3')
        self.assertEqual(res.rc, 3, res)
        self.assertIn('lstc_qkill 12345@n005.cae.local', log_lines(self.log))

    def test_refusals_happen_before_anything_is_touched(self):
        example = helpers.example_cfg()
        cases = [
            (example.replace('nodes: 5 6', 'nodes: 5,6'), ('dyn.k',),
             '0 Nodes Requested, Stopping!'),
            (example.replace('memory: 500', 'memory: 2000M'), ('dyn.k',),
             'runjob v2.08 would crash reading "memory:"'),
            (example.replace('version: 1420s', 'version: 1200d'), ('dyn.k',),
             'MPP LS-DYNA Version Not Properly Selected, Stopping!'),
            (example.replace('memory: 500', 'memory: -5'), ('dyn.k',),
             'memory is -5'),
            (example, (), 'dyn.k not found'),
            (example.replace('restart: N', 'restart: Y'), ('dyn.k',), 'd3dump01 not found'),
            (None, (), 'no dyn.k and no runjob.cfg'),   # nothing copied either
        ]
        for i, (text, files, msg) in enumerate(cases):
            run = os.path.join(self.tmp, 'case%d' % i)
            os.mkdir(run)
            if text is not None:
                helpers.write(os.path.join(run, 'runjob.cfg'), text)
            for name in files + ('d3plot01',):
                helpers.write(os.path.join(run, name), '')
            res = self.spark(run)
            self.assertEqual(res.rc, 1, res)
            self.assertIn(msg, res.err)
            self.assertNotIn('Traceback', res.err)
            self.assertTrue(os.path.exists(os.path.join(run, 'd3plot01')), msg)
        self.assertEqual(log_lines(self.log), [])

    def test_path_with_space_refused(self):
        run = os.path.join(self.tmp, 'my run')
        os.mkdir(run)
        helpers.write(os.path.join(run, 'runjob.cfg'), helpers.example_cfg())
        helpers.write(os.path.join(run, 'dyn.k'), '')
        res = self.spark(run)
        self.assertEqual(res.rc, 1, res)
        self.assertIn("characters the legacy command line cannot carry: ' '", res.err)

    def test_symlinked_dir_uses_physical_path(self):
        run = make_run_dir(self.tmp)
        link = os.path.join(self.tmp, 'link')
        os.symlink(run, link)
        res = self.spark(link, SPARK_STUB_MPIRUN_MODE='quick')
        self.assertEqual(res.rc, 0, res)
        self.assertIn('i=%s/dyn.k' % run, [l for l in log_lines(self.log)
                                           if l.startswith('mpirun')][0])

    def test_dry_run_changes_nothing(self):
        run = make_run_dir(self.tmp, files=('dyn.k', 'd3plot01'))
        os.mkdir(os.path.join(run, 'scripts'))
        res = self.spark(run, 'run', '--compat', '-y', '--dry-run', SPARK_STUB_BUSY='n005')
        self.assertEqual(res.rc, 0, res)
        self.assertIn('n005 busy: ls-dyna_mpp_s_R (pid 4321)', res.out)
        self.assertIn('  scripts/\n', res.out)
        self.assertTrue(os.path.exists(os.path.join(run, 'd3plot01')))
        self.assertFalse(os.path.exists(os.path.join(run, '.spark')))
        self.assertFalse([l for l in log_lines(self.log) if l.startswith('mpirun')])


class Cli(unittest.TestCase):
    def setUp(self):
        self.tmp_ctx = helpers.TempDir()
        self.tmp = self.tmp_ctx.__enter__()
        self.env = helpers.stub_env(os.path.join(self.tmp, 'stub.log'))

    def tearDown(self):
        self.tmp_ctx.__exit__(None, None, None)

    def test_form_needs_a_terminal(self):
        res = helpers.run_spark(['run'], self.tmp, self.env)
        self.assertEqual(res.rc, 1)
        self.assertIn('the config form needs a terminal', res.err)
        res = helpers.run_spark(['run', '--compat'], self.tmp, self.env)
        self.assertIn('--compat has no config form', res.err)
        res = helpers.run_spark(['run', '--compat', '-y', '-d'], self.tmp, self.env)
        self.assertIn('--detach cannot be combined with --compat', res.err)

    def test_check_agreement_and_difference(self):
        helpers.write(os.path.join(self.tmp, 'runjob.cfg'), helpers.example_cfg())
        res = helpers.run_spark(['check'], self.tmp, self.env)
        self.assertEqual(res.rc, 0, res)
        self.assertIn('i=%s/dyn.k' % self.tmp, res.out)

        helpers.write(os.path.join(self.tmp, 'runjob.cfg'), helpers.example_cfg().replace(
            'nodes: 5 6', 'nodes: 5 ! not 12'))
        res = helpers.run_spark(['check'], self.tmp, self.env)
        self.assertEqual(res.rc, 1, res)
        self.assertIn('* nodes    n005,n012', res.out)
        self.assertIn('read this file differently', res.out)

        helpers.write(os.path.join(self.tmp, 'runjob.cfg'), helpers.example_cfg().replace(
            'nodes: 5 6', 'nodes: 5,6'))
        res = helpers.run_spark(['check'], self.tmp, self.env)
        self.assertEqual(res.rc, 1, res)
        self.assertIn('rj:    0 Nodes Requested, Stopping!', res.out)

    def test_versions(self):
        res = helpers.run_spark(['versions', '-v'], self.tmp, self.env)
        self.assertEqual(res.rc, 0, res)
        self.assertEqual(res.out.count('[not on this host]'), 39)
        self.assertIn('ls-dyna_mpp_s_R16_1_0', res.out)

    def test_bad_site_home(self):
        env = dict(self.env, SPARK_DYNA_HOME=os.path.join(self.tmp, 'nope'))
        res = helpers.run_spark(['versions'], self.tmp, env)
        self.assertEqual(res.rc, 1)
        self.assertIn('version registry not found', res.err)


class Units(unittest.TestCase):
    def test_kill_by_pid_parsing_matches_runjob(self):
        rows, _ = helpers.read_golden('kill_expected.txt')
        expected = dict((r[0], (r[1], r[2])) for r in rows)
        for name, line in quirk_cases.KILL_CASES:
            if line == 'none':
                continue
            kind, detail = expected[name]
            if kind == 'QKILL':
                node, pid = license.parse_kill_line_legacy(line + '\n')
                self.assertEqual(license.qkill_target(node, pid), detail, name)
            else:
                with self.assertRaises(ValueError):
                    license.parse_kill_line_legacy(line + '\n')

    def test_parse_ps(self):
        self.assertEqual(cluster.parse_ps(
            '  PID TTY          TIME CMD\n    1 ?        00:00:01 systemd\n'
            ' 4321 ?        01:00:00 ls-dyna_mpp_d_R\n'), ['ls-dyna_mpp_d_R (pid 4321)'])
        self.assertEqual(cluster.parse_ps('  PID TTY          TIME CMD\n'), [])
        with self.assertRaises(ValueError):
            cluster.parse_ps('Permission denied\n')

    def test_snapshot_detects_rewrite(self):
        with helpers.TempDir() as tmp:
            path = os.path.join(tmp, 'kill_by_pid')
            before = license.snapshot(path)
            self.assertIsNone(before)
            helpers.write(path, 'x\n')
            self.assertTrue(license.written_since(before, path))
            before = license.snapshot(path)
            self.assertFalse(license.written_since(before, path))
