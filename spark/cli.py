# -*- coding: utf-8 -*-
"""Command-line entry point."""
from __future__ import absolute_import, division, print_function, unicode_literals

import argparse
import os
import sys

from . import (__version__, cfg, command, control, defaults, follow, launch, legacy_run, qcontrol,
               registry, runlist, sitecfg, supervisor)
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


DEFAULT_RUNLIST = 'runlist.dat'


def cmd_rl(args):
    if args.runlist == DEFAULT_RUNLIST and not os.path.exists(DEFAULT_RUNLIST):
        raise SparkError('no %s in %s' % (DEFAULT_RUNLIST, os.getcwd()),
                         hint='Run spark rl where runlist.dat is, or name the file: '
                              'spark rl FILE')
    if args.resume:
        if args.restart or args.infmak or args.paused:
            raise SparkError('--resume keeps the queue\'s own flags; change them with '
                             '"spark queue flags" once it runs')
        return runlist.resume(args.runlist, assume_yes=args.yes, dry_run=args.dry_run,
                              detach=args.detach, cfg_path=args.cfg,
                              delete_results=args.delete_results, view=_queue_view_fn())
    return runlist.start(args.runlist, assume_yes=args.yes, dry_run=args.dry_run,
                         detach=args.detach, cfg_path=args.cfg, restart_spec=args.restart,
                         infmak_spec=args.infmak, paused=args.paused,
                         delete_results=args.delete_results, view=_queue_view_fn(),
                         form=_queue_form_fn())


def _queue_form_fn():
    """The queue form on a terminal, else None (spark rl then asks y/N)."""
    from .tui import app
    if not app.available():
        return None
    from .tui import qform
    return qform.start_form


def _queue_view_fn(plain=False):
    """The queue view on a terminal, else None (callers print the status)."""
    from .tui import app
    if plain or not app.available():
        return None
    from .tui import qapp
    return lambda qdir: qapp.run(qdir)


def cmd_runqueue(args):
    from . import qrunner
    qrunner.daemon_main(args.dir)
    return 0


def _flag(on, off):
    return True if on else (False if off else None)


def cmd_queue(args):
    qdir = qcontrol.find_queue(args.list)
    action = args.action or 'view'
    if action == 'view':
        view = _queue_view_fn(getattr(args, 'plain', False))
        return view(qdir) if view else qcontrol.status(qdir)
    if action == 'status':
        return qcontrol.status(qdir)
    if action in ('pause', 'resume', 'end'):
        return qcontrol.request(qdir, action)
    if action == 'halt':
        return qcontrol.halt(qdir, assume_yes=args.yes, kill=args.kill)
    if action == 'export':
        return qcontrol.export(qdir, args.file)
    if action == 'add':
        return qcontrol.request(qdir, 'add', path=os.path.abspath(args.dir), at=args.at,
                                restart=args.restart, infmak=args.infmak)
    if action == 'rm':
        return qcontrol.request(qdir, 'rm', entry=_entry_ref(args.entry))
    if action == 'mv':
        return qcontrol.request(qdir, 'mv', entry=_entry_ref(args.entry), to=args.to)
    if action == 'flags':
        return qcontrol.request(qdir, 'flags', entry=_entry_ref(args.entry),
                                restart=_flag(args.restart, args.no_restart),
                                infmak=_flag(args.infmak, args.no_infmak))
    if action == 'nodes':
        if bool(args.nodes) == bool(args.default):
            raise SparkError('give --nodes LIST, or --default for the queue\'s nodes')
        return qcontrol.request(qdir, 'nodes', entry=_entry_ref(args.entry),
                                nodes=[] if args.default else _nodes(args.nodes))
    if action == 'retry':
        return qcontrol.request(qdir, 'retry')
    if action == 'settings':
        data = {}
        if args.cfg:
            data = runlist.settings_from_cfg(os.path.abspath(args.cfg), registry.load())
        if args.nodes:
            data['nodes'] = _nodes(args.nodes)
        if args.dyna_version:
            data['version'] = args.dyna_version
        if args.memory is not None:
            data['memory'] = args.memory
        clean = _flag(args.clean, args.no_clean)
        if clean is not None:
            data['cleand'] = clean
        if not data:
            raise SparkError('nothing to change',
                             hint='Give --nodes, --version, --memory, --clean/--no-clean '
                                  'or --cfg FILE.')
        return qcontrol.request(qdir, 'settings', **data)
    raise SparkError('unknown queue action %s' % action)


def _entry_ref(text):
    """A number stays a number; a path is made absolute here, since the
    runner resolves relative paths against the runlist's directory."""
    return text if text.isdigit() else os.path.realpath(text)


def _nodes(text):
    nodes = []
    for item in text.replace(',', ' ').split():
        item = item.lower().lstrip('n')
        if not item.isdigit():
            raise SparkError('bad node %s (use e.g. 5,6 or n005,n006)' % item)
        nodes.append(int(item))
    return sorted(set(nodes))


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

    p = sub.add_parser('rl', help='run a runlist: one run directory per line, one after '
                                  'another (like rl)')
    p.add_argument('runlist', nargs='?', default=DEFAULT_RUNLIST,
                   help='the runlist file (default: %s here, like rl)' % DEFAULT_RUNLIST)
    p.add_argument('-y', '--yes', action='store_true', help='do not ask before starting')
    p.add_argument('-n', '--dry-run', action='store_true',
                   help='validate every run and show what would happen; change nothing')
    p.add_argument('-d', '--detach', action='store_true', help='return right after starting')
    p.add_argument('--cfg', metavar='FILE',
                   help='take the queue settings (nodes, version, memory, clean) from this '
                        'runjob.cfg (default: the last queue from this runlist, else the '
                        'default runjob.cfg)')
    p.add_argument('--restart', metavar='LIST',
                   help='runs to restart from d3dump01: numbers or paths, comma-separated')
    p.add_argument('--infmak', metavar='LIST', help='runs that use infmak (as --restart)')
    p.add_argument('--paused', action='store_true',
                   help='start the queue paused ("spark queue resume" starts the first run)')
    p.add_argument('--delete-results', action='store_true',
                   help='confirm that the cleanup may delete existing d3plot results')
    p.add_argument('--resume', action='store_true',
                   help='continue the queue from this runlist (after it ended, failed, or '
                        'its runner was lost)')
    p.set_defaults(func=cmd_rl)

    p = sub.add_parser('queue', help='show or change a runlist queue')
    p.add_argument('-l', '--list', metavar='RUNLIST',
                   help='the runlist file (default: the queue here, or the one this run '
                        'directory belongs to)')
    qsub = p.add_subparsers(dest='action', metavar='ACTION')
    q = qsub.add_parser('view', help='the queue view (default; q closes it, the queue '
                                     'keeps going)')
    q.add_argument('--plain', action='store_true', help='print the status instead')
    qsub.add_parser('status', help='the queue, run by run, as plain text')
    qsub.add_parser('pause', help='start no more runs (those going run to their end)')
    qsub.add_parser('resume', help='resume a paused queue')
    q = qsub.add_parser('halt', help='stop the running jobs (sw1.) and pause the queue')
    q.add_argument('-y', '--yes', action='store_true', help='do not ask for confirmation')
    q.add_argument('--kill', action='store_true',
                   help='force kill the running jobs instead (no restart dump)')
    qsub.add_parser('end', help='end a paused queue (the runs left stay pending)')
    q = qsub.add_parser('add', help='add a run directory')
    q.add_argument('dir')
    q.add_argument('--at', type=int, metavar='N', help='position (default: last)')
    q.add_argument('--restart', action='store_true', help='restart from d3dump01')
    q.add_argument('--infmak', action='store_true', help='use infmak')
    q = qsub.add_parser('rm', help='remove a run that has not started')
    q.add_argument('entry', help='number or path')
    q = qsub.add_parser('mv', help='move a run that has not started')
    q.add_argument('entry', help='number or path')
    q.add_argument('--to', type=int, required=True, metavar='N', help='new position')
    q = qsub.add_parser('flags', help='restart/infmak of a run that has not started')
    q.add_argument('entry', help='number or path')
    q.add_argument('--restart', action='store_true')
    q.add_argument('--no-restart', action='store_true')
    q.add_argument('--infmak', action='store_true')
    q.add_argument('--no-infmak', action='store_true')
    q = qsub.add_parser('nodes', help='run a run that has not started on nodes of its own '
                                      '(it goes alongside the others once they are free)')
    q.add_argument('entry', help='number or path')
    q.add_argument('--nodes', metavar='LIST', help='e.g. 9,10 or n009,n010')
    q.add_argument('--default', action='store_true', help="back to the queue's nodes")
    qsub.add_parser('retry', help='runs failed or skipped on an unreachable node: back '
                                  'in the queue (once the node is back)')
    q = qsub.add_parser('settings', help='change the settings for the runs not started yet')
    q.add_argument('--nodes', metavar='LIST', help='e.g. 5,6 or n005,n006')
    q.add_argument('--version', dest='dyna_version', metavar='KEY', help='LS-DYNA version key')
    q.add_argument('--memory', type=int, metavar='MWORDS')
    q.add_argument('--clean', action='store_true')
    q.add_argument('--no-clean', action='store_true')
    q.add_argument('--cfg', metavar='FILE', help='take all four from this runjob.cfg')
    q = qsub.add_parser('export', help='write the runs not finished yet as a plain runlist')
    q.add_argument('file', nargs='?', help='output file (default: standard output)')
    p.set_defaults(func=cmd_queue)

    p = sub.add_parser('_runqueue')
    p.add_argument('dir')
    p.set_defaults(func=cmd_runqueue)

    p = sub.add_parser('check', help='show how rj and spark read runjob.cfg')
    p.add_argument('cfg', nargs='?', default='runjob.cfg')
    p.set_defaults(func=cmd_check)

    p = sub.add_parser('versions', help='list the LS-DYNA versions in the registry')
    p.add_argument('-v', '--verbose', action='store_true', help='show binary paths')
    p.set_defaults(func=cmd_versions)
    return parser


def _default_queue_action(argv):
    """`spark queue [-l RUNLIST]` means `spark queue ... view` (Python 2's
    argparse has no optional subcommands)."""
    if 'queue' not in argv or argv[0] != 'queue':
        return argv
    rest, i = argv[1:], 0
    while i < len(rest):
        if rest[i] in ('-l', '--list'):
            i += 2
        elif rest[i].startswith('-'):
            if rest[i] in ('-h', '--help'):
                return argv
            i += 1
        else:
            return argv
    return argv + ['view']


def main(argv=None):
    parser = build_parser()
    argv = _default_queue_action(list(sys.argv[1:] if argv is None else argv))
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
