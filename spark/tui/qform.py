# -*- coding: utf-8 -*-
"""The queue form (docs/RUNLIST.md section 8.2): one config for a whole
runlist, with the runs below it.

`spark rl runlist.dat` on a terminal opens it before the queue starts
(mode 'start'); `c` in the queue view opens it for the runs that have not
started yet (mode 'edit': settings only).

  Up / Down          move (settings rows, then the runs)
  Left / Right       previous / next node or version
  Space              tick a node, toggle clean, open the version list
  digits, Backspace  memory in megawords
  r / i              restart / infmak of the run under the cursor
  u / d / x / a      move up / down, remove, add a run   (start mode)
  l                  load the settings from that run's runjob.cfg
  Enter              start the queue (edit mode: save the settings)
  q / Esc            leave without starting or saving
  F5 / R             check the nodes again

Like form.py, the model and layout are plain Python; tests drive them
without curses.
"""
from __future__ import absolute_import, division, print_function, unicode_literals

import os
import time

from .. import cluster, runlist, sitecfg
from ..errors import SparkError
from . import render
from .form import NodeChecker, VersionList, gigabytes, key_name, version_rows, _gb
from .render import Popup, _fit, _pad

MIN_W, MIN_H = 70, 20
LABEL_W = 11
VERSION, MEMORY, CLEAND = 'version', 'memory', 'cleand'
SETTING_ROWS = (VERSION, MEMORY, CLEAND)
NODE_W = 18             # "[x] n005 unreachable" is cut to this


class QueueForm(object):
    def __init__(self, runlist_path, reg, settings, entries, mode='start', qdir=None,
                 origin=None, template=None):
        """entries: [(path, restart, infmak)]."""
        self.runlist = runlist_path
        self.base = os.path.dirname(runlist_path)
        self.reg = reg
        self.mode = mode
        self.qdir = qdir
        self.template = template
        self.saved = dict(settings)
        self.nodes = set(settings['nodes'])
        self.version = settings['version']
        self.memory_text = '%d' % settings['memory']
        self.cleand = bool(settings['cleand'])
        self.entries = [[p, bool(r), bool(i)] for p, r, i in entries]
        self.start_entries = [list(e) for e in self.entries]
        self.focus = 0
        self.top = 0                  # first run shown
        self.popup = None
        self.prompt = None            # qrender.Prompt while adding a run
        self.message = ('settings from %s' % origin, 'dim') if origin else None
        self.result = None            # 'start' / 'save' / 'quit'
        self.statuses = {}
        self.checked_at = None
        self.checking = False
        self.check_error = None
        self.changed = True
        self.checker = None
        self._checks = {}

    # -- values ------------------------------------------------------------
    @property
    def rows(self):
        return list(sitecfg.NODES) + list(SETTING_ROWS) + \
            [('run', i) for i in range(len(self.entries))]

    def focused(self):
        rows = self.rows
        self.focus = max(0, min(self.focus, len(rows) - 1))
        return rows[self.focus]

    def focused_run(self):
        row = self.focused()
        return row[1] if isinstance(row, tuple) else None

    def memory(self):
        try:
            value = int(self.memory_text)
        except ValueError:
            return None
        return value if value > 0 else None

    def settings(self):
        """The queue settings on screen, or None while they are not valid."""
        memory = self.memory()
        if not self.nodes or memory is None:
            return None
        return {'nodes': sorted(self.nodes), 'version': self.version, 'memory': memory,
                'cleand': self.cleand}

    def dirty(self):
        return self.settings() != self.saved or self.entries != self.start_entries

    def check(self, i):
        """runlist.EntryCheck of run i with the settings on screen (cached)."""
        s = self.settings()
        if s is None:
            return None
        path, restart, infmak = self.entries[i]
        key = (path, tuple(s['nodes']), s['version'], s['memory'], s['cleand'], restart,
               infmak)
        if key not in self._checks:
            if len(self._checks) > 2000:
                self._checks.clear()
            self._checks[key] = runlist.check_entry(path, s, self.reg, restart, infmak,
                                                    self.template, self.qdir)
        return self._checks[key]

    def checks(self):
        return [self.check(i) for i in range(len(self.entries))]

    def recheck_files(self):
        """Forget cached checks (files may have changed)."""
        self._checks.clear()

    def summary(self):
        """{'runs', 'no_cfg', 'differ' (fields), 'n_differ', 'results', 'bad'}."""
        checks = [c for c in self.checks() if c is not None]
        differ = []
        for c in checks:
            for f in c.cfg_differ:
                if f not in differ:
                    differ.append(f)
        return {'runs': len(self.entries),
                'no_cfg': sum(1 for c in checks if c.cfg_state == 'none'),
                'n_differ': sum(1 for c in checks if c.cfg_state in ('differs', 'unreadable')),
                'differ': differ,
                'results': [i for i, c in enumerate(self.checks()) if c and c.results],
                'bad': [i for i, c in enumerate(self.checks()) if c and not c.ok]}

    def problems(self):
        out = []
        if not self.nodes:
            out.append('select at least one node')
        if self.memory() is None:
            out.append('memory must be a whole number of megawords above 0')
        if self.version not in self.reg:
            out.append('version %s is not in the registry' % self.version)
        dead = [self.statuses[n] for n in sorted(self.nodes)
                if n in self.statuses and self.statuses[n].state == cluster.UNREACHABLE]
        for s in dead:
            out.append('%s is unreachable: deselect it' % s.host)
        if not self.entries and self.mode == 'start':
            out.append('the queue has no runs')
        if self.settings() is not None:
            bad = self.summary()['bad']
            if bad:
                it = 'them' if len(bad) > 1 else 'it'
                out.append('%d run%s cannot start (%s): fix %s%s'
                           % (len(bad), '' if len(bad) == 1 else 's',
                              ', '.join('#%d' % (i + 1) for i in bad[:6]) +
                              (', ...' if len(bad) > 6 else ''), it,
                              ' or remove %s (x)' % it if self.mode == 'start' else ''))
        return out

    def busy_selected(self):
        return [self.statuses[n] for n in sorted(self.nodes)
                if n in self.statuses and self.statuses[n].state == cluster.BUSY]

    # -- keys --------------------------------------------------------------
    def key(self, k):
        self.changed = True
        if self.prompt is not None:
            return self._prompt_key(k)
        if self.popup is not None:
            return self._popup_key(k)
        if k == 'ctrl-c':
            self.result = 'quit'
            return
        self.message = None
        row = self.focused()
        run = self.focused_run()
        if k == 'up':
            self.focus = max(0, self.focus - 1)
        elif k in ('down', 'tab'):
            self.focus = min(len(self.rows) - 1, self.focus + 1)
        elif k in ('pgup', 'pgdn') and run is not None:
            step = 10 if k == 'pgdn' else -10
            self.focus = max(len(self.rows) - len(self.entries),
                             min(len(self.rows) - 1, self.focus + step))
        elif k in ('q', 'Q', 'esc'):
            if self.dirty():
                self.popup = Popup('quit', 'Leave without %s?' % (
                    'starting' if self.mode == 'start' else 'saving'),
                    ['Nothing is written and nothing starts.' if self.mode == 'start' else
                     'The queue keeps its current settings.'],
                    yes='leave', no='back')
            else:
                self.result = 'quit'
        elif k == 'enter':
            self._finish()
        elif k in ('R', 'f5'):
            if self.checker is not None:
                self.checker.now()
            self.recheck_files()
            self.message = ('checking the nodes and the run folders again...', 'dim')
        elif row in sitecfg.NODES and k in ('left', 'right'):
            nodes = list(sitecfg.NODES)
            i = nodes.index(row) + (1 if k == 'right' else -1)
            if 0 <= i < len(nodes):
                self.focus = i
        elif row == MEMORY and (k.isdigit() and len(k) == 1 or k == 'backspace'):
            if k == 'backspace':
                self.memory_text = self.memory_text[:-1]
            elif len(self.memory_text) < 9:
                self.memory_text = (self.memory_text + k).lstrip('0') or '0'
        elif row == VERSION and k in ('left', 'right'):
            keys = self.reg.keys()
            i = keys.index(self.version) if self.version in keys else 0
            self.version = keys[(i + (1 if k == 'right' else -1)) % len(keys)]
        elif k == 'space' and run is None:
            self._change(row)
        elif run is not None and k in ('r', 'i', 'space'):
            self._flag(run, 'restart' if k == 'r' else 'infmak' if k == 'i' else None)
        elif run is not None and k == 'l':
            self._load(run)
        elif k in ('u', 'd', 'x', 'a'):
            self._edit(k, run)
        elif k == 'r':
            self.message = ('r toggles restart on a run (move down to the runs); '
                            'R checks the nodes again', 'dim')

    def _change(self, row):
        if row in sitecfg.NODES:
            self.nodes.symmetric_difference_update([row])
        elif row == VERSION:
            self.popup = VersionList(self.reg, self.version)
        elif row == MEMORY:
            self.message = ('type the memory in megawords (Backspace deletes)', 'dim')
        elif row == CLEAND:
            self.cleand = not self.cleand

    def _flag(self, i, which):
        if which is None:
            self.message = ('r = restart, i = infmak for this run', 'dim')
            return
        path = self.entries[i][0]
        slot = 1 if which == 'restart' else 2
        if not self.entries[i][slot]:
            need = 'd3dump01' if which == 'restart' else 'infmak'
            if not os.path.isfile(os.path.join(path, need)):
                self.message = ('#%d has no %s: nothing to %s' % (
                    i + 1, need, 'restart from' if which == 'restart' else 'use'), 'warn')
                return
        self.entries[i][slot] = not self.entries[i][slot]

    def _load(self, i):
        path = os.path.join(self.entries[i][0], 'runjob.cfg')
        if not os.path.isfile(path):
            self.message = ('#%d has no runjob.cfg to load' % (i + 1), 'warn')
            return
        try:
            s = runlist.settings_from_cfg(path, self.reg)
        except SparkError as exc:
            self.message = ('cannot load #%d runjob.cfg: %s' % (i + 1, exc.message), 'bad')
            return
        self.nodes = set(s['nodes'])
        self.version = s['version']
        self.memory_text = '%d' % s['memory']
        self.cleand = s['cleand']
        self.message = ('settings loaded from #%d runjob.cfg' % (i + 1), 'good')

    def _edit(self, k, i):
        if self.mode != 'start':
            self.message = ('change the runs from the queue view (u/d/x/a there)', 'dim')
            return
        if k == 'a':
            from .qrender import Prompt
            self.prompt = Prompt('Add directory:', 'add')
            return
        if i is None:
            self.message = ('move down to the runs first', 'dim')
            return
        offset = len(self.rows) - len(self.entries)
        if k == 'x':
            path = self.entries.pop(i)[0]
            self.message = ('removed #%d %s (its folder is not touched)'
                            % (i + 1, self._show(path)), 'dim')
            self.focus = min(self.focus, len(self.rows) - 1)
        elif k in ('u', 'd'):
            j = i + (-1 if k == 'u' else 1)
            if 0 <= j < len(self.entries):
                self.entries[i], self.entries[j] = self.entries[j], self.entries[i]
                self.focus = offset + j

    def _show(self, path):
        base = self.base + os.sep
        return path[len(base):] if path.startswith(base) else path

    def _prompt_key(self, k):
        from .qapp import complete_path
        p = self.prompt
        if k in ('esc', 'ctrl-c'):
            self.prompt = None
            self.message = ('nothing added', 'dim')
        elif k == 'enter':
            self.prompt = None
            text = p.text.strip()
            if text:
                self._add(text)
        elif k == 'backspace':
            p.text = p.text[:-1]
        elif k == 'tab':
            p.text = complete_path(p.text, self.base)
        elif k == 'space':
            p.text += ' '
        elif len(k) == 1:
            p.text += k

    def _add(self, text):
        path = runlist.resolve_path(text, self.base)
        if any(e[0] == path for e in self.entries):
            self.message = ('%s is already in the list' % self._show(path), 'warn')
            return
        if not os.path.isdir(path):
            self.message = ('no such directory: %s' % path, 'bad')
            return
        run = self.focused_run()
        at = len(self.entries) if run is None else run + 1
        self.entries.insert(at, [path, False, False])
        self.focus = len(self.rows) - len(self.entries) + at
        chk = self.check(at)
        if chk is not None and not chk.ok:
            self.message = ('added #%d, but it cannot start: %s'
                            % (at + 1, '; '.join(chk.problems)), 'bad')
        else:
            self.message = ('added #%d %s' % (at + 1, self._show(path)), 'good')

    def _finish(self):
        problems = self.problems()
        if problems:
            self.message = ('cannot %s: %s' % ('start' if self.mode == 'start' else 'save',
                                               '; '.join(problems)), 'bad')
            return
        self._confirm_busy()

    def _confirm_busy(self):
        busy = self.busy_selected()
        if busy:
            lines = [s.describe() for s in busy]
            lines += ['', 'The next run waits until %s free.' % (
                'it is' if len(busy) == 1 else 'they are')]
            self.popup = Popup('busy-ok', 'Busy node%s selected' % ('s' if len(busy) > 1 else ''),
                               lines, yes='go on', no='back')
            return
        self._confirm_results()

    def _confirm_results(self):
        results = self.summary()['results'] if self.mode == 'start' else []
        if results:
            n = len(results)
            names = ', '.join('#%d' % (i + 1) for i in results[:8]) + \
                (', ...' if n > 8 else '')
            files = sum(len(self.check(i).results) for i in results)
            self.popup = Popup('start', 'Delete existing results?',
                               ['%d run%s ha%s d3plot results (%d file%s) that the'
                                % (n, '' if n == 1 else 's', 's' if n == 1 else 've',
                                   files, '' if files == 1 else 's'),
                                'cleanup will DELETE when %s: %s'
                                % ('it starts' if n == 1 else 'they start', names),
                                '', 'Turn Clean off, or remove those runs (x), to keep them.'],
                               style='bad', yes='delete them and start', no='back')
            return
        self.result = 'start' if self.mode == 'start' else 'save'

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
        if k not in ('y', 'Y') or not popup.action:
            return
        if popup.action == 'quit':
            self.result = 'quit'
        elif popup.action == 'busy-ok':
            self._confirm_results()
        elif popup.action == 'start':
            self.result = 'start'


# ---------------------------------------------------------------------------
# layout
# ---------------------------------------------------------------------------

def _label(text, focused):
    return [(' ', 'normal'), ('%-*s' % (LABEL_W - 1, text), 'title' if focused else 'dim')]


def _cursor(focused):
    return ('>' if focused else ' ', 'title')


def node_cells(form, width):
    """The node row(s): '[x] n005 free' cells, as many per line as fit."""
    focus = form.focused()
    per_line = max(1, (width - LABEL_W - 2) // (NODE_W + 1))
    lines, cur = [], []
    for node in sitecfg.NODES:
        st = form.statuses.get(node)
        if st is None:
            info, style = ('...' if form.checking or not form.checked_at else '?'), 'dim'
        elif st.state == cluster.FREE:
            info, style = 'free', 'good'
        elif st.state == cluster.BUSY:
            info, style = 'busy', 'warn'
        else:
            info, style = 'down', 'bad'
        on = node in form.nodes
        box = '[x]' if on else '[ ]'
        cell = [('>' if node == focus else ' ', 'title'),
                (box, 'focus' if node == focus else 'normal'),
                (' %s ' % sitecfg.hostname(node), 'normal'), ('%-*s' % (NODE_W - 10, info),
                                                              style)]
        cur.append(cell)
        if len(cur) == per_line:
            lines.append(cur)
            cur = []
    if cur:
        lines.append(cur)
    rows = []
    for i, cells in enumerate(lines):
        row = _label('Nodes' if i == 0 else '', focus in sitecfg.NODES)
        for c in cells:
            row += c
        rows.append(row)
    return rows


def node_detail(form, width):
    focus = form.focused()
    n = len(form.nodes)
    ranks = '%d node%s, %d ranks' % (n, '' if n == 1 else 's', n * sitecfg.PPN) if n else \
        'no nodes selected'
    segs = [(ranks, 'normal' if n else 'bad')]
    if form.check_error:
        segs.append(('   node check failed: %s' % form.check_error, 'bad'))
    elif form.checking:
        segs.append(('   checking the nodes over ssh...', 'dim'))
    elif form.checked_at:
        segs.append(('   checked %s (R = again)' % time.strftime(
            '%H:%M:%S', time.localtime(form.checked_at)), 'dim'))
    st = form.statuses.get(focus) if focus in sitecfg.NODES else None
    if st is not None and st.state != cluster.FREE:
        segs.append(('   ' + st.describe(), 'warn' if st.state == cluster.BUSY else 'bad'))
    return [(' ' * (LABEL_W + 1), 'normal')] + segs


def setting_rows(form, width):
    focus = form.focused()
    rows = []
    try:
        version = form.reg.get(form.version)
        vinfo = [('%-7s' % version.key, 'focus' if focus == VERSION else 'normal'),
                 ('  %s' % version.label, 'normal')]
    except SparkError:
        version = None
        vinfo = [(form.version, 'bad'), ('  not in the registry', 'bad')]
    if focus == VERSION:
        vinfo.append(('     Left/Right or Space = list', 'dim'))
    rows.append(_label('Version', focus == VERSION) + [_cursor(focus == VERSION)] + vinfo)

    mem = form.memory()
    mtext = form.memory_text + ('_' if focus == MEMORY else '')
    minfo = [(mtext, 'focus' if focus == MEMORY else 'normal'), (' Mwords', 'normal')]
    if mem is None:
        minfo.append(('   must be above 0', 'bad'))
    elif version is not None:
        minfo.append(('   = %s GB per rank, %s GB per node (%s)'
                      % (_gb(gigabytes(mem, version)),
                         _gb(gigabytes(mem, version, sitecfg.PPN)), version.precision), 'dim'))
    rows.append(_label('Memory', focus == MEMORY) + [_cursor(focus == MEMORY)] + minfo)

    s = form.summary() if form.settings() is not None else None
    if not form.cleand:
        cinfo = [('keeps the old results in every run', 'dim')]
    elif s and s['results']:
        n = len(s['results'])
        cinfo = [('%d run%s ha%s d3plot results that will be deleted'
                  % (n, '' if n == 1 else 's', 's' if n == 1 else 've'), 'warn')]
    else:
        cinfo = [('deletes old LS-DYNA output in each run (restarts skip it)', 'dim')]
    rows.append(_label('Clean', focus == CLEAND) +
                [_cursor(focus == CLEAND), ('[x]' if form.cleand else '[ ]',
                                            'focus' if focus == CLEAND else 'normal'),
                 (' ', 'normal')] + cinfo)

    if s is None:
        rows.append(_label('Runs', False) + [(' %d run%s' % (len(form.entries), '' if len(
            form.entries) == 1 else 's'), 'normal')])
    else:
        parts = []
        if s['no_cfg']:
            parts.append(('%d without runjob.cfg' % s['no_cfg'], 'normal'))
        if s['n_differ']:
            parts.append(('%d differ%s' % (s['n_differ'], ' (%s)' % ', '.join(s['differ'])
                                           if s['differ'] else ''), 'warn'))
        if s['bad']:
            parts.append(('%d cannot start' % len(s['bad']), 'bad'))
        segs = [(' %d run%s' % (s['runs'], '' if s['runs'] == 1 else 's'), 'title')]
        for text, style in parts:
            segs += [(', ', 'normal'), (text, style)]
        if s['no_cfg'] or s['n_differ']:
            segs.append(('   their runjob.cfg gets these settings when they start', 'dim'))
        rows.append(_label('Runs', False) + segs)
    return rows


def run_rows(form, height, width):
    n = len(form.entries)
    run = form.focused_run()
    body = max(1, height - 1)
    if run is not None:
        if run < form.top:
            form.top = run
        elif run >= form.top + body:
            form.top = run - body + 1
    form.top = max(0, min(form.top, max(0, n - body)))
    num_w = max(2, len('%d' % n))
    longest = max([len(form._show(e[0])) for e in form.entries] or [4])
    path_w = max(12, min(48, longest + 2, (width - num_w - 14) // 2))
    note_w = max(10, width - num_w - path_w - 14)
    rows = [[('  %*s  %s  %-*s  %s' % (num_w, '#', 'R I', path_w, 'Path', 'Check'), 'dim')]]
    for i in range(form.top, min(n, form.top + body)):
        path, restart, infmak = form.entries[i]
        chk = form.check(i)
        if chk is None:
            note, style = '', 'dim'
        elif not chk.ok:
            note, style = '! ' + '; '.join(chk.problems), 'bad'
        elif restart:
            note, style = 'restart from d3dump01 (no cleanup); ' + chk.cfg_note, 'dim'
        elif chk.results:
            note, style = ('cleanup deletes %d d3plot file%s; %s'
                           % (len(chk.results), '' if len(chk.results) == 1 else 's',
                              chk.cfg_note), 'warn')
        else:
            note, style = chk.cfg_note, 'dim'
        shown = form._show(path)
        if len(shown) > path_w:
            shown = '...' + shown[-(path_w - 3):]
        if len(note) > note_w:
            note = note[:note_w - 3] + '...'
        sel = i == run
        rows.append([('>' if sel else ' ', 'title'),
                     (' %*d  ' % (num_w, i + 1), 'focus' if sel else 'normal'),
                     ('%s %s' % ('R' if restart else '.', 'I' if infmak else '.'), 'normal'),
                     ('  %-*s' % (path_w, shown), 'focus' if sel else 'normal'),
                     ('  ' + note, style)])
    if not n:
        rows.append([('   no runs: a adds one', 'dim')])
    return rows


def header(form, width):
    left = ' spark rl  ' if form.mode == 'start' else ' queue settings  '
    right = ' %s ' % ('(edited)' if form.dirty() else '')
    path = form.runlist
    room = width - len(left) - len(right)
    if len(path) > room:
        path = '...' + path[-(room - 3):]
    return _pad(_fit([(left, 'title'), (path, 'bar'), (' ' * max(0, room - len(path)), 'bar'),
                      (right, 'bar')], width), width, 'bar')


def footer(form, width):
    if form.prompt is not None:
        keys = [(' Enter', 'key'), (' add  ', 'bar'), ('Tab', 'key'), (' complete  ', 'bar'),
                ('Esc', 'key'), (' cancel ', 'bar')]
        return _pad(_fit(keys, width), width, 'bar')
    keys = [(' Enter', 'key'), (' start  ' if form.mode == 'start' else ' save  ', 'bar'),
            ('q', 'key'), (' leave  ', 'bar')]
    if form.focused_run() is None:
        keys += [('Space', 'key'), (' change  ', 'bar'), ('Up/Dn', 'key'), (' move  ', 'bar'),
                 ('R', 'key'), (' recheck ', 'bar')]
    else:
        keys += [('r', 'key'), ('/', 'bar'), ('i', 'key'), (' restart/infmak  ', 'bar'),
                 ('l', 'key'), (' load its cfg  ', 'bar')]
        if form.mode == 'start':
            keys += [('u', 'key'), ('/', 'bar'), ('d', 'key'), (' move  ', 'bar'),
                     ('x', 'key'), (' remove  ', 'bar'), ('a', 'key'), (' add ', 'bar')]
    return _pad(_fit(keys, width), width, 'bar')


def message_row(form, width):
    if form.prompt is not None:
        p = form.prompt
        room = width - len(p.label) - 4
        text = p.text if len(p.text) <= room else '...' + p.text[-(room - 3):]
        return _pad(_fit([(' %s ' % p.label, 'title'), (text + '_', 'normal')], width),
                    width, 'normal')
    ui = render.UiState()
    ui.message = form.message
    return render.message_row(ui, width)


def screen(form, width, height, now=None):
    if width < MIN_W or height < MIN_H:
        rows = [[('terminal too small for the queue form (%dx%d); need %dx%d'
                  % (width, height, MIN_W, MIN_H), 'warn')]]
        rows += [[] for _ in range(height - 2)]
        rows.append([(' q leave', 'bar')])
        return [_pad(_fit(r, width), width, 'normal' if i < height - 1 else 'bar')
                for i, r in enumerate(rows[:height])]
    body = [[]] + node_cells(form, width) + [node_detail(form, width)]
    body += setting_rows(form, width)
    body.append([('-' * width, 'dim')])
    table_h = height - 3 - len(body)
    body += run_rows(form, table_h, width)
    body = (body + [[] for _ in range(height - 3)])[:height - 3]
    rows = [header(form, width)]
    rows += [_pad(_fit(r, width), width, 'normal') for r in body]
    rows.append(message_row(form, width))
    rows.append(footer(form, width))
    if isinstance(form.popup, VersionList):
        rows = render.overlay(rows, version_rows(form.popup, width, height), width, height)
    elif form.popup is not None:
        rows = render.overlay(rows, render.popup_rows(form.popup, width), width, height)
    return rows


# ---------------------------------------------------------------------------
# curses
# ---------------------------------------------------------------------------

def form_key(ch):
    import curses
    extra = {curses.KEY_PPAGE: 'pgup', curses.KEY_NPAGE: 'pgdn',
             getattr(curses, 'KEY_F5', -5): 'f5'}
    return extra.get(ch) or key_name(ch)


def run_loop(scr, form):
    """Show the form on an open curses screen until it has a result."""
    import curses
    from . import app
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
        name = form_key(ch)
        if name:
            form.key(name)
    return form.result


def run_form(form, checker_query=None, scr=None):
    """Run the form (in its own curses session unless scr is given), with the
    live node check.  Returns form.result."""
    import curses
    form.checker = NodeChecker(form, query=checker_query)
    form.checker.start()
    try:
        if scr is not None:
            return run_loop(scr, form)
        try:
            curses.wrapper(lambda s: run_loop(s, form))
        except KeyboardInterrupt:
            form.result = 'quit'
        return form.result
    finally:
        form.checker.done = True
        form.checker.now()


def start_form(runlist_path, reg, settings, entries, origin=None, template=None, qdir=None,
               checker_query=None):
    """`spark rl` on a terminal: the form before the queue starts.  Returns
    (settings, [(path, restart, infmak)]) to start with, or None."""
    form = QueueForm(runlist_path, reg, settings, entries, 'start', qdir, origin, template)
    if run_form(form, checker_query) != 'start':
        return None
    return form.settings(), [tuple(e) for e in form.entries]
