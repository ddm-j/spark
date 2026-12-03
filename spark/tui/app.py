# -*- coding: utf-8 -*-
"""Curses front end.  Keys:

  q, Ctrl-C       quit the TUI; the job keeps running
  s               graceful stop (sw1.), or cancel while waiting for nodes
  K               force kill (Ctrl-C twice to mpirun, then license cleanup)
  1 / 2 / Tab     Progress / Output tab
  Up Down PgUp PgDn Home End   scroll the Output tab (End = follow)

s and K open a confirmation popup; y confirms, any other key goes back.
The actions call spark.control.stop / kill, exactly like the CLI.
"""
from __future__ import absolute_import, division, print_function, unicode_literals

import os
import sys
import threading
import time

from .. import control, jobstate, sitecfg
from .._compat import PY2
from ..errors import SparkError
from . import render
from .model import JobView
from .render import OUTPUT, PROGRESS, Popup, UiState

TICK_MS = 250
REDRAW_EVERY = 1.0      # seconds: keeps clocks and heartbeat ages current


def available():
    """True if we can draw a TUI here (else callers fall back to plain follow)."""
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        return False
    if os.environ.get('TERM', '') in ('', 'dumb', 'unknown'):
        return False
    try:
        import curses  # noqa: F401
    except ImportError:
        return False
    return True


# ---------------------------------------------------------------------------
# popups for s / K
# ---------------------------------------------------------------------------

def stop_popup(view):
    st = view.state
    status = st.get('status')
    if not view.active:
        return Popup(None, 'Job already finished', [render.describe_state(view, time.time())[0]],
                     style='dim')
    if view.liveness() == jobstate.LOST:
        return Popup(None, 'Graceful stop not possible',
                     ['The supervisor of this job is gone, so nothing would',
                      'pick up the request.  Use K to kill the job and',
                      'release the license.'], style='bad')
    if status in (jobstate.STARTING, jobstate.WAITING):
        return Popup('cancel', 'Cancel this job?',
                     ['It is still waiting for nodes: nothing has been',
                      'deleted or launched yet.'], yes='cancel the job', no='keep waiting')
    if status == jobstate.STOPPING:
        return Popup(None, 'Already stopping',
                     ['sw1. was written at %s.  LS-DYNA picks it up at its'
                      % render.clock(st.get('stop_requested_at')),
                      'next check (every 100 cycles).  K kills it now.'])
    if status == jobstate.KILLING:
        return Popup(None, 'Already being killed', ['Wait for it to finish.'], style='bad')
    return Popup('stop', 'Stop the job gracefully?',
                 ['Writes sw1. to d3kil.  LS-DYNA writes a restart dump',
                  '(d3dump01) and ends at its next check (every 100',
                  'cycles).  The license is released afterwards.'],
                 yes='stop', no='keep running')


def kill_popup(view):
    if not view.active:
        return Popup(None, 'Job already finished', [render.describe_state(view, time.time())[0]],
                     style='dim')
    lines = ['Sends Ctrl-C twice to mpirun, as at the terminal,',
             'then releases the license.  No restart dump is written.']
    if view.liveness() == jobstate.LOST:
        lines += ['', 'The supervisor is gone: spark kills mpirun itself',
                  '(only works on %s).' % view.state.get('host')]
    elif view.status in (jobstate.STARTING, jobstate.WAITING):
        lines = ['The job is still waiting for nodes; it is cancelled',
                 'and nothing is deleted or launched.']
    return Popup('kill', 'Force kill the job?', lines, style='bad', yes='kill',
                 no='keep running')


# ---------------------------------------------------------------------------
# background actions
# ---------------------------------------------------------------------------

class _Lines(object):
    """File-like object that shows each line the action prints."""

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
                self.ui.message = (line, 'warn')

    def flush(self):
        pass


class Action(threading.Thread):
    def __init__(self, ui, name, fn, must_finish=False):
        threading.Thread.__init__(self)
        self.daemon = True
        self.ui, self.name, self.fn = ui, name, fn
        # True when this process itself does the work (supervisor lost), so
        # quitting the TUI must wait for it; otherwise the supervisor has it
        self.must_finish = must_finish

    def run(self):
        out = _Lines(self.ui)
        try:
            self.fn(out)
        except SparkError as exc:
            self.ui.message = ('%s failed: %s' % (self.name, exc.message), 'bad')
        except Exception as exc:              # never take the TUI down
            self.ui.message = ('%s failed: %s' % (self.name, exc), 'bad')


# ---------------------------------------------------------------------------
# curses helpers (shared with the config form)
# ---------------------------------------------------------------------------

def init_screen(scr):
    """Cursor off, keypad on, colours; returns {style name: curses attr}."""
    import curses
    try:
        curses.curs_set(0)
    except curses.error:
        pass
    scr.keypad(True)
    scr.timeout(TICK_MS)
    color = {}
    if curses.has_colors():
        curses.start_color()
        bg = -1
        try:
            curses.use_default_colors()
        except curses.error:
            bg = curses.COLOR_BLACK
        for i, (name, fg) in enumerate((('green', curses.COLOR_GREEN),
                                        ('yellow', curses.COLOR_YELLOW),
                                        ('red', curses.COLOR_RED),
                                        ('cyan', curses.COLOR_CYAN)), 1):
            curses.init_pair(i, fg, bg)
            color[name] = curses.color_pair(i)
    dim = getattr(curses, 'A_DIM', 0)
    return {
        'normal': curses.A_NORMAL,
        'title': curses.A_BOLD,
        'good': color.get('green', curses.A_BOLD),
        'warn': color.get('yellow', curses.A_BOLD) | curses.A_BOLD,
        'bad': color.get('red', curses.A_BOLD) | curses.A_BOLD,
        'dim': color.get('cyan', dim) if color else dim,
        'bar': curses.A_REVERSE,
        'tab_on': curses.A_BOLD,
        'key': curses.A_REVERSE | curses.A_BOLD,
        'focus': curses.A_REVERSE,
    }


def _size(scr):
    height, width = scr.getmaxyx()
    return width, height


def paint(scr, rows, attrs):
    """Draw rows of (text, style) segments."""
    import curses
    width, height = _size(scr)
    scr.erase()
    for y, row in enumerate(rows[:height]):
        x = 0
        for text, style in row:
            if not text or x >= width:
                continue
            text = text[:width - x]
            try:
                scr.addstr(y, x, text.encode('ascii', 'replace') if PY2 else text,
                           attrs.get(style, 0))
            except curses.error:          # the bottom-right cell
                pass
            x += len(text)
    scr.refresh()


# Home/End escape sequences that terminfo often does not describe (tmux,
# screen, PuTTY, rxvt): ESC [1~ ESC [7~ ESC [H ESC OH / ESC [4~ ESC [8~ ESC [F ESC OF
ESCAPES_HOME = ('[1~', '[7~', '[H', 'OH')
ESCAPES_END = ('[4~', '[8~', '[F', 'OF')


def read_escape(scr):
    """After getch() returned ESC: KEY_HOME / KEY_END for the sequences
    above, 27 for a bare ESC, -2 for anything else."""
    import curses
    seq = ''
    scr.timeout(30)
    try:
        while len(seq) < 6:
            c = scr.getch()
            if c == -1:
                break
            seq += chr(c) if 0 <= c < 256 else ''
            if seq[-1:].isalpha() or seq[-1:] == '~':
                break
    finally:
        scr.timeout(TICK_MS)
    if seq in ESCAPES_HOME:
        return curses.KEY_HOME
    if seq in ESCAPES_END:
        return curses.KEY_END
    return 27 if not seq else -2          # bare ESC / unknown sequence


# ---------------------------------------------------------------------------
# curses
# ---------------------------------------------------------------------------

class App(object):
    def __init__(self, run_dir, settings=None):
        self.run_dir = run_dir
        self.settings = settings or sitecfg.load_settings()
        self.view = JobView(run_dir, self.settings)
        self.ui = UiState()
        self.action = None
        self.attrs = {}

    def _setup(self, scr):
        self.attrs = init_screen(scr)

    def draw(self, scr):
        paint(scr, render.screen(self.view, self.ui, *_size(scr)), self.attrs)

    def main(self, scr):
        import curses
        self._setup(scr)
        self.view.refresh()
        last_draw = 0.0
        dirty = True
        while True:
            now = time.time()
            if dirty or now - last_draw >= REDRAW_EVERY or self.view.loading:
                self.draw(scr)
                last_draw, dirty = now, False
            try:
                ch = scr.getch()
            except KeyboardInterrupt:
                return
            if ch == -1:
                dirty = self.view.refresh() or dirty
                continue
            if ch == 27:
                ch = self._escape(scr)
            if ch == curses.KEY_RESIZE:
                scr.clear()
                dirty = True
                continue
            if self.key(ch) == 'quit':
                return
            self.view.refresh()
            dirty = True

    def _escape(self, scr):
        return read_escape(scr)

    def key(self, ch):
        import curses
        ui = self.ui
        if ui.popup is not None:
            popup, ui.popup = ui.popup, None
            if popup.action and ch in (ord('y'), ord('Y')):
                self.start_action(popup.action)
            elif popup.action:
                ui.message = ('nothing done', 'dim')
            return None
        if ch in (ord('q'), ord('Q'), 3):
            return 'quit'
        if ch == ord('s'):
            ui.popup = stop_popup(self.view)
        elif ch == ord('K'):
            ui.popup = kill_popup(self.view)
        elif ch == ord('k'):
            ui.message = ('force kill is a capital K (shift-k)', 'dim')
        elif ch == ord('1'):
            ui.tab = PROGRESS
        elif ch == ord('2'):
            ui.tab = OUTPUT
        elif ch in (9, curses.KEY_BTAB, curses.KEY_LEFT, curses.KEY_RIGHT):
            ui.tab = OUTPUT if ui.tab == PROGRESS else PROGRESS
        elif ui.tab == OUTPUT:
            # tmux, screen and PuTTY send Home/End as ESC[1~ / ESC[4~, which
            # xterm's terminfo calls KEY_FIND / KEY_SELECT
            HOME_KEYS = (curses.KEY_HOME, curses.KEY_FIND, getattr(curses, 'KEY_A1', -2),
                         ord('g'))
            END_KEYS = (curses.KEY_END, curses.KEY_SELECT, curses.KEY_LL,
                        getattr(curses, 'KEY_C1', -2), ord('G'))
            page = max(1, self._height() - 5)
            if ch == curses.KEY_UP:
                ui.scroll += 1
            elif ch == curses.KEY_DOWN:
                ui.scroll -= 1
            elif ch == curses.KEY_PPAGE:
                ui.scroll += page
            elif ch == curses.KEY_NPAGE:
                ui.scroll -= page
            elif ch in HOME_KEYS:
                ui.scroll = 1 << 30
            elif ch in END_KEYS:
                ui.scroll = 0
            ui.scroll = max(0, ui.scroll)
        return None

    def _height(self):
        try:
            import curses
            return curses.LINES
        except Exception:
            return 24

    def start_action(self, action):
        if self.action is not None and self.action.is_alive():
            self.ui.message = ('still working on the previous request', 'warn')
            return
        run_dir, settings = self.run_dir, self.settings
        must_finish = False
        if action in ('stop', 'cancel'):
            fn = lambda out: control.stop(run_dir, assume_yes=True, out=out)
            self.ui.message = ('stop requested...', 'warn')
        else:
            fn = lambda out: control.kill(run_dir, assume_yes=True, out=out, settings=settings)
            self.ui.message = ('kill requested...', 'bad')
            must_finish = self.view.liveness() == jobstate.LOST
        self.action = Action(self.ui, action, fn, must_finish)
        self.action.start()


def _pending(run_dir):
    try:
        return [n for n in os.listdir(jobstate.path(run_dir, 'requests')) if n.endswith('.json')]
    except OSError:
        return []


def _wait_requests_taken(run_dir):
    """Before leaving, make sure the supervisor has picked up our request
    (it then finishes the stop/kill on its own)."""
    deadline = time.time() + control.ACK_TIMEOUT
    while time.time() < deadline and _pending(run_dir):
        time.sleep(0.1)


def run(run_dir, out=sys.stdout):
    """Show the TUI for the job in run_dir until the user quits."""
    import curses
    if not jobstate.read_state(run_dir):
        raise SparkError('no spark job in %s' % run_dir)
    app = App(run_dir)
    try:
        curses.wrapper(app.main)
    except KeyboardInterrupt:
        pass
    if app.action is not None and app.action.is_alive():
        if app.action.must_finish:
            out.write('spark: finishing the %s (the supervisor is gone)...\n' % app.action.name)
            out.flush()
            app.action.join()
        else:
            _wait_requests_taken(run_dir)
    state = jobstate.read_state(run_dir) or {}
    if state.get('status') in jobstate.ACTIVE:
        out.write('spark: left job %s running (%s).  "spark attach" to return.\n'
                  % (state.get('job_id'), state.get('status')))
    else:
        out.write('spark: job %s %s\n' % (state.get('job_id'),
                                          render.describe_state(app.view, time.time())[0]))
    out.flush()
    return 0
