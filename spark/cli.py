# -*- coding: utf-8 -*-
"""Command-line entry point."""
from __future__ import absolute_import, division, print_function, unicode_literals

import argparse
import os
import sys

from . import (__version__, cfg, command, control, defaults, follow, launch, legacy_run, registry,
               sitecfg, supervisor)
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


def _run_dir(arg):
    return os.path.realpath(arg) if arg else legacy_run.physical_cwd()


def cmd_run(args):
    cwd = legacy_run.physical_cwd()
    if args.compat:
        if not (args.yes or args.dry_run):
            raise SparkError('--compat has no config form (rj has none)',
                             hint='Use "spark run --compat -y" to run exactly like rj, or '
                                  '"spark run" for the form.')
        if args.detach:
            raise SparkError('--detach cannot be combined with --compat '
                             '(compat mode runs in the foreground, like rj)')
        return legacy_run.run_compat(dry_run=args.dry_run, busy_wait=args.busy_wait)
    if args.yes or args.dry_run:
        return launch.start(cwd, dry_run=args.dry_run, detach=args.detach,
                            attach=_attach_fn(args.plain))
    from .tui import app, form
    if not app.available():
        raise SparkError('the config form needs a terminal',
                         hint='Use "spark run -y" to launch with runjob.cfg as is.')
    return form.open_form(cwd, detach=args.detach, attach=_attach_fn(args.plain))


def _attach_fn(plain):
    """The job view on a terminal, plain `tail -f`-style output otherwise."""
    from .tui import app
    if not plain and app.available():
        return lambda run_dir, out, from_start: app.run(run_dir, out=out)
    return lambda run_dir, out, from_start: follow.follow(run_dir, out=out,
                                                          from_start=from_start)


def cmd_attach(args):
    return _attach_fn(args.plain)(_run_dir(args.dir), sys.stdout, False)


def cmd_stop(args):
    return control.stop(_run_dir(args.dir), assume_yes=args.yes)


def cmd_kill(args):
    return control.kill(_run_dir(args.dir), assume_yes=args.yes)


def cmd_ls(args):
    return control.ls()


def cmd_supervise(args):
    supervisor.daemon_main(args.dir)
    return 0


def cmd_check(args):
    """Show how runjob v2.08 and spark's strict parser read a cfg file."""
    out = sys.stdout
    path = os.path.abspath(args.cfg)
    reg = registry.load()
    if not os.path.exists(path) and os.path.basename(path) == 'runjob.cfg':
        default, _ = defaults.default_cfg()
        out.write('no runjob.cfg here; spark run would copy the default from %s\n'
                  % default)
        path = default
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
    p.add_argument('-y', '--yes', action='store_true',
                   help='use runjob.cfg as is, without the config form')
    p.add_argument('-d', '--detach', action='store_true',
                   help='return right after starting (default: open the job view)')
    p.add_argument('--plain', action='store_true',
                   help='follow the output as plain text instead of the job view')
    p.add_argument('-n', '--dry-run', action='store_true',
                   help='show the command, node status and cleanup list; change nothing')
    p.add_argument('--compat', action='store_true',
                   help='behave exactly like runjob v2.08 (foreground, no supervisor)')
    p.add_argument('--busy-wait', type=int, default=sitecfg.BUSY_RETRY_SECONDS,
                   metavar='SECONDS', help='--compat: seconds between busy-node checks')
    p.set_defaults(func=cmd_run)

    p = sub.add_parser('attach', help='open the job view (q quits; the job keeps running)')
    p.add_argument('dir', nargs='?', help='run directory (default: current)')
    p.add_argument('--plain', action='store_true',
                   help='follow the output as plain text (Ctrl-C detaches)')
    p.set_defaults(func=cmd_attach)

    p = sub.add_parser('stop', help='graceful stop (sw1. to d3kil)')
    p.add_argument('dir', nargs='?', help='run directory (default: current)')
    p.add_argument('-y', '--yes', action='store_true', help='do not ask for confirmation')
    p.set_defaults(func=cmd_stop)

    p = sub.add_parser('kill', help='force kill (mpirun process group), then license cleanup')
    p.add_argument('dir', nargs='?', help='run directory (default: current)')
    p.add_argument('-y', '--yes', action='store_true', help='do not ask for confirmation')
    p.set_defaults(func=cmd_kill)

    p = sub.add_parser('ls', help='list your spark jobs')
    p.set_defaults(func=cmd_ls)

    p = sub.add_parser('_supervise')
    p.add_argument('dir')
    p.set_defaults(func=cmd_supervise)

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
