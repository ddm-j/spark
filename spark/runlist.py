# -*- coding: utf-8 -*-
"""`spark rl`: run a runlist (docs/RUNLIST.md).

A runlist file has one run directory per line, like the old `rl` reads it.
spark validates every entry, then hands the list to a detached queue runner
(qrunner.py) that runs the entries one after another, each exactly as
`spark run -y` would, with one set of queue settings (nodes, version,
memory, clean) for all of them and restart/infmak per entry.
"""
from __future__ import absolute_import, division, print_function, unicode_literals

import io
import os
import re
import shutil
import sys
import time

from . import (cfg, cfgwrite, cleanup, cluster, command, defaults, jobstate, preflight, qstate,
               registry, sitecfg)
from ._compat import show
from .errors import ConfigError, SparkError

HANDSHAKE_TIMEOUT = 20.0
RESULTS_RE = re.compile(r'\Ad3plot(\d+)?\Z')


def _say(out, msg=''):
    out.write(msg + '\n')
    out.flush()


# ---------------------------------------------------------------------------
# the runlist file
# ---------------------------------------------------------------------------

def read_runlist(runlist):
    """Run directories in file order.  Absolute paths as rl reads them;
    relative ones are relative to the runlist's own directory.  Blank lines
    are ignored; duplicates are refused."""
    runlist = os.path.abspath(runlist)
    try:
        with io.open(runlist, encoding='latin-1') as fh:
            lines = fh.read().splitlines()
    except (IOError, OSError) as exc:
        raise SparkError('cannot read the runlist %s: %s' % (runlist, exc.strerror or exc))
    base = os.path.dirname(runlist)
    paths, seen, dups = [], {}, []
    for no, line in enumerate(lines, 1):
        text = line.strip()
        if not text:
            continue
        full = resolve_path(text, base)
        if full in seen:
            dups.append('line %d repeats line %d (%s)' % (no, seen[full], full))
            continue
        seen[full] = no
        paths.append(full)
    if dups:
        raise SparkError('the runlist %s lists a directory more than once: %s'
                         % (runlist, '; '.join(dups)),
                         hint='Each directory can be in a runlist once.')
    if not paths:
        raise SparkError('the runlist %s has no directories in it' % runlist)
    return paths


def resolve_path(text, base):
    """Absolute, physical path (like `pwd -P`, which the command line uses)."""
    text = os.path.expanduser(text)
    if not os.path.isabs(text):
        text = os.path.join(base, text)
    return os.path.realpath(text)


# ---------------------------------------------------------------------------
# queue settings
# ---------------------------------------------------------------------------

def settings_from_cfg(path, reg):
    """Queue settings from a runjob.cfg (keys it lacks from the default)."""
    if not os.path.isfile(path):
        raise SparkError('no such file: %s' % path)
    conf, _ = cfg.load_layered(path, reg)
    return dict((f, getattr(conf, f)) for f in qstate.SETTING_FIELDS)


def default_settings(qdir, reg):
    """(settings, where from): the last queue from this runlist, else the
    default runjob.cfg."""
    last = qstate.read_queue(qdir) or _latest_history(qdir)
    if last and last.get('settings'):
        s = last['settings']
        if all(f in s for f in qstate.SETTING_FIELDS) and s['version'] in reg:
            return dict(s), 'the last queue from this runlist (%s)' % last.get('queue_id')
    path, _ = defaults.check_default(reg)
    return settings_from_cfg(path, reg), 'the default runjob.cfg %s' % path


def _latest_history(qdir):
    hdir = qstate.path(qdir, 'history')
    try:
        names = sorted(n for n in os.listdir(hdir) if n.endswith('.json'))
    except OSError:
        return None
    return jobstate.read_json(os.path.join(hdir, names[-1])) if names else None


def check_settings(settings, reg):
    """Raise SparkError if the settings themselves are unusable."""
    nodes = settings.get('nodes') or []
    if not nodes:
        raise SparkError('the queue settings have no nodes')
    bad = [n for n in nodes if n not in sitecfg.NODES]
    if bad:
        raise SparkError('node%s %s not on this cluster (%s)'
                         % ('s' if len(bad) > 1 else '', ', '.join('%d' % n for n in bad),
                            ', '.join(sitecfg.hostname(n) for n in sitecfg.NODES)))
    if settings.get('version') not in reg:
        raise SparkError('unknown LS-DYNA version %s' % show(settings.get('version')),
                         hint='Known versions: %s' % ', '.join(reg.keys()))
    if not isinstance(settings.get('memory'), int) or settings['memory'] <= 0:
        raise SparkError('memory must be a positive number of megawords')


def describe_settings(s):
    return '%s  %s  %d Mwords  %s' % (' '.join(sitecfg.hostname(n) for n in s['nodes']),
                                       s['version'], s['memory'],
                                       'clean' if s['cleand'] else 'no clean')


def run_config(settings, restart=False, infmak=False):
    return cfg.RunConfig(settings['nodes'], settings['version'], settings['memory'],
                         infmak=infmak, restart=restart, cleand=settings['cleand'])


def template_path(reg):
    """The default runjob.cfg, or None if it is unusable (folders without a
    runjob.cfg then get one built from scratch, still in rj's layout)."""
    try:
        return defaults.check_default(reg)[0]
    except ConfigError:
        return None


# ---------------------------------------------------------------------------
# validating one entry
# ---------------------------------------------------------------------------

class EntryCheck(object):
    def __init__(self, run_dir):
        self.run_dir = run_dir
        self.problems = []
        self.cfg_note = ''          # how its runjob.cfg compares to the settings
        self.cfg_state = None       # 'none' / 'same' / 'differs' / 'unreadable'
        self.cfg_differ = []        # setting fields that differ
        self.clean = []             # what cleanup would delete
        self.results = []           # d3plot files among them
        self.has_dump = False
        self.has_infmak = False

    @property
    def ok(self):
        return not self.problems


def check_entry(run_dir, settings, reg, restart=False, infmak=False, template=None,
                qdir=None):
    """Everything `spark run -y` checks, for this entry with these settings,
    plus: no active spark job there, not in another active queue."""
    chk = EntryCheck(run_dir)
    if not os.path.isdir(run_dir):
        chk.problems.append('no such directory')
        return chk
    chk.has_dump = os.path.isfile(os.path.join(run_dir, 'd3dump01'))
    chk.has_infmak = os.path.isfile(os.path.join(run_dir, 'infmak'))
    conf = run_config(settings, restart, infmak)
    try:
        command.check_legacy_path(run_dir)
        preflight.check_run_files(run_dir, conf)
        command.legacy_argv(command.build_legacy_line(conf, reg.get(conf.version), run_dir),
                            max_len=None)
    except SparkError as exc:
        chk.problems.append(_short(exc.message, run_dir))
    state = jobstate.read_state(run_dir)
    if state and state.get('status') in jobstate.ACTIVE:
        chk.problems.append('spark job %s is %s here' % (state.get('job_id'),
                                                         state.get('status')))
    held = qstate.holding_queue(run_dir, exclude=qdir)
    if held:
        chk.problems.append('already in the active runlist %s' % held[1].get('runlist'))

    cfg_path = os.path.join(run_dir, 'runjob.cfg')
    current = None
    if os.path.isfile(cfg_path):
        try:
            current = cfg.read_cfg_text(cfg_path)
        except ConfigError as exc:
            chk.problems.append('runjob.cfg: %s' % exc.message)
    tmpl = cfg.read_cfg_text(template) if template else None
    try:
        cfgwrite.render(conf, current, tmpl)
    except ConfigError as exc:
        chk.problems.append(exc.message)
    chk.cfg_state, chk.cfg_differ, chk.cfg_note = _cfg_compare(cfg_path, current, settings,
                                                                reg)

    if conf.cleand and not conf.restart:
        chk.clean = cleanup.strict_targets(run_dir)
        chk.results = [n for n in chk.clean if RESULTS_RE.match(n)]
    return chk


def _short(message, run_dir):
    """Drop the run directory from a message (the report shows it already)."""
    return message.replace(' in %s ' % run_dir, ' ').replace(' in %s' % run_dir, '')


def _cfg_compare(cfg_path, current, settings, reg):
    """(state, differing fields, note) for a run's runjob.cfg against the
    queue settings."""
    if current is None:
        return 'none', [], 'no runjob.cfg (one is written when it starts)'
    try:
        conf, _ = cfg.load_layered(cfg_path, reg)
    except ConfigError:
        return 'unreadable', [], 'runjob.cfg unreadable by spark (rewritten when it starts)'
    differ = [f for f in qstate.SETTING_FIELDS if getattr(conf, f) != settings[f]]
    if not differ:
        return 'same', [], 'runjob.cfg matches'
    return 'differs', differ, 'runjob.cfg differs: %s' % ', '.join(
        '%s %s' % (f, _fmt(f, getattr(conf, f))) for f in differ)


def _fmt(field, value):
    if field == 'nodes':
        return ','.join('%d' % n for n in value)
    if field == 'cleand':
        return 'Y' if value else 'N'
    return '%s' % value


# ---------------------------------------------------------------------------
# entry selections (--restart 2,5 / paths)
# ---------------------------------------------------------------------------

def select(spec, paths, base):
    """'2,5,case07' -> set of paths (numbers are 1-based positions)."""
    chosen = set()
    if not spec:
        return chosen
    for item in spec.split(','):
        item = item.strip()
        if not item:
            continue
        chosen.add(find_entry(item, paths, base))
    return chosen


def find_entry(item, paths, base):
    if item.isdigit():
        n = int(item)
        if not 1 <= n <= len(paths):
            raise SparkError('there is no entry %d (the queue has %d)' % (n, len(paths)))
        return paths[n - 1]
    full = resolve_path(item, base)
    if full not in paths:
        raise SparkError('%s is not in the queue' % full)
    return full


# ---------------------------------------------------------------------------
# report
# ---------------------------------------------------------------------------

def flag_marks(restart, infmak):
    return '%s %s' % ('R' if restart else '.', 'I' if infmak else '.')


def report(out, entries, checks, own_nodes=None):
    """entries: [(path, restart, infmak)]; own_nodes: per entry, its own
    nodes or None."""
    own_nodes = own_nodes or [None] * len(entries)
    _say(out, '   #  R I  Path')
    for i, ((p, restart, infmak), chk, nodes) in enumerate(zip(entries, checks, own_nodes), 1):
        _say(out, '%4d  %s  %s' % (i, flag_marks(restart, infmak), p))
        for problem in chk.problems:
            _say(out, '            ! %s' % problem)
        notes = ['on its own nodes: %s' % ' '.join(sitecfg.hostname(n) for n in nodes)
                 if nodes else '', chk.cfg_note]
        if restart:
            notes.append('restart: no cleanup')
        elif chk.clean:
            notes.append('cleanup deletes %d file%s%s'
                         % (len(chk.clean), '' if len(chk.clean) == 1 else 's',
                            ', %d d3plot' % len(chk.results) if chk.results else ''))
        _say(out, '            %s' % '; '.join(n for n in notes if n))


def ask(question, out=sys.stdout):
    out.write('%s [y/N] ' % question)
    out.flush()
    return sys.stdin.readline().strip().lower() in ('y', 'yes')


# ---------------------------------------------------------------------------
# start / resume
# ---------------------------------------------------------------------------

def start(runlist, assume_yes=False, dry_run=False, detach=False, cfg_path=None,
          restart_spec=None, infmak_spec=None, paused=False, delete_results=False,
          out=sys.stdout, view=None, form=None):
    """view: called with the queue directory once the queue runs (the queue
    view), unless detach.  form: the queue form (qform.start_form), shown
    instead of the report and questions when not assume_yes."""
    runlist = os.path.abspath(runlist)
    paths = read_runlist(runlist)
    base = os.path.dirname(runlist)
    qdir = qstate.queue_dir(runlist)
    existing = qstate.read_queue(qdir)
    if existing and qstate.is_live(existing):
        raise SparkError('a queue from %s is already %s' % (runlist, qstate.describe(existing)),
                         hint='To start a new queue, end this one first: "spark queue end" '
                              '(or E in the queue view; halt a running job with H first).  '
                              '"spark queue" shows it.')
    reg = registry.load()
    if cfg_path:
        settings = settings_from_cfg(os.path.abspath(cfg_path), reg)
        origin = os.path.abspath(cfg_path)
    else:
        settings, origin = default_settings(qdir, reg)
    check_settings(settings, reg)
    restarts = select(restart_spec, paths, base)
    infmaks = select(infmak_spec, paths, base)
    entries = [(p, p in restarts, p in infmaks) for p in paths]

    quiet = False
    if form is not None and not assume_yes and not dry_run:
        got = form(runlist, reg, settings, entries, origin, template_path(reg), qdir)
        if got is None:
            _say(out, 'spark: not started; nothing was written')
            return 1
        settings, entries = got
        origin = 'the queue form'
        # the form showed the report and asked about busy nodes and results
        assume_yes = delete_results = quiet = True
    _say(out, 'spark: runlist %s, %d run%s' % (runlist, len(entries),
                                               '' if len(entries) == 1 else 's'))
    _say(out, 'spark: queue settings from %s:' % origin)
    _say(out, 'spark:   %s' % describe_settings(settings))
    return _validate_and_go(runlist, qdir, reg, settings, entries, existing=None,
                            assume_yes=assume_yes, dry_run=dry_run, detach=detach,
                            paused=paused, delete_results=delete_results, out=out,
                            archive=existing, view=view, quiet=quiet)


def resume(runlist, assume_yes=False, dry_run=False, detach=False, cfg_path=None,
           delete_results=False, out=sys.stdout, view=None):
    """Continue a queue that ended, failed, or whose runner was lost: run
    the entries still pending, plus those skipped or failed on a node."""
    runlist = os.path.abspath(runlist)
    qdir = qstate.queue_dir(runlist)
    queue = qstate.read_queue(qdir)
    if not queue:
        raise SparkError('no queue from %s to resume' % runlist,
                         hint='Start one with "spark rl %s".' % runlist)
    if qstate.is_live(queue):
        raise SparkError('the queue from %s is still %s' % (runlist, qstate.describe(queue)))
    qstate.normalize(queue)
    reg = registry.load()
    settings = queue['settings']
    if cfg_path:
        settings = settings_from_cfg(os.path.abspath(cfg_path), reg)
    check_settings(settings, reg)
    for e in queue['entries']:
        if e['status'] == qstate.PENDING:
            # the runner may have died between starting this entry's job and
            # recording it: the job's own record says it belongs here
            job = jobstate.read_job(e['path']) or {}
            mine = job.get('queue') or {}
            if mine.get('queue_id') == queue['queue_id'] and mine.get('entry') == e['id'] \
                    and job.get('job_id') != e.get('stale_job'):
                e.update(status=qstate.E_RUNNING, job_id=job['job_id'],
                         started_at=job.get('created_at'),
                         ran_on=(job.get('config') or {}).get('nodes'))
                queue['running'].append(e['id'])
                _say(out, 'spark: #%d %s: job %s belongs to this queue; the runner takes '
                          'it over' % (queue['entries'].index(e) + 1, e['path'],
                                       job['job_id']))
                continue
        if e['status'] == qstate.SKIPPED or (e['status'] == qstate.E_FAILED and
                                             e.get('failure') == qstate.NODES):
            qstate.reset_entry(e)
    # runs that went (or go) first, then those not started, each in order
    queue['entries'] = [e for e in queue['entries'] if e['status'] != qstate.PENDING] + \
        [e for e in queue['entries'] if e['status'] == qstate.PENDING]
    pending = [e for e in queue['entries'] if e['status'] == qstate.PENDING]
    entries = [(e['path'], e.get('restart', False), e.get('infmak', False)) for e in pending]
    if not entries and not queue['running']:
        raise SparkError('nothing left to run in the queue from %s (%s)'
                         % (runlist, qstate.summary(queue)))
    _say(out, 'spark: resuming the queue from %s (%s)' % (runlist, qstate.summary(queue)))
    _say(out, 'spark: queue settings: %s' % describe_settings(settings))
    queue['settings'] = settings
    queue['node_failure'] = None
    return _validate_and_go(runlist, qdir, reg, settings, entries, existing=queue,
                            assume_yes=assume_yes, dry_run=dry_run, detach=detach,
                            paused=False, delete_results=delete_results, out=out, view=view,
                            own_nodes=[e.get('nodes') for e in pending])


def _validate_and_go(runlist, qdir, reg, settings, entries, existing, assume_yes, dry_run,
                     detach, paused, delete_results, out, archive=None, view=None,
                     quiet=False, own_nodes=None):
    """own_nodes: per entry, its own nodes or None (the queue's)."""
    template = template_path(reg)
    own_nodes = own_nodes or [None] * len(entries)
    checks = [check_entry(p, qstate.entry_settings(settings, {'nodes': nodes}), reg, r, i,
                          template, qdir)
              for (p, r, i), nodes in zip(entries, own_nodes)]
    bad = [c for c in checks if not c.ok]
    if entries and (bad or not quiet):
        _say(out, '')
        report(out, entries, checks, own_nodes)
        _say(out, '')

    all_nodes = set(settings['nodes'])
    for nodes in own_nodes:
        all_nodes.update(nodes or [])
    statuses = cluster.query_nodes(sorted(all_nodes))
    dead = [s for s in statuses if s.state == cluster.UNREACHABLE]
    busy = [s for s in statuses if s.state == cluster.BUSY]
    for s in statuses:
        if s.state != cluster.FREE:
            _say(out, 'spark: %s' % s.describe())
    _overlap_note(qdir, settings, out, own_nodes)
    for w in preflight.binary_warnings(reg.get(settings['version'])):
        _say(out, 'spark: note: ' + w)

    with_results = [c for c in checks if c.results]
    if dry_run:
        if bad:
            _say(out, 'spark: %d of %d runs cannot start as they are' % (len(bad), len(checks)))
        if dead:
            _say(out, 'spark: the queue cannot start while a node is unreachable')
        if with_results:
            n = len(with_results)
            _say(out, 'spark: %d run%s d3plot results the cleanup would delete'
                 % (n, ' has' if n == 1 else 's have'))
        _say(out, 'dry run: nothing was written, deleted or launched')
        return 0 if not (bad or dead) else 1
    if bad:
        raise SparkError('%d of %d runs cannot start (marked ! above)' % (len(bad), len(checks)),
                         hint='Fix them, or take them out of the runlist.  Nothing was '
                              'written, deleted or launched.')
    if dead:
        raise SparkError('; '.join(s.describe() for s in dead),
                         hint='Change the nodes (--cfg FILE) or fix the node.  Nothing was '
                              'written, deleted or launched.')
    if busy:
        _say(out, 'spark: the first run waits until the busy node%s %s free'
             % ('s' if len(busy) > 1 else '', 'are' if len(busy) > 1 else 'is'))

    interactive = sys.stdin.isatty()
    if not assume_yes:
        if not interactive:
            raise SparkError('starting a runlist without a terminal needs -y')
        if not ask('Start the queue (%d run%s)?' % (len(entries),
                                                  '' if len(entries) == 1 else 's'), out):
            _say(out, 'spark: not started')
            return 1
    if with_results and not delete_results:
        n = len(with_results)
        question = ('%d run%s ha%s d3plot results that the cleanup will DELETE (%s). '
                    'Delete them?' % (n, '' if n == 1 else 's', 's' if n == 1 else 've',
                                      ', '.join('#%d' % (checks.index(c) + 1)
                                                for c in with_results)))
        if assume_yes or not interactive:
            raise SparkError(question.replace(' Delete them?', ''),
                             hint='Add --delete-results to confirm, or turn clean off '
                                  'in the queue settings.  Nothing was started.')
        if not ask(question, out):
            _say(out, 'spark: not started')
            return 1

    queue = existing or _new_queue(runlist, settings, entries)
    queue.update(status=qstate.STARTING, reason=None, paused=bool(paused),
                 host=jobstate.short_host(), user=os.environ.get('USER', ''),
                 heartbeat=time.time(), runner_pid=None, runner_starttime=None)
    jobstate.ensure_dir(qdir)
    if archive:
        _archive(qdir, archive)
    shutil.rmtree(qstate.path(qdir, 'requests'), ignore_errors=True)
    qstate.write_queue(qdir, queue)
    qstate.register(queue['queue_id'], qdir, runlist)

    from . import qrunner
    qrunner.spawn(qdir)
    queue = _handshake(qdir, queue['queue_id'])
    _say(out, 'spark: queue %s started by runner pid %s on %s%s'
         % (queue['queue_id'], queue.get('runner_pid'), queue.get('host'),
            ' (paused: "spark queue resume" starts it)' if paused else ''))
    if detach or view is None:
        _say(out, 'spark: "spark queue" to see it, "spark queue pause/halt" to stop it')
        return 0
    return view(qdir)


def _new_queue(runlist, settings, entries):
    now = time.time()
    return {
        'queue_id': qstate.new_queue_id(), 'runlist': runlist, 'created_at': now,
        'settings': settings, 'running': [], 'node_failure': None, 'requests': [],
        'removed': [],
        'next_id': len(entries) + 1,
        'entries': [{'id': i, 'path': p, 'restart': r, 'infmak': f,
                     'status': qstate.PENDING}
                    for i, (p, r, f) in enumerate(entries, 1)],
    }


def _archive(qdir, old):
    hdir = qstate.path(qdir, 'history')
    jobstate.ensure_dir(hdir)
    jobstate.write_json(os.path.join(hdir, '%s.json' % old.get('queue_id', 'unknown')), old)


def _overlap_note(qdir, settings, out, own_nodes=None):
    mine = set(settings['nodes'])
    for nodes in own_nodes or []:
        mine.update(nodes or [])
    for other_dir, other in qstate.active_queues():
        if os.path.realpath(other_dir) == os.path.realpath(qdir):
            continue
        shared = mine & set(qstate.queue_nodes(other))
        if shared:
            _say(out, 'spark: note: the active runlist %s also uses %s; its runs and these '
                      'will wait for each other' % (other.get('runlist'), ' '.join(
                          sitecfg.hostname(n) for n in sorted(shared))))


def _handshake(qdir, queue_id):
    from . import supervisor
    deadline = time.time() + HANDSHAKE_TIMEOUT
    while time.time() < deadline:
        queue = qstate.read_queue(qdir) or {}
        if queue.get('queue_id') == queue_id and queue.get('runner_pid'):
            return queue
        time.sleep(0.1)
    log = supervisor.read_tail(qstate.path(qdir, 'runner.log'), 2000)
    raise SparkError('the queue runner did not start within %d s' % HANDSHAKE_TIMEOUT,
                     hint='runner.log:\n' + (log or '(empty)'))
