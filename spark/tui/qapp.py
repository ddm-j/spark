# -*- coding: utf-8 -*-
"""Curses front end of the queue view (docs/RUNLIST.md section 8.3).  Keys:

  q, Ctrl-C        close the view; the queue keeps going
  Up Down PgUp PgDn Home End   select a run
  Enter            the job view of the selected run (q there comes back)
  p                pause / resume the queue
  s / K            stop (sw1.) / force kill the selected running job (or the
                   only one); the queue goes on
  H                halt: stop every running job and pause the queue
  u / d            move the selected run up / down (runs not started only)
  a                add a directory after the selected run (path prompt)
  x                remove the selected run (not started only)
  r / i            toggle restart / infmak of the selected run
  n                nodes of the selected run (not started only): on nodes of
                   its own it goes alongside the others
  c                the queue form: settings (and flags) for the runs not started

s, K, H and x ask first (y confirms).  Every change goes through the same
code as the CLI (spark.control, spark.qcontrol), in a background thread.
"""
from __future__ import absolute_import, division, print_function, unicode_literals

import os
import sys
import time

from .. import control, jobstate, qcontrol, qstate, sitecfg
from ..errors import SparkError
from . import app, qrender
from .app import Action, init_screen, paint, read_escape
from .qmodel import QueueView
from .qrender import Prompt, QueueUi
from .render import Popup

REDRAW_EVERY = 1.0


class _Lines(object):
    """Shows each line an action prints; refusals in red."""

    def __init__(self, ui):
        self.ui = ui
        self.buf = ''

    def write(self, text):
        self.buf += text
        while '\n' in self.buf:
            line, self.buf = self.buf.split('\n', 1)
            if line.strip():
                if line.startswith('spark: '):
                    line = line[len('spark: '):]
                self.ui.message = (line, 'bad' if line.startswith('refused') else 'warn')

    def flush(self):
        pass


class QueueAction(Action):
    def run(self):
        out = _Lines(self.ui)
        try:
            self.fn(out)
        except SparkError as exc:
            self.ui.message = ('%s failed: %s' % (self.name, exc.message), 'bad')
        except Exception as exc:              # never take the view down
            self.ui.message = ('%s failed: %s' % (self.name, exc), 'bad')


def complete_path(text, base):
    """Tab completion of a directory path (relative to base)."""
    expanded = os.path.expanduser(text)
    full = expanded if os.path.isabs(expanded) else os.path.join(base, expanded)
    head, tail = os.path.split(full)
    try:
        names = sorted(n for n in os.listdir(head or '/')
                       if n.startswith(tail) and os.path.isdir(os.path.join(head, n))
                       and not n.startswith('.'))
    except OSError:
        return text
    if not names:
        return text
    common = os.path.commonprefix(names)
    done = common + ('/' if len(names) == 1 else '')
    return text[:len(text) - len(tail)] + done


class QueueApp(object):
    def __init__(self, qdir, settings=None):
        self.qdir = qdir
        self.settings = settings or sitecfg.load_settings()
        self.qv = QueueView(qdir, self.settings)
        self.ui = QueueUi()
        self.action = None
        self.attrs = {}
        self.scr = None
        self.open_job = None          # run dir to open in the job view
        self.popup_data = None        # request data for the open popup's action
        self.open_form = False        # open the queue form next
        self.open_nodes = None        # entry whose nodes to pick next

    # -- loop ----------------------------------------------------------------
    def draw(self, scr):
        height, width = scr.getmaxyx()
        paint(scr, qrender.screen(self.qv, self.ui, width, height), self.attrs)

    def main(self, scr):
        import curses
        self.scr = scr
        self.attrs = init_screen(scr)
        self.qv.refresh()
        self._select_current()
        last_draw, dirty = 0.0, True
        while True:
            now = time.time()
            if dirty or now - last_draw >= REDRAW_EVERY:
                self.draw(scr)
                last_draw, dirty = now, False
            try:
                ch = scr.getch()
            except KeyboardInterrupt:
                return
            if ch == -1:
                dirty = self.qv.refresh() or dirty
                if self.ui.follow:
                    self._select_current()
                continue
            if ch == 27:
                ch = read_escape(scr)
            if ch == curses.KEY_RESIZE:
                scr.clear()
                dirty = True
                continue
            if self.key(ch) == 'quit':
                return
            if self.open_job:
                run_dir, self.open_job = self.open_job, None
                self.job_view(scr, run_dir)
            if self.open_form:
                self.open_form = False
                self.settings_form(scr)
            if self.open_nodes is not None:
                entry, self.open_nodes = self.open_nodes, None
                self.pick_nodes(scr, entry)
            self.qv.refresh()
            dirty = True

    def job_view(self, scr, run_dir):
        """The job view in the same terminal; its q comes back here."""
        job = app.App(run_dir, self.settings)
        try:
            job.main(scr)
        except KeyboardInterrupt:
            pass
        self.attrs = init_screen(scr)
        scr.clear()

    def settings_form(self, scr):
        """The queue form for the runs not started yet; saving sends the
        changed settings and flags to the runner."""
        from .. import registry, runlist
        from .qform import QueueForm, run_form
        q = self.qv.queue
        pending = [e for e in self.qv.entries if e.get('status') == qstate.PENDING]
        reg = registry.load()
        form = QueueForm(q['runlist'], reg, q['settings'],
                         [(e['path'], e.get('restart', False), e.get('infmak', False))
                          for e in pending], mode='edit', qdir=self.qdir,
                         template=runlist.template_path(reg))
        form.message = ('settings for the %d run%s not started yet; Enter saves'
                        % (len(pending), '' if len(pending) == 1 else 's'), 'dim')
        result = run_form(form, scr=scr)
        self.attrs = init_screen(scr)
        scr.clear()
        if result != 'save':
            self.ui.message = ('settings unchanged', 'dim')
            return
        requests = []
        new = form.settings()
        if new != q['settings']:
            requests.append(('settings', new))
        for (path, restart, infmak), (_, r0, i0) in zip(form.entries, form.start_entries):
            if (restart, infmak) != (r0, i0):
                requests.append(('flags', {'entry': path, 'restart': restart,
                                           'infmak': infmak}))
        if not requests:
            self.ui.message = ('nothing changed', 'dim')
            return
        qdir = self.qdir

        def send(out):
            for action, data in requests:
                if qcontrol.request(qdir, action, out=out, **data):
                    return

        self.ui.message = ('saving...', 'warn')
        self.action = QueueAction(self.ui, 'settings', send)
        self.action.start()

    def pick_nodes(self, scr, entry):
        """Nodes of one run; saving sends them to the runner."""
        from . import qnodes
        number = self.qv.entries.index(entry) + 1 if entry in self.qv.entries else 0
        picker = qnodes.NodePicker(self.qv.queue, entry, number)
        result = qnodes.run(scr, picker)
        self.attrs = init_screen(scr)
        scr.clear()
        if result != 'save':
            self.ui.message = ('nodes unchanged', 'dim')
            return
        self.do('nodes', entry=entry['path'], nodes=picker.chosen())

    def _select_current(self):
        cur = self.qv.current_entry()
        if cur is not None:
            self.ui.selected = self.qv.entries.index(cur)
        else:
            pending = [i for i, e in enumerate(self.qv.entries)
                       if e.get('status') == qstate.PENDING]
            self.ui.selected = pending[0] if pending else max(0, len(self.qv.entries) - 1)

    # -- keys ------------------------------------------------------------------
    def selected(self):
        entries = self.qv.entries
        if not entries:
            return None
        return entries[max(0, min(self.ui.selected, len(entries) - 1))]

    def key(self, ch):
        import curses
        ui = self.ui
        if ui.prompt is not None:
            return self.prompt_key(ch)
        if ui.popup is not None:
            popup, ui.popup = ui.popup, None
            if popup.action and ch in (ord('y'), ord('Y')):
                self.do(popup.action, **(self.popup_data or {}))
            elif popup.alt and ch == ord(popup.alt[0]):
                self.do(popup.action, **popup.alt[2])
            elif popup.action:
                ui.message = ('nothing done', 'dim')
            return None
        if ch in (ord('q'), ord('Q'), 3):
            return 'quit'
        page = max(1, self._height() - 12)
        n = len(self.qv.entries)
        if ch in (curses.KEY_UP, curses.KEY_DOWN, curses.KEY_PPAGE, curses.KEY_NPAGE,
                  curses.KEY_HOME, curses.KEY_FIND, curses.KEY_END, curses.KEY_SELECT,
                  ord('g'), ord('G')):
            ui.follow = False
        if ch == curses.KEY_UP:
            ui.selected = max(0, ui.selected - 1)
        elif ch == curses.KEY_DOWN:
            ui.selected = min(max(0, n - 1), ui.selected + 1)
        elif ch == curses.KEY_PPAGE:
            ui.selected = max(0, ui.selected - page)
        elif ch == curses.KEY_NPAGE:
            ui.selected = min(max(0, n - 1), ui.selected + page)
        elif ch in (curses.KEY_HOME, curses.KEY_FIND, ord('g')):
            ui.selected = 0
        elif ch in (curses.KEY_END, curses.KEY_SELECT, ord('G')):
            ui.selected = max(0, n - 1)
        elif ch in (10, 13, curses.KEY_ENTER):
            self.enter()
        elif ch == ord('k'):
            ui.message = ('force kill is a capital K (shift-k)', 'dim')
        elif ch in (ord('p'), ord('s'), ord('K'), ord('H'), ord('u'), ord('d'), ord('a'),
                    ord('x'), ord('r'), ord('i'), ord('c'), ord('E'), ord('n')):
            self.edit_key(chr(ch))
        return None

    def _height(self):
        try:
            import curses
            return curses.LINES
        except Exception:
            return 24

    def enter(self):
        e = self.selected()
        if e is None:
            return
        if not e.get('job_id') or not jobstate.read_state(e['path']):
            self.ui.message = ('#%d has not run yet' % (self.ui.selected + 1), 'dim')
            return
        state = jobstate.read_state(e['path']) or {}
        if state.get('job_id') != e.get('job_id'):
            self.ui.message = ('showing the newer job %s in %s' % (state.get('job_id'),
                                                                  e['path']), 'warn')
        self.open_job = e['path']

    def edit_key(self, k):
        ui, qv = self.ui, self.qv
        if not qv.live():
            ui.message = ('the queue is %s; "spark rl --resume" continues it'
                          % qstate.describe(qv.queue)
                          if not qv.runner_lost() else
                          'the queue runner is gone; "spark rl --resume" restarts it',
                          'warn')
            return
        running = qv.running()
        sel = self.selected()
        self.popup_data = None
        if k == 'p':
            self.do('resume' if qv.queue.get('paused') else 'pause')
        elif k == 'c':
            if self.action is not None and self.action.is_alive():
                ui.message = ('still working on the previous request', 'warn')
            else:
                self.open_form = True
        elif k == 'E':
            if running:
                ui.message = ('%s still going: halt first (H), then end the queue (E)'
                              % ('run #%d is' % (qv.entries.index(running[0]) + 1)
                                 if len(running) == 1 else '%d runs are' % len(running)),
                              'warn')
                return
            left = sum(1 for e in qv.entries if e.get('status') == qstate.PENDING)
            ui.popup = Popup('end', 'End the queue?',
                             ['%d run%s not started stay%s pending:' % (
                                  left, '' if left == 1 else 's', 's' if left == 1 else ''),
                              '"spark rl --resume" continues them, and "spark rl"',
                              'starts a new queue from the runlist.'],
                             yes='end the queue', no='go back')
        elif k in ('s', 'K', 'H'):
            if not running:
                ui.message = ('no run is going', 'dim')
                return
            cur = sel if sel in running else (running[0] if len(running) == 1 else None)
            if cur is None and k != 'H':
                ui.message = ('%d runs are going: select the one to %s (Up/Down)'
                              % (len(running), 'stop' if k == 's' else 'kill'), 'warn')
                return
            if cur is not None:
                n = qv.entries.index(cur) + 1
                self.popup_data = {'run_dir': cur['path']}
            if k == 's':
                ui.popup = Popup('stop', 'Stop run #%d gracefully?' % n,
                                 [cur['path'], '',
                                  'Writes sw1. to d3kil.  The queue goes on with the',
                                  'next run when this one ends.  (H also pauses it.)'],
                                 yes='stop this run', no='keep running')
            elif k == 'K':
                ui.popup = Popup('kill', 'Force kill run #%d?' % n,
                                 [cur['path'], '',
                                  'Ctrl-C twice to mpirun, then license release; no',
                                  'restart dump.  The queue goes on with the next run.'],
                                 style='bad', yes='kill this run', no='keep running')
            else:
                self.popup_data = None
                what = ('run #%d' % (qv.entries.index(running[0]) + 1) if len(running) == 1
                        else 'the %d running runs' % len(running))
                ui.popup = Popup('halt', 'Halt the queue?',
                                 ['Stops %s and pauses the queue: nothing else' % what,
                                  'starts until you resume it (p) or end it (E).', '',
                                  'y  stop gracefully (sw1., writes a restart dump)',
                                  'K  kill now (no restart dump)'],
                                 yes='stop', no='go back',
                                 alt=('K', 'kill', {'kill': True}))
        elif k == 'a':
            ui.prompt = Prompt('Add directory:', 'add')
        elif sel is None:
            return
        elif sel.get('status') != qstate.PENDING:
            ui.message = ('#%d has %s; only runs that have not started can change'
                          % (ui.selected + 1, 'started' if sel.get('status') ==
                             qstate.E_RUNNING else 'run'), 'dim')
        elif k in ('u', 'd'):
            to = ui.selected + (0 if k == 'u' else 2)       # 1-based target
            if to < qv.first_movable() + 1 or to > len(qv.entries):
                ui.message = ('cannot move it further %s' % ('up' if k == 'u' else 'down'),
                              'dim')
                return
            ui.selected, ui.follow = to - 1, False
            self.do('mv', entry=sel['path'], to=to)
        elif k == 'x':
            ui.popup = Popup('rm', 'Remove run #%d from the queue?' % (ui.selected + 1),
                             [sel['path'], '', 'Its folder is not touched.'],
                             yes='remove', no='keep it')
            self.popup_data = {'entry': sel['path']}
        elif k == 'r':
            self.do('flags', entry=sel['path'], restart=not sel.get('restart'))
        elif k == 'i':
            self.do('flags', entry=sel['path'], infmak=not sel.get('infmak'))
        elif k == 'n':
            if self.action is not None and self.action.is_alive():
                ui.message = ('still working on the previous request', 'warn')
            else:
                self.open_nodes = sel

    def prompt_key(self, ch):
        import curses
        p = self.ui.prompt
        if ch in (27, 3):
            self.ui.prompt = None
            self.ui.message = ('nothing added', 'dim')
        elif ch in (10, 13, curses.KEY_ENTER):
            self.ui.prompt = None
            text = p.text.strip()
            if text:
                at = max(self.ui.selected + 2, self.qv.first_movable() + 1)
                self.do('add', path=text, at=at)
        elif ch in (curses.KEY_BACKSPACE, 127, 8):
            p.text = p.text[:-1]
        elif ch == 9:
            p.text = complete_path(p.text, os.path.dirname(self.qv.queue.get('runlist', '/')))
        elif 32 <= ch < 127:
            p.text += chr(ch)
        return None

    # -- actions -----------------------------------------------------------------
    def do(self, action, **data):
        if self.action is not None and self.action.is_alive():
            self.ui.message = ('still working on the previous request', 'warn')
            return
        qdir, settings = self.qdir, self.settings
        if action in ('stop', 'kill'):
            run_dir = data.get('run_dir')
            if run_dir is None:
                cur = self.qv.current_entry()
                if cur is None:
                    self.ui.message = ('no run is going', 'dim')
                    return
                run_dir = cur['path']
            if action == 'stop':
                fn = lambda out: control.stop(run_dir, assume_yes=True, out=out)
            else:
                fn = lambda out: control.kill(run_dir, assume_yes=True, out=out,
                                              settings=settings)
        else:
            fn = lambda out: qcontrol.request(qdir, action, out=out, **data)
        self.ui.message = ('%s requested...' % action, 'warn')
        self.action = QueueAction(self.ui, action, fn)
        self.action.start()


def run(qdir, out=sys.stdout):
    import curses
    if not qstate.read_queue(qdir):
        raise SparkError('cannot read the queue in %s' % qdir)
    view = QueueApp(qdir)
    try:
        curses.wrapper(view.main)
    except KeyboardInterrupt:
        pass
    if view.action is not None and view.action.is_alive():
        view.action.join(qcontrol.ACK_TIMEOUT)
    queue = qstate.read_queue(qdir) or {}
    if queue.get('status') in qstate.ACTIVE:
        out.write('spark: left queue %s %s.  "spark queue" to return.\n'
                  % (queue.get('queue_id'), qcontrol.state_line(queue)))
    else:
        out.write('spark: queue %s %s; %s\n' % (queue.get('queue_id'), qstate.describe(queue),
                                                qstate.summary(queue)))
    out.flush()
    return 0
