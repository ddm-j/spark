#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Differential fuzz: spark's legacy cfg emulation vs the real runjob v2.08.

Generates random, often malformed runjob.cfg files, runs each through the
compiled legacy/runjob.f and through spark.cfg.parse_legacy +
spark.command.build_legacy_line, and reports any disagreement.  Cases where
spark reports undefined Fortran behaviour are skipped (the binary's answer
depends on stack garbage).

Usage (development host, Python 3 + gfortran):
    python3 tests/tools/fuzz_compat.py [N] [SEED]
"""
from __future__ import absolute_import, division, print_function, unicode_literals

import os
import random
import shutil
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, REPO)
sys.path.insert(0, HERE)

import legacy_ref  # noqa: E402
from spark import registry  # noqa: E402
from tests.test_golden import legacy_outcome  # noqa: E402

KEYS = ['1010s', '1010d', '1100s', '1100d', '1110s', '1110d', '910s', '910d',
        '1020s', '1020d', '1010su', '1110su', '1200s', '1200su', '1122s', '1300s',
        '1210s', '1210d', '1400s', '1310s', '1400d', '1122d', '1311s', '1311d',
        '1110du', '1200du', '1122du', '1400du', '1311du', '1311su', '1400su',
        '1410s', '1502s', '1410d', '1502d', '1420s', '1420d', '1610s', '1610d',
        '1200d', '1300d', '1610su', '1420S', '14.2.0', 'R14']
NODE_TOKENS = [';', '5;6', '5', '6', '7', '8', '9', '10', '11', '12', '4', '13', 'n005', '5,6',
               '1112', 'abc', '!', '! 10', '2010', '05', "'5'"]
MEMORY = ['500', '2000M', '-5', '+7', '500.0', '2*600', ', 500', '99999999999', '',
          '0', '12 ! c', "'500'", '/', '1e3', '0*5', '2147483647', '-2147483648',
          '2147483648', '750,', '3*']
YN = ['Y', 'N', 'y', 'n', 'yes', 'no', 'maybe', "'Y'", '', ', Y', '/', '2*Y', 'Nay',
      '"N"', 'N ! Y', 'NO', "'N''Y'", '0*Y']
SEPS = [' ', ' ', ' ', '  ', ',', '\t', ' , ']
FILLER = ['', '! comment', '!', '/', ', x', '   ', '\t', '*** header ***', "'", 'xyz: 1',
          '! nodes: 9', 'Y', '7', '500']


MILD_NODES = ['5', '6', '7', '8', '9', '10', '11', '12']
MILD_MEMORY = ['500', '1000', '2000', '250', '750 ! words', '64']
MILD_YN = ['Y', 'N', 'y', 'n', 'N ! Y', 'Y ! no']


def rand_line(rng, kw, mild=False):
    if mild and rng.random() < 0.9:
        if kw == 'nodes:':
            value = ' '.join(rng.sample(MILD_NODES, rng.randint(1, 4)))
        elif kw == 'version:':
            value = rng.choice(KEYS[:39])
            if rng.random() < 0.2:
                value += ' ! was ' + rng.choice(KEYS)
        elif kw == 'memory:':
            value = rng.choice(MILD_MEMORY)
        else:
            value = rng.choice(MILD_YN)
        return [kw + rng.choice([' ', ' ', '  ', '\t']) + value]
    space = rng.choice([' ', ' ', ' ', '', '  ', '\t'])
    keyword = kw
    r = rng.random()
    if r < 0.05:
        keyword = kw.capitalize()
    elif r < 0.08:
        keyword = "'%s'" % kw
    elif r < 0.10:
        keyword = '"%s"' % kw
    indent = rng.choice([''] * 8 + [' ', '  ', '\t'])
    if kw == 'nodes:':
        toks = [rng.choice(NODE_TOKENS) for _ in range(rng.randint(0, 4))]
        value = ''
        for t in toks:
            value += rng.choice(SEPS) + t
        value = value.lstrip() if rng.random() < 0.7 else value
    elif kw == 'version:':
        value = ' '.join(rng.choice(KEYS) for _ in range(rng.randint(0, 2)))
        if rng.random() < 0.2:
            value += ' ! was ' + rng.choice(KEYS)
    elif kw == 'memory:':
        value = rng.choice(MEMORY)
    else:
        value = rng.choice(YN)
    line = indent + keyword + space + value
    if rng.random() < 0.05:
        line += ' ' * rng.randint(60, 110) + rng.choice(['7', '10', 'Y'])
    return [line] if rng.random() > 0.07 else [indent + keyword, value]


def rand_cfg(rng):
    mild = rng.random() < 0.6
    kws = ['nodes:', 'version:', 'memory:', 'infmak:', 'restart:', 'cleand:']
    lines = ['            *** RUNJOB v2.08 Input File ***', '']
    body = []
    for kw in kws:
        if rng.random() < 0.97:
            body.append(rand_line(rng, kw, mild))
        if rng.random() < 0.08:
            body.append(rand_line(rng, kw, mild))
    if rng.random() < 0.2:
        rng.shuffle(body)
    for chunk in body:
        if rng.random() < 0.3:
            lines.append(rng.choice(FILLER))
        lines.extend(chunk)
    eol = '\r\n' if rng.random() < 0.1 else '\n'
    text = eol.join(lines)
    if rng.random() < 0.9:
        text += eol
    return text


def main():
    n = int(sys.argv[1]) if len(sys.argv) > 1 else 2000
    seed = int(sys.argv[2]) if len(sys.argv) > 2 else 1
    rng = random.Random(seed)
    reg = registry.load(os.path.join(REPO, 'site', 'versions.ini'))
    work = legacy_ref.make_workspace()
    stats = {}
    mismatches = 0
    try:
        ref = legacy_ref.Reference(legacy_ref.compile_reference(work))
        for i in range(n):
            text = rand_cfg(rng)
            mine = legacy_outcome(text, reg)
            stats[mine[0]] = stats.get(mine[0], 0) + 1
            if mine[0] == 'UNDEFINED':
                continue
            theirs = ref.run(text.encode('latin-1'))
            same = theirs.kind == mine[0] and (
                mine[0] == 'CRASH' or theirs.detail == mine[1])
            if not same:
                mismatches += 1
                print('MISMATCH #%d (case %d)' % (mismatches, i))
                print('  cfg:   %r' % text)
                print('  spark: %r' % (mine,))
                print('  v2.08: %s %r' % (theirs.kind, theirs.detail))
                if mismatches >= 10:
                    break
    finally:
        shutil.rmtree(work, ignore_errors=True)
        shutil.rmtree(os.path.dirname(legacy_ref.GOLDEN_RUN_DIR), ignore_errors=True)
    print('cases: %d  outcomes: %s  mismatches: %d' % (n, stats, mismatches))
    return 1 if mismatches else 0


if __name__ == '__main__':
    sys.exit(main())
