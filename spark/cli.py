# -*- coding: utf-8 -*-
"""Command-line entry point."""
from __future__ import absolute_import, division, print_function, unicode_literals

import argparse
import os
import sys

from . import __version__, cfg, command, legacy_run, registry, sitecfg
from .errors import ConfigError, SparkError


def _err(msg, hint=None):
    sys.stderr.write('spark: error: %s\n' % msg)
    if hint:
        for line in hint.splitlines():
            sys.stderr.write('       %s\n' % line)
    sys.stderr.flush()


def _fmt(field, value):
    if value is None:
        return '-'
    if field == 'nodes':
        return ','.join(sitecfg.hostname(n) for n in value)
    if field in cfg.FLAG_FIELDS:
        return 'Y' if value else 'N'
    if field == 'memory':
        return '%d Mwords' % value
    return '%s' % value


def cmd_run(args):
    if not args.compat:
        raise SparkError('only "spark run --compat -y" is available in this version',
                         hint='Detached runs with the TUI arrive in the next phase.')
    if not args.yes:
        raise SparkError('the pre-launch config form is not available yet',
                         hint='Use "spark run --compat -y" to launch with runjob.cfg as is.')
    return legacy_run.run_compat(dry_run=args.dry_run, busy_wait=args.busy_wait)


def cmd_check(args):
    """Show how runjob v2.08 and spark's strict parser read a cfg file."""
    out = sys.stdout
    path = os.path.abspath(args.cfg)
    reg = registry.load()
    out.write('file: %s\n\n' % path)

    legacy, legacy_err = None, None
    try:
        legacy = cfg.load_legacy(path)
    except ConfigError as exc:
        legacy_err = exc
    strict, prov, strict_err = None, {}, None
    try:
        strict, prov = cfg.load_layered(path, reg)
    except ConfigError as exc:
        strict_err = exc

    out.write('%-9s %-26s %s\n' % ('', 'rj (runjob v2.08) reads', 'spark reads'))
    differ = False
    for field in cfg.FIELDS:
        lv = getattr(legacy, field) if legacy else None
        sv = getattr(strict, field) if strict else None
        mark = ' '
        if legacy and strict and lv != sv:
            mark, differ = '*', True
        src = ''
        if strict and prov.get(field) != path:
            src = '   (from %s)' % prov.get(field)
        out.write('%s %-8s %-26s %s%s\n' % (mark, field, _fmt(field, lv),
                                            _fmt(field, sv), src))
    out.write('\n')
    if legacy_err:
        out.write('rj:    %s\n' % legacy_err.message)
        if legacy_err.hint:
            out.write('       %s\n' % legacy_err.hint)
    if strict_err:
        out.write('spark: %s\n' % strict_err.message)
        if strict_err.hint:
            out.write('       %s\n' % strict_err.hint)
    if differ:
        out.write('* rj and spark read this file differently.\n')
    if legacy and not legacy_err:
        try:
            line = command.build_legacy_line(legacy, reg.get(legacy.version),
                                             legacy_run.physical_cwd())
            out.write('\nrj / spark --compat command (run from this directory):\n  %s\n'
                      % line)
        except SparkError as exc:
            out.write('\ncommand: %s\n' % exc.message)
    ok = legacy and strict and not differ
    return 0 if ok else 1


def cmd_versions(args):
    reg = registry.load()
    sys.stdout.write('registry: %s\n\n' % reg.source)
    for v in reg:
        seen = '' if os.path.exists(v.path) else '   [not on this host]'
        sys.stdout.write('%-8s %-44s%s\n' % (v.key, v.label, seen))
        if args.verbose:
            sys.stdout.write('         %s %s\n' % (v.path, ' '.join(v.args)))
    return 0


def build_parser():
    parser = argparse.ArgumentParser(
        prog='spark', description='MPP LS-DYNA job runner (runjob v2.08 compatible).')
    parser.add_argument('--version', action='version', version='spark %s' % __version__)
    sub = parser.add_subparsers(dest='command', metavar='COMMAND')

    p = sub.add_parser('run', help='launch dyn.k in the current directory')
    p.add_argument('--compat', action='store_true',
                   help='behave exactly like runjob v2.08 (foreground, no TUI)')
    p.add_argument('-y', '--yes', action='store_true',
                   help='use runjob.cfg as is, without the config form')
    p.add_argument('-n', '--dry-run', action='store_true',
                   help='show the command, node status and cleanup list; change nothing')
    p.add_argument('--busy-wait', type=int, default=sitecfg.BUSY_RETRY_SECONDS,
                   metavar='SECONDS', help='seconds between busy-node checks (default 30)')
    p.set_defaults(func=cmd_run)

    p = sub.add_parser('check', help='show how rj and spark read runjob.cfg')
    p.add_argument('cfg', nargs='?', default='runjob.cfg')
    p.set_defaults(func=cmd_check)

    p = sub.add_parser('versions', help='list the LS-DYNA versions in the registry')
    p.add_argument('-v', '--verbose', action='store_true', help='show binary paths')
    p.set_defaults(func=cmd_versions)
    return parser


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    if not getattr(args, 'func', None):
        parser.print_help()
        return 2
    try:
        return args.func(args)
    except SparkError as exc:
        _err(exc.message, exc.hint)
        return exc.exit_code
    except KeyboardInterrupt:
        sys.stderr.write('\nspark: cancelled\n')
        return 130
