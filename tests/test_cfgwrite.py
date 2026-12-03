# -*- coding: utf-8 -*-
"""Writing runjob.cfg in the legacy layout (runs under Python 2.7.5 and 3)."""
from __future__ import absolute_import, division, print_function, unicode_literals

import os
import random
import unittest

from tests import helpers, quirk_cases

from spark import cfg, cfgwrite, jobstate, registry


def conf(**kw):
    base = dict(nodes=[7, 9, 12], version='1610d', memory=1234, infmak=True,
                restart=False, cleand=False)
    base.update(kw)
    return cfg.RunConfig(**base)


class Writer(unittest.TestCase):
    def test_example_keeps_comments_and_layout(self):
        text = helpers.example_cfg()
        out, how = cfgwrite.render(conf(), text, text)
        self.assertEqual(how, 'edited')
        old, new = text.splitlines(), out.splitlines()
        self.assertEqual(len(old), len(new))
        changed = [(a, b) for a, b in zip(old, new) if a != b]
        self.assertEqual([b for _, b in changed],
                         ['nodes: 7 9 12', 'version: 1610d', 'memory: 1234', 'infmak: Y',
                          'cleand: N'])
        self.assertTrue(cfgwrite.reads_as(out, conf()))

    def test_every_quirk_case_reads_back_exactly(self):
        """Whatever the existing file looks like, both runjob v2.08 (emulated;
        checked against the real binary when this was written) and spark read
        back exactly the settings that were saved."""
        reg = registry.load()
        rnd = random.Random(11)
        template = helpers.example_cfg()
        for name, text in quirk_cases.cases():
            c = cfg.RunConfig(sorted(rnd.sample(range(5, 13), rnd.randint(1, 4))),
                              rnd.choice(reg.keys()), rnd.randint(1, 99999),
                              rnd.random() < .5, rnd.random() < .5, rnd.random() < .5)
            out, how = cfgwrite.render(c, text, template)
            self.assertTrue(cfgwrite.reads_as(out, c), name)
            self.assertIn(how, ('edited', 'rebuilt'), name)

    def test_missing_keywords_are_added(self):
        out, how = cfgwrite.render(conf(), 'memory: 5\n')
        self.assertEqual(how, 'edited')
        self.assertTrue(out.startswith('memory: 1234\n'))
        self.assertIn('! Restart Old Job (d3dump01) [N or Y]\nrestart: N\n', out)

    def test_duplicates_are_left_as_comments(self):
        text = helpers.example_cfg() + 'memory: 900\n'
        out, _ = cfgwrite.render(conf(), text, text)
        self.assertIn('! (spark: duplicate removed) memory: 900', out)
        self.assertTrue(cfgwrite.reads_as(out, conf()))

    def test_crlf_is_kept(self):
        text = helpers.example_cfg().replace('\n', '\r\n')
        out, how = cfgwrite.render(conf(), text, None)
        if how == 'edited':
            self.assertEqual(out.count('\r\n'), out.count('\n'))
        self.assertTrue(cfgwrite.reads_as(out, conf()))

    def test_no_file_at_all(self):
        out, how = cfgwrite.render(conf(), None, None)
        self.assertEqual(how, 'new')
        self.assertTrue(cfgwrite.reads_as(out, conf()))
        self.assertIn('*** RUNJOB v2.08 Input File ***', out)


class Save(unittest.TestCase):
    def test_save_backs_up_and_is_idempotent(self):
        with helpers.TempDir() as run:
            path = os.path.join(run, 'runjob.cfg')
            helpers.write(path, helpers.example_cfg())
            self.assertEqual(cfgwrite.save(run, conf()), 'edited')
            self.assertEqual(helpers.read(jobstate.path(run, 'runjob.cfg.bak')),
                             helpers.example_cfg())
            self.assertEqual(cfg.load_legacy(path), conf())
            self.assertEqual(cfgwrite.save(run, conf()), 'unchanged')
            self.assertEqual([n for n in os.listdir(run) if 'tmp' in n], [])


if __name__ == '__main__':
    unittest.main()
