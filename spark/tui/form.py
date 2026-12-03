# -*- coding: utf-8 -*-
"""The pre-launch config form (`spark run` without -y).

Shows the six runjob.cfg settings with what they mean on this cluster:
node status checked live over ssh, the version list from the registry,
memory in megawords with the GB it takes, what cleanup would delete, and
the exact mpirun command.  Keys:

  Up / Down        move              Space        change (toggle, version list)
  Left / Right     previous / next version          digits, Backspace   memory
  Enter            save runjob.cfg and run           w   save only
  r                check the nodes again             q   quit, nothing saved

runjob.cfg is written by spark.cfgwrite: only the keyword lines change and
the old Fortran rj reads the result the same way.  Like the job view, the
model and layout here are plain Python (tests drive them without curses).
"""
from __future__ import absolute_import, division, print_function, unicode_literals

import os
import sys
import threading
import time

from .. import (cfg, cfgwrite, cleanup, cluster, command, defaults, launch, registry,
                sitecfg)
from ..errors import ConfigError, PreflightError, SparkError
from . import render
from .render import Popup, _fit, _pad

MIN_W, MIN_H = 60, 18
NODE_RECHECK = 15.0         # seconds between node checks while the form is open
LABEL_W = 11
CMD_LINES = 5

# focusable rows after the node rows
VERSION, MEMORY, INFMAK, RESTART, CLEAND = 'version', 'memory', 'infmak', 'restart', 'cleand'
FIELD_ROWS = (VERSION, MEMORY, INFMAK, RESTART, CLEAND)


# ---------------------------------------------------------------------------
# starting values
# ---------------------------------------------------------------------------

def initial_config(cwd, reg, template):
    """(RunConfig, note): what the form starts from.  note explains anything
    the user should know (None if runjob.cfg is fine)."""
    path = os.path.join(cwd, 'runjob.cfg')
    if not os.path.isfile(path):
        conf, _ = cfg.load_layered(template, reg)
        return conf, 'no runjob.cfg here: starting from the default %s' % template
    try:
        conf, _ = cfg.load_layered(path, reg)
    except ConfigError as exc:
        conf = None
        problem = exc.message
    else:
        problem = None
        try:
            legacy = cfg.load_legacy(path)
            differ = [f for f in cfg.FIELDS if getattr(legacy, f) != getattr(conf, f)]
        except ConfigError:
            differ = ['all']
        if differ:
            return conf, ('rj reads this runjob.cfg differently (%s); saving makes them agree'
                          % ', '.join(differ))
        return conf, None
    # spark cannot use the file as is: show what rj reads, else the default
    try:
        legacy = cfg.load_legacy(path)
        if legacy.version in reg and legacy.nodes and legacy.memory > 0:
            return (cfg.RunConfig(legacy.nodes, legacy.version, legacy.memory, legacy.infmak,
                                  legacy.restart, legacy.cleand),
                    'showing runjob.cfg as rj reads it (%s)' % problem)
    except ConfigError:
        pass
    if template is None:
        raise ConfigError('runjob.cfg cannot be used (%s) and there is no usable default '
                          'runjob.cfg to start from' % problem)
    conf, _ = cfg.load_layered(template, reg)
    return conf, 'runjob.cfg cannot be used (%s): starting from the default' % problem


# ---------------------------------------------------------------------------
# model
# ---------------------------------------------------------------------------

class NodeChecker(threading.Thread):
    """Checks every node over ssh now and every NODE_RECHECK seconds."""

    def __init__(self, form, interval=NODE_RECHECK, query=None):
        threading.Thread.__init__(self)
        self.daemon = True
        self.form = form
        self.interval = interval
        self.query = query or cluster.query_nodes
        self.wake = threading.Event()
        self.done = False

    def run(self):
        while not self.done:
            self.form.checking = True
            try:
                statuses = self.query(sitecfg.NODES)
                self.form.statuses = dict((s.node, s) for s in statuses)
                self.form.checked_at = time.time()
                self.form.check_error = None
            except Exception as exc:              # never take the form down
                self.form.check_error = '%s' % exc
            self.form.checking = False
            self.form.changed = True
            self.wake.wait(self.interval)
            self.wake.clear()

    def now(self):
        self.wake.set()


class Form(object):
    def __init__(self, cwd, reg, template, conf, note=None):
        self.cwd = cwd
        self.reg = reg
        self.template = template
        self.saved = conf
        self.nodes = set(conf.nodes)
        self.version = conf.version
        self.memory_text = '%d' % conf.memory
        self.infmak = conf.infmak
        self.restart = conf.restart
        self.cleand = conf.cleand
        self.rows = [n for n in sitecfg.NODES] + list(FIELD_ROWS)
        self.focus = 0
        self.popup = None             # Popup, or VersionList
        self.message = (note, 'warn') if note else None
        self.result = None            # 'run' / 'save' / 'quit' when done
        self.statuses = {}            # node -> cluster.NodeStatus
        self.checked_at = None
        self.checking = False
        self.check_error = None
        self.changed = True           # something to redraw
        self.has_dump = os.path.isfile(os.path.join(cwd, 'd3dump01'))
        self.has_infmak = os.path.isfile(os.path.join(cwd, 'infmak'))
        self.clean_targets = cleanup.strict_targets(cwd)
        self.checker = None

    # -- values ------------------------------------------------------------

    def memory(self):
        try:
            value = int(self.memory_text)
        except ValueError:
            return None
        return value if value > 0 else None

    def config(self):
        """The RunConfig on screen, or None while it is not valid."""
        memory = self.memory()
        if not self.nodes or memory is None:
            return None
        return cfg.RunConfig(sorted(self.nodes), self.version, memory, self.infmak,
                             self.restart, self.cleand)

    def dirty(self):
        return self.config() != self.saved

    def problems(self, run):
        """What stops saving (run=False) or running (run=True)."""
        out = []
        if not self.nodes:
            out.append('select at least one node')
        if self.memory() is None:
            out.append('memory must be a whole number of megawords above 0')
        if run:
            if self.restart and not self.has_dump:
                out.append('restart needs d3dump01, which is not here')
            if self.infmak and not self.has_infmak:
                out.append('infmak needs the file ./infmak, which is not here')
            dead = [self.statuses[n] for n in sorted(self.nodes)
                    if n in self.statuses and self.statuses[n].state == cluster.UNREACHABLE]
            for s in dead:
                out.append('%s is unreachable: deselect it' % s.host)
        return out

    def busy_selected(self):
        return [self.statuses[n] for n in sorted(self.nodes)
                if n in self.statuses and self.statuses[n].state == cluster.BUSY]

    def command_line(self):
        conf = self.config()
        if conf is None:
            return None, 'incomplete: %s' % '; '.join(self.problems(False))
        try:
            command.check_legacy_path(self.cwd)
            return command.build_legacy_line(conf, self.reg.get(conf.version), self.cwd), None
        except SparkError as exc:
            return None, exc.message

    def does_clean(self):
        return self.cleand and not self.restart

    # -- keys --------------------------------------------------------------
    # names: 'up' 'down' 'left' 'right' 'space' 'enter' 'backspace' 'esc'
    # 'ctrl-c', or a single character

    def key(self, k):
        self.changed = True
        if self.popup is not None:
            return self._popup_key(k)
        if k == 'ctrl-c':
            self.result = 'quit'
            return
        self.message = None
        row = self.rows[self.focus]
        if k == 'up':
            self.focus = (self.focus - 1) % len(self.rows)
        elif k in ('down', 'tab'):
            self.focus = (self.focus + 1) % len(self.rows)
        elif k in ('q', 'Q', 'esc'):
            if self.dirty():
                self.popup = Popup('quit', 'Quit without saving?',
                                   ['Your changes are not written to runjob.cfg.'],
                                   yes='quit', no='back')
            else:
                self.result = 'quit'
        elif k == 'enter':
            self._finish('run')
        elif k in ('w', 'W'):
            self._finish('save')
        elif k in ('r', 'R'):
            if self.checker is not None:
                self.checker.now()
            self.message = ('checking the nodes...', 'dim')
        elif row == MEMORY and (k.isdigit() and len(k) == 1 or k == 'backspace'):
            if k == 'backspace':
                self.memory_text = self.memory_text[:-1]
            elif len(self.memory_text) < 9:
                self.memory_text = (self.memory_text + k).lstrip('0') or '0'
        elif row == VERSION and k in ('left', 'right'):
            keys = self.reg.keys()
            i = keys.index(self.version) if self.version in keys else 0
            self.version = keys[(i + (1 if k == 'right' else -1)) % len(keys)]
        elif k == 'space':
            self._change(row)
        elif row == MEMORY and k in ('left', 'right'):
            self.message = ('type the memory in megawords (Backspace deletes)', 'dim')

    def _change(self, row):
        if row in sitecfg.NODES:
            self.nodes.symmetric_difference_update([row])
        elif row == VERSION:
            self.popup = VersionList(self.reg, self.version)
        elif row == MEMORY:
            self.message = ('type the memory in megawords (Backspace deletes)', 'dim')
        elif row == INFMAK:
            self.infmak = not self.infmak
            if self.infmak and not self.has_infmak:
                self.message = ('no ./infmak file here: the run needs one', 'warn')
        elif row == RESTART:
            if not self.restart and not self.has_dump:
                self.message = ('no d3dump01 here: nothing to restart from', 'warn')
            else:
                self.restart = not self.restart
        elif row == CLEAND:
            self.cleand = not self.cleand

    def _finish(self, action):
        problems = self.problems(action == 'run')
        if problems:
            self.message = ('cannot %s: %s' % ('run' if action == 'run' else 'save',
                                               '; '.join(problems)), 'bad')
            return
        busy = self.busy_selected() if action == 'run' else []
        if busy:
            lines = [s.describe() for s in busy]
            lines += ['', 'The job waits until %s free (checked every %d s).'
                      % ('it is' if len(busy) == 1 else 'they are',
                         sitecfg.BUSY_RETRY_SECONDS),
                      'You can cancel it from the job view with s.']
            self.popup = Popup('run', 'Busy node%s selected' % ('s' if len(busy) > 1 else ''),
                               lines, yes='save and run anyway', no='back')
            return
        self.result = action

    def _popup_key(self, k):
        popup = self.popup
        if isinstance(popup, VersionList):
            if k in ('up', 'down'):
                popup.move(-1 if k == 'up' else 1)
            elif k in ('enter', 'space'):
                self.version = popup.selected()
                self.popup = None
            elif k in ('esc', 'q', 'Q', 'ctrl-c'):
                self.popup = None
            return
        self.popup = None
        if k in ('y', 'Y') and popup.action:
            self.result = popup.action


class VersionList(object):
    def __init__(self, reg, current):
        self.versions = list(reg)
        keys = [v.key for v in self.versions]
        self.index = keys.index(current) if current in keys else 0

    def move(self, step):
        self.index = (self.index + step) % len(self.versions)

    def selected(self):
        return self.versions[self.index].key


# ---------------------------------------------------------------------------
# layout
# ---------------------------------------------------------------------------

def gigabytes(megawords, version, ranks=1):
    return megawords * 1e6 * version.bytes_per_word * ranks / 1e9


def _label(text, focused):
    return [(' ', 'normal'), ('%-*s' % (LABEL_W - 1, text), 'title' if focused else 'dim')]


def _box(on, focused):
    return ('[x]' if on else '[ ]', 'focus' if focused else 'normal')


def _cursor(focused):
    return ('>' if focused else ' ', 'title')


def node_row(form, node, focused, first):
    status = form.statuses.get(node)
    host = sitecfg.hostname(node)
    if status is None:
        info = ('checking...' if form.checking or not form.checked_at else 'no answer', 'dim')
    elif status.state == cluster.FREE:
        info = ('free', 'good')
    elif status.state == cluster.BUSY:
        info = ('busy: %s' % ', '.join(status.procs), 'warn')
    else:
        info = ('unreachable: %s' % status.detail, 'bad')
    on_nodes = form.rows[form.focus] in sitecfg.NODES
    return (_label('Nodes' if first else '', first and on_nodes) +
            [_cursor(focused), _box(node in form.nodes, focused), (' %-6s' % host, 'normal'),
             info])


def body_rows(form, width, now):
    """[(row, drop priority)]: 0 rows always show; higher numbers go first
    when the terminal is short."""
    rows = [([], 5)]
    for i, node in enumerate(sitecfg.NODES):
        rows.append((node_row(form, node, form.rows[form.focus] == node, i == 0), 0))
    if form.check_error:
        checked = ('node check failed: %s' % form.check_error, 'bad')
    elif form.checking:
        checked = ('checking the nodes over ssh...', 'dim')
    elif form.checked_at:
        checked = ('checked %s   (r = check again)' % time.strftime(
            '%H:%M:%S', time.localtime(form.checked_at)), 'dim')
    else:
        checked = ('', 'dim')
    n = len(form.nodes)
    ranks = ('   %d node%s, %d ranks' % (n, '' if n == 1 else 's', n * sitecfg.PPN)
             if n else '   no nodes selected')
    rows.append(([(' ' * (LABEL_W + 2), 'normal'), checked, (ranks, 'normal' if n else 'bad')],
                 2))

    focus = form.rows[form.focus]
    try:
        version = form.reg.get(form.version)
        vinfo = [('%-7s' % version.key, 'focus' if focus == VERSION else 'normal'),
                 ('  %s' % version.label, 'normal')]
    except SparkError:
        version = None
        vinfo = [(form.version, 'bad'), ('  not in the registry', 'bad')]
    if focus == VERSION:
        vinfo.append(('     Left/Right or Space = list', 'dim'))
    rows.append((_label('Version', focus == VERSION) + [_cursor(focus == VERSION)] + vinfo, 0))

    mem = form.memory()
    mtext = form.memory_text + ('_' if focus == MEMORY else '')
    minfo = [(mtext, 'focus' if focus == MEMORY else 'normal'), (' Mwords', 'normal')]
    if mem is None:
        minfo.append(('   must be above 0', 'bad'))
    elif version is not None:
        minfo.append(('   = %s GB per rank, %s GB per node (%s)'
                      % (_gb(gigabytes(mem, version)), _gb(gigabytes(mem, version, sitecfg.PPN)),
                         version.precision), 'dim'))
    rows.append((_label('Memory', focus == MEMORY) + [_cursor(focus == MEMORY)] + minfo, 0))

    info = [('l=infmak', 'normal')] if form.infmak else [('no infmak file', 'dim')]
    if form.infmak and not form.has_infmak:
        info = [('l=infmak, but there is no ./infmak here', 'bad')]
    rows.append((_label('Infmak', focus == INFMAK) +
                 [_cursor(focus == INFMAK), _box(form.infmak, focus == INFMAK), (' ', 'normal')]
                 + info, 0))

    if form.restart:
        info = [('r=d3dump01', 'normal')] if form.has_dump else \
            [('r=d3dump01, but there is no d3dump01 here', 'bad')]
    else:
        info = [('new run' + ('' if form.has_dump else '  (no d3dump01 here)'), 'dim')]
    rows.append((_label('Restart', focus == RESTART) +
                 [_cursor(focus == RESTART), _box(form.restart, focus == RESTART),
                  (' ', 'normal')] + info, 0))

    extra = []
    if form.restart and form.cleand:
        info = [('skipped: a restart keeps the old results', 'dim')]
    elif not form.cleand:
        info = [('keeps the old results files', 'dim')]
    elif not form.clean_targets:
        info = [('nothing to delete', 'dim')]
    else:
        head = 'deletes %d: ' % len(form.clean_targets)
        room = width - LABEL_W - 6 - len(head)
        first, rest = _wrap_names(form.clean_targets, room)
        info = [(head, 'warn'), (first, 'normal')]
        if rest:
            second, more = _wrap_names(rest, width - LABEL_W - 6)
            extra = [([(' ' * (LABEL_W + 5), 'normal'), (second, 'normal')] +
                      ([(' +%d more' % len(more), 'warn')] if more else []), 3)]
    rows.append((_label('Clean', focus == CLEAND) +
                 [_cursor(focus == CLEAND), _box(form.cleand, focus == CLEAND), (' ', 'normal')]
                 + info, 0))
    rows += extra

    rows.append(([], 5))
    line, problem = form.command_line()
    if line is None:
        rows.append((_label('Command', False) + [(' ', 'normal'), (problem, 'bad')], 1))
    else:
        chunks = wrap(line, max(10, width - LABEL_W - 2))
        for i, chunk in enumerate(chunks[:CMD_LINES]):
            if i == CMD_LINES - 1 and len(chunks) > CMD_LINES:
                chunk = chunk[:-3] + '...'
            rows.append((_label('Command' if i == 0 else '', False) +
                         [(' ', 'normal'), (chunk, 'dim')], 1 if i == 0 else 4))
    return rows


def _gb(value):
    return '%.1f' % value if value < 10 else '%.0f' % value


def wrap(text, room):
    """Split text at spaces into lines of at most room (long words are cut)."""
    lines, cur = [], ''
    for word in text.split(' '):
        while len(word) > room:
            if cur:
                lines.append(cur)
                cur = ''
            lines.append(word[:room])
            word = word[room:]
        if not cur:
            cur = word
        elif len(cur) + 1 + len(word) <= room:
            cur += ' ' + word
        else:
            lines.append(cur)
            cur = word
    if cur or not lines:
        lines.append(cur)
    return lines


def _wrap_names(names, room):
    """(text of the names that fit in room, the names left over)."""
    text = ''
    for i, name in enumerate(names):
        nxt = (text + ' ' + name) if text else name
        if len(nxt) > room - 10 and i < len(names) - 1 or len(nxt) > room:
            return text, names[i:]
        text = nxt
    return text, []


def fit_body(rows, height):
    """Drop the highest-priority-number rows until the body fits."""
    rows = list(rows)
    while len(rows) > height:
        worst = max(p for _, p in rows)
        if worst == 0:
            return [r for r, _ in rows][:height]
        for i in range(len(rows) - 1, -1, -1):
            if rows[i][1] == worst:
                del rows[i]
                break
    return [r for r, _ in rows]


def header(form, width):
    left = ' spark run  '
    path = form.cwd
    room = width - len(left) - 1
    if len(path) > room:
        path = '...' + path[-(room - 3):]
    state = ' (edited)' if form.dirty() else ''
    return _pad(_fit([(left, 'title'), (path, 'bar'), (state, 'bar')], width), width, 'bar')


def footer(form, width):
    keys = [(' Enter', 'key'), (' save and run  ', 'bar'), ('w', 'key'), (' save  ', 'bar'),
            ('q', 'key'), (' quit  ', 'bar'), ('Space', 'key'), (' change  ', 'bar'),
            ('Up/Dn', 'key'), (' move  ', 'bar'), ('r', 'key'), (' recheck ', 'bar')]
    return _pad(_fit(keys, width), width, 'bar')


def screen(form, width, height, now=None):
    now = now or time.time()
    if width < MIN_W or height < MIN_H:
        rows = [[('terminal too small for the form (%dx%d); need %dx%d'
                  % (width, height, MIN_W, MIN_H), 'warn')]]
        rows += [[] for _ in range(height - 2)]
        rows.append([(' q quit', 'bar')])
        return [_pad(_fit(r, width), width, 'normal' if i < height - 1 else 'bar')
                for i, r in enumerate(rows[:height])]
    body_h = height - 3
    body = fit_body(body_rows(form, width, now), body_h)
    body = (body + [[] for _ in range(body_h)])[:body_h]
    rows = [header(form, width)]
    rows += [_pad(_fit(r, width), width, 'normal') for r in body]
    ui = render.UiState()
    ui.message = form.message
    rows.append(render.message_row(ui, width))
    rows.append(footer(form, width))
    if isinstance(form.popup, VersionList):
        rows = render.overlay(rows, version_rows(form.popup, width, height), width, height)
    elif form.popup is not None:
        rows = render.overlay(rows, render.popup_rows(form.popup, width), width, height)
    return rows


def version_rows(vlist, width, height):
    lines = ['%-7s %s' % (v.key, v.label) for v in vlist.versions]
    inner = min(width - 4, max(len(l) for l in lines) + 4)
    show = max(3, min(len(lines), height - 7))
    top = min(max(0, vlist.index - show // 2), len(lines) - show)
    edge = [('+' + '-' * inner + '+', 'warn')]
    rows = [edge, [('|', 'warn'), (' LS-DYNA version'.ljust(inner), 'title'), ('|', 'warn')]]
    for i in range(top, top + show):
        mark = '>' if i == vlist.index else ' '
        text = (' %s %s' % (mark, lines[i])).ljust(inner)[:inner]
        rows.append([('|', 'warn'), (text, 'focus' if i == vlist.index else 'normal'),
                     ('|', 'warn')])
    more = '%d-%d of %d' % (top + 1, top + show, len(lines))
    keys = (' Enter = choose   Esc = back   %s' % more).ljust(inner)[:inner]
    rows += [[('|', 'warn'), (keys, 'key'), ('|', 'warn')], edge]
    return rows


# ---------------------------------------------------------------------------
# curses
# ---------------------------------------------------------------------------

def key_name(ch):
    import curses
    names = {curses.KEY_UP: 'up', curses.KEY_DOWN: 'down', curses.KEY_LEFT: 'left',
             curses.KEY_RIGHT: 'right', curses.KEY_ENTER: 'enter', 10: 'enter', 13: 'enter',
             32: 'space', curses.KEY_BACKSPACE: 'backspace', 127: 'backspace',
             8: 'backspace', 27: 'esc', 3: 'ctrl-c', 9: 'tab'}
    if ch in names:
        return names[ch]
    if 32 < ch < 127:
        return chr(ch)
    return None


def run_curses(form):
    """Show the form until the user runs, saves or quits; returns form.result."""
    import curses
    from . import app

    def main(scr):
        attrs = app.init_screen(scr)
        last = 0.0
        while form.result is None:
            now = time.time()
            if form.changed or now - last >= 1.0:
                form.changed = False
                height, width = scr.getmaxyx()
                app.paint(scr, screen(form, width, height, now), attrs)
                last = now
            try:
                ch = scr.getch()
            except KeyboardInterrupt:
                form.result = 'quit'
                break
            if ch == -1:
                continue
            if ch == 27:
                ch = app.read_escape(scr)
            if ch == curses.KEY_RESIZE:
                scr.clear()
                form.changed = True
                continue
            name = key_name(ch)
            if name:
                form.key(name)

    try:
        curses.wrapper(main)
    except KeyboardInterrupt:
        form.result = 'quit'
    return form.result


SAVED = {
    'unchanged': 'runjob.cfg unchanged',
    'edited': 'saved runjob.cfg (previous version in .spark/runjob.cfg.bak)',
    'rebuilt': 'rewrote runjob.cfg from the default (rj could not read the edited file '
               'the same way; previous version in .spark/runjob.cfg.bak)',
    'new': 'created runjob.cfg from the default %s',
}


def open_form(cwd, out=sys.stdout, detach=False, attach=None, checker_query=None):
    """`spark run`: the form, then save and run.  Returns an exit code."""
    launch.check_no_active_job(cwd)
    reg = registry.load()
    have_cfg = os.path.isfile(os.path.join(cwd, 'runjob.cfg'))
    if not have_cfg and not os.path.isfile(os.path.join(cwd, sitecfg.INPUT_DECK)):
        raise PreflightError('no %s and no runjob.cfg in %s' % (sitecfg.INPUT_DECK, cwd),
                             hint='Run spark in the directory with your input deck (%s).'
                                  % sitecfg.INPUT_DECK)
    try:
        template, _ = defaults.check_default(reg)
    except ConfigError:
        if not have_cfg:
            raise
        template = None
    conf, note = initial_config(cwd, reg, template)
    form = Form(cwd, reg, template, conf, note)
    form.checker = NodeChecker(form, query=checker_query)
    form.checker.start()
    result = run_curses(form)
    form.checker.done = True
    form.checker.now()

    if result not in ('run', 'save'):
        out.write('spark: nothing saved; runjob.cfg is as it was\n' if have_cfg else
                  'spark: nothing saved\n')
        out.flush()
        return 0
    how = cfgwrite.save(cwd, form.config(), template)
    msg = SAVED[how] % template if how == 'new' else SAVED[how]
    out.write('spark: %s\n' % msg)
    out.flush()
    if result == 'save':
        return 0
    return launch.start(cwd, detach=detach, out=out, attach=attach)
