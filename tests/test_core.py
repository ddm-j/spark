# -*- coding: utf-8 -*-
"""Unit tests: strict cfg parser, defaults layering, registry, command
checks, cleanup lists."""
from __future__ import absolute_import, division, print_function, unicode_literals

import os
import unittest

from tests import helpers

from spark import cfg, cleanup, command, registry, sitecfg
from spark.errors import ConfigError, LegacyUndefined, PreflightError, RegistryError

SITE_VERSIONS = os.path.join(helpers.REPO, 'site', 'versions.ini')


class StrictParser(unittest.TestCase):
    def parse(self, text):
        return cfg.parse_strict(text, 'test.cfg')[0]

    def test_example_file(self):
        values = self.parse(helpers.example_cfg())
        self.assertEqual(values, {'nodes': [5, 6], 'version': '1420s', 'memory': 500,
                                  'infmak': False, 'restart': False, 'cleand': True})

    def test_fixes_legacy_quirks(self):
        values = self.parse('Version: 1410S\n  memory: 2000M\nnodes: 5,6 ! not 12\n'
                            'infmak:yes\nrestart:  n\ncleand: on # comment\n')
        self.assertEqual(values, {'nodes': [5, 6], 'version': '1410s', 'memory': 2000,
                                  'infmak': True, 'restart': False, 'cleand': True})

    def test_node_forms(self):
        self.assertEqual(self.parse('nodes: n005 n6 7-9, 12')['nodes'], [5, 6, 7, 8, 9, 12])
        self.assertEqual(self.parse('nodes: 12 5')['nodes'], [5, 12])

    def test_errors_name_the_line(self):
        bad = {
            'nodes: 4': 'node 4 is not a compute node',
            'nodes: 13': 'node 13',
            'nodes: 5 5': 'listed twice',
            'nodes: five': 'not a node number',
            'nodes:': 'no nodes',
            'memory: 500.0': 'whole number',
            'memory: 0': 'greater than zero',
            'restart: maybe': 'expected Y or N',
            'version: 1420s 1410s': 'exactly one',
            'colour: red': 'unknown keyword',
            'just text': 'expected "keyword: value"',
            'memory: 5\nmemory: 6': 'already set on line 2',
        }
        for text, msg in bad.items():
            with self.assertRaises(ConfigError) as ctx:
                self.parse('! c\n' + text + '\n')
            self.assertIn(msg, ctx.exception.message, text)
            self.assertIn('test.cfg line', ctx.exception.message)

    def test_crlf_and_header(self):
        text = helpers.example_cfg().replace('\n', '\r\n')
        self.assertEqual(self.parse(text)['nodes'], [5, 6])


class Layering(unittest.TestCase):
    def setUp(self):
        self.reg = registry.load(SITE_VERSIONS)

    def test_priority_and_builtin(self):
        conf, prov = cfg.resolve([('run', {'memory': 900}),
                                  ('user', {'nodes': [7], 'memory': 100}),
                                  ('site', {'nodes': [5, 6], 'version': '1420s'})],
                                 self.reg)
        self.assertEqual(conf, cfg.RunConfig([7], '1420s', 900, False, False, True))
        self.assertEqual(prov['memory'], 'run')
        self.assertEqual(prov['nodes'], 'user')
        self.assertEqual(prov['version'], 'site')
        self.assertEqual(prov['cleand'], 'built-in default')

    def test_missing_and_unknown(self):
        with self.assertRaises(ConfigError) as ctx:
            cfg.resolve([('run', {'memory': 900})], self.reg)
        self.assertIn('nodes, version', ctx.exception.message)
        with self.assertRaises(ConfigError) as ctx:
            cfg.resolve([('run', {'nodes': [5], 'version': '1200d', 'memory': 1})],
                        self.reg)
        self.assertIn('1200d', ctx.exception.message)

    def test_load_layered_uses_the_default_cfg(self):
        with helpers.TempDir() as tmp:
            old = os.environ.get('HOME')
            os.environ['HOME'] = tmp                 # no ~/.spark/spark.ini
            try:
                site_default = 'default runjob.cfg %s' % sitecfg.site_file('defaults.cfg')
                helpers.write(os.path.join(tmp, 'runjob.cfg'), 'memory: 64\n')
                conf, prov = cfg.load_layered(os.path.join(tmp, 'runjob.cfg'), self.reg)
                self.assertEqual(conf.memory, 64)
                self.assertEqual(conf.nodes, [5, 6])
                self.assertEqual(prov['nodes'], site_default)

                # a user's own default_cfg wins over the site one
                mine = os.path.join(tmp, 'my.cfg')
                helpers.write(mine, helpers.example_cfg().replace('nodes: 5 6', 'nodes: 9'))
                os.mkdir(os.path.join(tmp, '.spark'))
                helpers.write(os.path.join(tmp, '.spark', 'spark.ini'),
                              '[run]\ndefault_cfg = ~/my.cfg\n')
                conf, prov = cfg.load_layered(os.path.join(tmp, 'nope.cfg'), self.reg)
                self.assertEqual((conf.nodes, conf.memory), ([9], 500))
                self.assertEqual(prov['nodes'], 'default runjob.cfg %s' % mine)
            finally:
                os.environ['HOME'] = old


class LegacyParserUnits(unittest.TestCase):
    def test_line_numbers_recorded(self):
        lc = cfg.parse_legacy(helpers.example_cfg())
        self.assertEqual(lc.lines['nodes'], 8)
        self.assertEqual(lc.lines['version'], 32)

    def test_missing_file_is_runjob_stop(self):
        with helpers.TempDir() as tmp:
            with self.assertRaises(ConfigError) as ctx:
                cfg.load_legacy(os.path.join(tmp, 'runjob.cfg'))
            self.assertEqual(ctx.exception.message, 'runjob.cfg File Missing, Stopping!')

    def test_undefined_has_hint(self):
        with self.assertRaises(LegacyUndefined) as ctx:
            cfg.parse_legacy('nodes: 5\nversion: 1420s\n')
        self.assertIn('memory', ctx.exception.message)
        self.assertTrue(ctx.exception.hint)


class Registry(unittest.TestCase):
    def test_site_registry(self):
        reg = registry.load(SITE_VERSIONS)
        self.assertEqual(len(reg), 39)
        v = reg.get('1400d')
        self.assertEqual(v.precision, 'double')
        self.assertEqual(v.bytes_per_word, 8)
        self.assertEqual(v.args, ['plabels=yes'])
        self.assertTrue(v.path.startswith('/home/dmalechuk/LSTC/MPP/ls-dyna_mpp_d_F14_0_0'))
        with self.assertRaises(RegistryError) as ctx:
            reg.get('9999s')
        self.assertIn('1420s', ctx.exception.hint)

    def test_spark_dyna_home(self):
        with helpers.TempDir() as tmp:
            helpers.write(os.path.join(tmp, 'versions.ini'),
                          '[x1]\nprecision = s\ndir = /opt/x\nbinary = dyna\n')
            os.environ['SPARK_DYNA_HOME'] = tmp
            try:
                reg = registry.load()
            finally:
                del os.environ['SPARK_DYNA_HOME']
            self.assertEqual(reg.get('x1').path, '/opt/x/dyna')
            self.assertEqual(reg.get('x1').args, [])

    def test_invalid_registries(self):
        bad = {
            'missing.ini': None,
            'empty.ini': '',
            'noprec.ini': '[a]\ndir = /x\nbinary = b\n',
            'badprec.ini': '[a]\nprecision = quad\ndir = /x\nbinary = b\n',
            'reldir.ini': '[a]\nprecision = s\ndir = x\nbinary = b\n',
            'badbin.ini': '[a]\nprecision = s\ndir = /x\nbinary = a b\n',
            'syntax.ini': 'no section\n',
        }
        with helpers.TempDir() as tmp:
            for name, text in bad.items():
                path = os.path.join(tmp, name)
                if text is not None:
                    helpers.write(path, text)
                with self.assertRaises(RegistryError):
                    registry.load(path)


class Command(unittest.TestCase):
    def test_path_check(self):
        command.check_legacy_path('/data/user/job-1/run_2.5')
        for bad in ('/data/my job', '/data/a;b', '/data/$HOME', "/data/it's", '/data/\xe9'):
            with self.assertRaises(PreflightError):
                command.check_legacy_path(bad)

    def test_argv_and_length_limit(self):
        reg = registry.load(SITE_VERSIONS)
        conf = cfg.RunConfig([5, 6], '1420s', 500)
        line = command.build_legacy_line(conf, reg.get('1420s'), '/data/run')
        argv = command.legacy_argv(line)
        self.assertEqual(argv[:4], ['mpirun', '-r', 'ssh', '-genv'])
        self.assertEqual(argv[-3:], ['i=/data/run/dyn.k', 'memory=500M', 'memory2=500M'])
        long_path = '/data/' + 'x' * 300
        line = command.build_legacy_line(conf, reg.get('1420s'), long_path)
        with self.assertRaises(PreflightError) as ctx:
            command.legacy_argv(line)
        self.assertIn('truncates', ctx.exception.message)


class Cleanup(unittest.TestCase):
    def test_strict_spares_user_files(self):
        names = ['d3plot', 'd3plot01', 'd3plot_notes.txt', 'scr0000', 'scripts',
                 'status.out', 'status_report.txt', 'binout0000', 'mes0000',
                 'kill_by_pid', 'adptmp', 'EROSION', 'd3plot_old', 'dyn.k',
                 'nodout', 'glstat', 'd3dump01', 'runjob.cfg', 'spark.log']
        dirs = ('scripts', 'adptmp', 'EROSION', 'd3plot_old')
        with helpers.TempDir() as tmp:
            for n in names:
                if n in dirs:
                    os.mkdir(os.path.join(tmp, n))
                else:
                    helpers.write(os.path.join(tmp, n), '')
            self.assertEqual(cleanup.strict_targets(tmp), sorted([
                'EROSION', 'adptmp', 'binout0000', 'd3dump01', 'd3plot', 'd3plot01',
                'glstat', 'kill_by_pid', 'mes0000', 'nodout', 'scr0000', 'status.out']))

    def test_remove_reports_failures_only(self):
        with helpers.TempDir() as tmp:
            os.mkdir(os.path.join(tmp, 'adptmp'))
            helpers.write(os.path.join(tmp, 'adptmp', 'x'), '')
            os.symlink('/nonexistent', os.path.join(tmp, 'd3plot'))
            self.assertEqual(cleanup.remove(tmp, ['adptmp', 'd3plot', 'gone']), [])
            self.assertEqual(os.listdir(tmp), [])

    def test_legacy_glob_with_special_cwd(self):
        with helpers.TempDir() as tmp:
            odd = os.path.join(tmp, 'run[1]')
            os.mkdir(odd)
            helpers.write(os.path.join(odd, 'd3plot'), '')
            self.assertEqual(cleanup.legacy_targets(odd), ['d3plot'])


if __name__ == '__main__':
    unittest.main()
