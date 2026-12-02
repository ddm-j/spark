# -*- coding: utf-8 -*-
"""runjob.cfg edge cases (KICKOFF.md section 3.4 and more).

Each case is run through the real runjob v2.08 binary by
tests/tools/make_golden.py, and the outcome is stored in
tests/golden/quirks_expected.txt.  tests/test_golden.py checks that spark's
legacy parser + command builder reproduce every outcome.

Cases whose name starts with "ub_" leave a runjob variable uninitialized, so
the Fortran behaviour is undefined; spark must refuse them with an error.
"""
from __future__ import absolute_import, division, print_function, unicode_literals

import io
import os

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)

HEADER = '            *** RUNJOB v2.08 Input File ***'

DEFAULT_LINES = [
    HEADER,
    '',
    '! test case',
    'nodes: 5 6',
    'version: 1420s',
    'memory: 500',
    'infmak: N',
    'restart: N',
    'cleand: Y',
]


def make(replace=None, drop=(), before=(), after=(), eol='\n', final_eol=True):
    """Build a cfg from DEFAULT_LINES.

    replace: {keyword-prefix: new line or list of lines}
    drop:    keyword prefixes whose line is removed
    before/after: extra lines inserted after the header / at the end
    """
    replace = replace or {}
    lines = [DEFAULT_LINES[0]] + list(before) + list(DEFAULT_LINES[1:])
    out = []
    for line in lines:
        key = line.split(' ')[0] if line else ''
        if key in drop:
            continue
        if key in replace:
            new = replace[key]
            out.extend(new if isinstance(new, list) else [new])
        else:
            out.append(line)
    out.extend(after)
    text = eol.join(out)
    if final_eol:
        text += eol
    return text


def _example():
    with io.open(os.path.join(REPO, 'legacy', 'runjob.cfg'), encoding='latin-1',
                 newline='') as fh:
        return fh.read()


def cases():
    """Return a list of (name, cfg_text)."""
    c = []
    add = lambda name, text: c.append((name, text))

    add('example', _example())
    add('default', make())
    add('example_crlf', _example().replace('\n', '\r\n'))
    add('default_crlf', make(eol='\r\n'))
    add('no_final_newline', make(final_eol=False))

    # --- keywords -------------------------------------------------------
    add('kw_uppercase_ignored', make(before=['Version: 1410s']))
    add('kw_uppercase_only', make(replace={'version:': 'Version: 1420s'},
                                  after=['version: 1410s']))
    add('kw_no_space_ignored', make(replace={'nodes:': ['nodes: 7', 'nodes:5 6']}))
    add('kw_quoted', make(replace={'nodes:': "'nodes:' 5 6"}))
    add('kw_after_comment_ignored', make(after=['! nodes: 9 10']))
    add('kw_duplicate_last_wins', make(after=['version: 1410s', 'nodes: 8']))
    add('kw_tab_separator', make(replace={'version:': 'version:\t1502d'}))

    # --- indentation / column 1 ------------------------------------------
    add('indent_nodes_ok', make(replace={'nodes:': '   nodes: 5 6'}))
    add('indent_version_ok', make(replace={'version:': '  version: 1410d'}))
    add('indent_memory_crash', make(replace={'memory:': '  memory: 500'}))
    add('indent_infmak_garbage', make(replace={'infmak:': '  infmak: Y'}))
    add('indent_cleand_y_token', make(replace={'cleand:': ' cleand: N  yes'}))
    add('indent_restart_garbage', make(replace={'restart:': ' restart: Y'}))

    # --- memory ------------------------------------------------------------
    add('memory_suffix_crash', make(replace={'memory:': 'memory: 2000M'}))
    add('memory_float_crash', make(replace={'memory:': 'memory: 500.0'}))
    add('memory_overflow_crash', make(replace={'memory:': 'memory: 99999999999'}))
    add('memory_negative', make(replace={'memory:': 'memory: -5'}))
    add('memory_plus', make(replace={'memory:': 'memory: +750'}))
    add('memory_comma', make(replace={'memory:': 'memory: 500,600'}))
    add('memory_repeat', make(replace={'memory:': 'memory: 2*600'}))
    add('memory_comment', make(replace={'memory:': 'memory: 1200 ! megawords'}))
    add('memory_next_line', make(replace={'memory:': ['memory:', '', '   750']}))
    add('memory_eof_crash', make(drop=['memory:'], after=['memory:']))
    add('memory_large', make(replace={'memory:': 'memory: 2000000000'}))
    add('ub_memory_missing', make(drop=['memory:']))
    add('ub_memory_null', make(replace={'memory:': 'memory: , 500'}))

    # --- nodes -----------------------------------------------------------
    add('nodes_comma_zero', make(replace={'nodes:': 'nodes: 5,6'}))
    add('nodes_comment_12', make(replace={'nodes:': 'nodes: 5 ! not 12'}))
    add('nodes_single_9', make(replace={'nodes:': 'nodes: 9'}))
    add('nodes_single_12', make(replace={'nodes:': 'nodes: 12'}))
    add('nodes_three', make(replace={'nodes:': 'nodes: 5 6 7'}))
    add('nodes_four', make(replace={'nodes:': 'nodes: 5 6 7 8'}))
    add('nodes_all', make(replace={'nodes:': 'nodes: 5 6 7 8 9 10 11 12'}))
    add('nodes_unordered', make(replace={'nodes:': 'nodes: 11 7 5'}))
    add('nodes_tabs_zero', make(replace={'nodes:': 'nodes:\t5\t6'}))
    add('nodes_n005_names', make(replace={'nodes:': 'nodes: n005 n006'}))
    add('nodes_1112_concat', make(replace={'nodes:': 'nodes: 1112'}))
    add('nodes_year_in_comment', make(replace={'nodes:': 'nodes: 6 ! since 2010'}))
    add('nodes_beyond_col100', make(replace={'nodes:': 'nodes: 5' + ' ' * 100 + '7 '}))
    add('nodes_none_zero', make(replace={'nodes:': 'nodes:'},
                                after=[]))
    add('nodes_comma_line_after', make(replace={'nodes:': ['nodes: 5', ', 7']}))
    add('nodes_out_of_range', make(replace={'nodes:': 'nodes: 4 13'}))
    add('ub_nodes_missing', make(drop=['nodes:']))

    # --- version ---------------------------------------------------------
    add('version_comment_last_wins', make(replace={'version:': 'version: 1410s ! was 1420s'}))
    add('version_comment_first_loses', make(replace={'version:': 'version: 1420s ! was 1410s'}))
    add('version_1610su', make(replace={'version:': 'version: 1610su'}))
    add('version_1010su', make(replace={'version:': 'version: 1010su'}))
    add('version_1020s', make(replace={'version:': 'version: 1020s'}))
    add('version_1020d', make(replace={'version:': 'version: 1020d'}))
    add('version_1200d_rejected', make(replace={'version:': 'version: 1200d'}))
    add('version_1300d_rejected', make(replace={'version:': 'version: 1300d'}))
    add('version_upper_rejected', make(replace={'version:': 'version: 1420S'}))
    add('version_dotted_rejected', make(replace={'version:': 'version: 14.2.0'}))
    add('version_two_keys', make(replace={'version:': 'version: 1610d 910s'}))
    add('version_then_slash', make(replace={'version:': ['version: 1420s', '/ trailing']}))
    add('ub_version_missing', make(drop=['version:']))

    # --- Y/N fields --------------------------------------------------------
    add('yn_words', make(replace={'infmak:': 'infmak: yes', 'restart:': 'restart: No',
                                  'cleand:': 'cleand: nope'}))
    add('yn_maybe_is_yes', make(replace={'cleand:': 'cleand: maybe'}))
    add('yn_lowercase', make(replace={'infmak:': 'infmak: y'}))
    add('yn_restart_y', make(replace={'restart:': 'restart: Y'}))
    add('yn_infmak_restart', make(replace={'infmak:': 'infmak: Y', 'restart:': 'restart: Y'}))
    add('yn_value_next_line', make(replace={'infmak:': ['infmak:', 'Y']}))
    add('yn_value_eats_next', make(replace={'infmak:': ['infmak:', 'restart: Y']}))
    add('ub_yn_no_space', make(replace={'cleand:': 'cleand:Y'}))
    add('yn_quoted', make(replace={'restart:': "restart: 'N Y'"}))
    add('yn_comment_has_y', make(replace={'restart:': 'restart: N ! Yes later'}))
    add('ub_yn_missing', make(drop=['infmak:', 'restart:', 'cleand:']))

    # --- other -----------------------------------------------------------
    add('blank_lines_everywhere', make(eol='\n\n'))
    add('leading_comma_line', make(before=[', stray']))
    # gfortran list-directed details found by tests/tools/fuzz_compat.py
    add('eol_then_comma_is_separator', make(replace={'memory:': ['memory:', ', 800']}))
    add('eol_then_slash_keeps_value', make(replace={'memory:': ['memory: 300', 'memory:', '/ 900']}))
    add('quote_then_char_ends_parse', make(after=["'memory:'500", 'memory: 999']))
    add('quote_string_spans_lines', make(replace={'restart:': ["restart: 'N", "Y'"]}))
    add('quote_string_runs_to_eof', make(after=["'", 'memory:', '']))
    add('ub_semicolon_value', make(replace={'memory:': 'memory: 500;600'}))
    add('ub_only_comments', '! nothing here\n')
    add('ub_empty_file', '')
    return c


# kill_by_pid first-line variants (value of SPARK_STUB_KILL_LINE; "none" = no file)
KILL_CASES = (
    ('standard', 'ssh -x n005 kill -9 12345'),
    # real format (R14.2 MPP, Intel MPI, 2 nodes x 32 ranks), captured on the cluster
    ('real_r14_two_nodes', "ssh -x n005 'kill -9 81492 81493 81494 81495 81496 81497 81498 81499 81500 81501 81502 81503 81504 81505 81506 81507 81508 81509 81510 81511 81512 81513 81514 81515 81516 81517 81518 81519 81520 81521 81522 81523'\nssh -x n006 'kill -9 240252 240253 240254 240255 240256 240257 240258 240259 240260 240261 240262 240263 240264 240265 240266 240267 240268 240269 240270 240271 240272 240273 240274 240275 240276 240277 240278 240279 240280 240281 240282 240283'\n"),
    ('real_r14_six_digit_pid', "ssh -x n006 'kill -9 240252 240253 240254 240255 240256 240257 240258 240259 240260 240261 240262 240263 240264 240265 240266 240267 240268 240269 240270 240271 240272 240273 240274 240275 240276 240277 240278 240279 240280 240281 240282 240283'\n"),
    ('node12', 'ssh -x n012 kill -9 7'),
    ('two_lines', 'ssh -x n006 kill -9 111\nssh -x n007 kill -9 222'),
    ('extra_spaces', 'ssh -x n005 kill -9    12345'),
    ('no_x_flag', 'ssh n005 kill -9 12345'),
    ('pid_on_next_line', 'ssh -x n005 kill -9\n4242'),
    ('pid_missing', 'ssh -x n005 kill -9'),
    ('pid_not_number', 'ssh -x n005 kill -9 abc'),
    ('short_line', 'kill'),
    ('empty_line', ''),
    ('no_file', 'none'),
)
