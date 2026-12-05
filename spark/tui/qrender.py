# -*- coding: utf-8 -*-
"""Queue view layout as pure functions (docs/RUNLIST.md section 8.3).

Same conventions as render.py: a screen is a list of rows of (text, style)
segments, plain ASCII, each row exactly `width` wide.
"""
from __future__ import absolute_import, division, print_function, unicode_literals

import os
import time

from .. import datarate, jobstate, qstate
from ..runlist import describe_settings, flag_marks
from . import render
from .render import _fit, _pad, bar, duration, overlay, popup_rows, sci

MIN_W, MIN_H = 60, 16
LABEL_W = 12


class QueueUi(object):
    """What the user is looking at in the queue view."""

    def __init__(self):
        self.selected = 0             # index into the entries
        self.follow = True            # keep the current run selected
        self.top = 0                  # first entry shown
        self.popup = None             # render.Popup
        self.message = None           # (text, style)
        self.prompt = None            # Prompt while typing a path


class Prompt(object):
    def __init__(self, label, action, text=''):
        self.label = label
        self.action = action          # what Enter does with the text
        self.text = text


STATUS_STYLE = {'ok': 'good', 'FAIL': 'bad', 'skip': 'warn', 'run': 'title', '.': 'dim'}


def show_path(qv, path):
    """Paths under the runlist's folder relative to it (as in the file)."""
    base = os.path.dirname(qv.queue.get('runlist') or '') + os.sep
    return path[len(base):] if base != os.sep and path.startswith(base) else path


def _field(label, segments):
    return [(' %-*s' % (LABEL_W - 1, label), 'dim')] + segments


def state_text(qv):
    """(text, style) for the queue state in the header."""
    q = qv.queue
    if qv.runner_lost():
        return 'runner lost: spark rl --resume', 'bad'
    status = q.get('status')
    if status == qstate.FAILED:
        return 'FAILED: %s' % (q.get('reason') or '?'), 'bad'
    if status == qstate.FINISHED:
        return qstate.describe(q), 'dim'
    n = len(qv.running())
    if q.get('paused'):
        if n:
            return ('pausing after %s' % ('this run' if n == 1 else 'the %d runs going' % n),
                    'warn')
        return 'paused', 'warn'
    if q.get('node_failure'):
        return '%s; %s' % (status, q['node_failure']), 'warn'
    return status or '?', 'good'


def header(qv, width):
    entries = qv.entries
    done = sum(1 for e in entries if e.get('status') not in (qstate.PENDING, qstate.E_RUNNING))
    left = ' spark queue  %s ' % qv.queue.get('runlist', '?')
    state, style = state_text(qv)
    right = '  %s   %d of %d ' % (state, done, len(entries))
    room = width - len(right)
    if len(left) > room:
        left = left[:max(0, room - 4)] + '... '
    return _pad(_fit([(left, 'title'), (' ' * max(0, room - len(left)), 'bar'),
                      (right, 'bar' if style in ('good', 'dim') else style)], width),
                width, 'bar')


def eta_segments(qv, now):
    q = qv.queue
    eta = qv.eta(now)
    if q.get('status') not in qstate.ACTIVE:
        return [(qstate.summary(q), 'normal')]
    if eta.typical is None:
        what = 'not known yet' if eta.left or qv.current is not None else '--'
        return [(what, 'dim'),
                ('   (needs a measured ETA of the current run, or one finished run)'
                 if what != '--' else '', 'dim')]
    if eta.source and eta.source[0] == 'finished':
        n = eta.source[1]
        src = 'from %d finished run%s' % (n, '' if n == 1 else 's')
    else:
        src = 'from the current run'
    detail = '   %d run%s left x ~%s%s, %s' % (
        eta.left, '' if eta.left == 1 else 's', duration(eta.typical),
        ' on %d node sets' % eta.groups if eta.groups > 1 else '', src)
    running = len(qv.running())
    if eta.paused and not running:
        return [('paused', 'warn'), (detail, 'dim')]
    if eta.seconds is None:
        return [('--', 'dim'), (detail, 'dim')]
    finish = time.strftime('%a %H:%M', time.localtime(now + eta.seconds))
    segs = [('~ %s' % duration(eta.seconds), 'title'), ('  (finishes ~%s)' % finish, 'normal'),
            (detail, 'dim')]
    if eta.paused:
        segs.append(('   pausing after %s' % ('this run' if running == 1 else 'the runs going'),
                     'warn'))
    return segs


def data_rows(qv):
    """Data: what one run writes and the whole queue; Disk: free space and
    whether the rest fits (red: it will not, yellow: tight)."""
    q = qv.queue
    size = datarate.size_text
    d = qv.data()
    if q.get('status') not in qstate.ACTIVE:
        done = [e['data'] for e in qv.entries if e.get('data')]
        if not done:
            return []
        return [_field('Data', [('%s written by %d run%s' % (
            size(sum(done)), len(done), '' if len(done) == 1 else 's'), 'normal')])]
    if d.total is None:
        segs = [('measuring', 'dim')]
        if d.written:
            segs.append(('   %s written by the %s so far'
                         % (size(d.written), 'current run' if len(qv.running()) < 2
                            else 'running runs'), 'dim'))
        data = _field('Data', segs)
    elif d.source is None:                      # nothing left to estimate
        data = _field('Data', [('~%s for the queue' % size(d.total), 'title')])
    else:
        kind, n = d.source
        src = ('%d finished' % n) if kind == 'finished' else 'current run, projected'
        data = _field('Data', [('~%s per run' % size(d.per_run), 'normal'),
                               ('  (%s)' % src, 'dim'),
                               ('   ->  ~%s for the queue' % size(d.total), 'title')])
    return [data, _field('Disk', render.disk_segments(qv.disk, d.to_come, 'queue'))]


def progress_segments(view, now, width, room):
    """[bar pct  t / end  ETA] of a running job, or its state."""
    status = view.status
    if status not in (jobstate.RUNNING, jobstate.STOPPING, jobstate.KILLING):
        return [render.describe_state(view, now)]
    p = view.progress
    frac = p.fraction()
    pct = '  --.-%' if frac is None else '%6.1f%%' % (frac * 100)
    eta = p.eta()
    tail = '   t %s / %s   ETA %s' % (sci(p.t), sci(p.term_time),
                                     duration(eta) if eta is not None else '--')
    if room < 60:
        tail = '   ETA %s' % (duration(eta) if eta is not None else '--')
    bar_w = max(10, min(40, room - len(pct) - len(tail) - 2))
    segs = [(bar(frac, bar_w), 'good' if frac is not None else 'dim'), (pct, 'title'),
            (tail, 'normal')]
    if status != jobstate.RUNNING:
        segs.append(('   ' + render.describe_state(view, now)[0], 'warn'))
    return segs


MAX_RUNNING_ROWS = 4


def running_rows(qv, now, width):
    """Several runs going: one line each, '#n path  [bar] pct  ETA'."""
    running = qv.running()
    shown = running[:MAX_RUNNING_ROWS]
    path_w = max(10, min(30, max(len(show_path(qv, e['path'])) for e in shown)))
    rows = []
    for i, e in enumerate(shown):
        number = qv.entries.index(e) + 1
        path = show_path(qv, e['path'])
        if len(path) > path_w:
            path = '...' + path[-(path_w - 3):]
        head = [('#%-3d' % number, 'dim'), ('%-*s  ' % (path_w, path), 'title')]
        view = qv.view(e)
        room = width - LABEL_W - 4 - path_w - 2
        if view is None or not view.state:
            segs = [('starting...', 'dim')]
        else:
            segs = progress_segments(view, now, width, room)
        label = 'Running' if i == 0 else ''
        rows.append(_field(label, head + segs))
    if len(running) > len(shown):
        rows.append(_field('', [('and %d more' % (len(running) - len(shown)), 'dim')]))
    return rows


def current_rows(qv, now, width):
    if len(qv.running()) > 1:
        return running_rows(qv, now, width)
    entry = qv.current_entry()
    if entry is None:
        q = qv.queue
        if q.get('status') in qstate.ACTIVE and not q.get('paused') and \
                any(e.get('status') == qstate.PENDING for e in qv.entries):
            text = 'starting the next run...'
        else:
            text = 'no run going'
        return [_field('Current', [(text, 'dim')]), []]
    view = qv.view(entry)
    number = qv.entries.index(entry) + 1
    head = [('#%d ' % number, 'dim'), (show_path(qv, entry['path']), 'title')]
    if entry.get('nodes'):
        head.append(('   on %s' % qstate.node_names(entry['nodes']), 'normal'))
    rows = [_field('Current', head)]
    if view is None or not view.state:
        rows.append(_field('', [('starting...', 'dim')]))
        return rows
    rows.append(_field('', progress_segments(view, now, width, width - LABEL_W)))
    return rows


def table_rows(qv, ui, height, width, now):
    """Header line + `height - 1` entry rows, scrolled to keep the selection
    visible."""
    entries = qv.entries
    n = len(entries)
    body = max(1, height - 1)
    ui.selected = max(0, min(ui.selected, n - 1)) if n else 0
    if ui.selected < ui.top:
        ui.top = ui.selected
    elif ui.selected >= ui.top + body:
        ui.top = ui.selected - body + 1
    ui.top = max(0, min(ui.top, max(0, n - body)))
    num_w = max(2, len('%d' % n))
    fixed = 2 + num_w + 2 + 4 + 2 + 3 + 2 + 2 + 7       # marker # St R I .. Wall
    result_w = max(12, min(34, (width - fixed) // 3))
    path_w = max(10, width - fixed - result_w - 2)
    head = '  %*s  %-4s  %s  %-*s  %-*s  %s' % (num_w, '#', 'St', 'R I', path_w, 'Path',
                                                result_w, 'Result', 'Wall')
    rows = [[(head, 'dim')]]
    for i in range(ui.top, min(n, ui.top + body)):
        e = entries[i]
        st, result = qstate.result_text(e)
        view = qv.view(e) if e.get('status') == qstate.E_RUNNING else None
        if view is not None and view.status == jobstate.WAITING:
            result = 'waiting for nodes'
        result = qstate.with_nodes(result, e)
        wall = qv.wall(e, now)
        path = show_path(qv, e['path'])
        if len(path) > path_w:
            path = '...' + path[-(path_w - 3):]
        if len(result) > result_w:
            result = result[:result_w - 3] + '...'
        sel = i == ui.selected
        rows.append([('>' if sel else ' ', 'title'),
                     (' %*d  ' % (num_w, i + 1), 'focus' if sel else 'normal'),
                     ('%-4s' % st, STATUS_STYLE.get(st, 'normal')),
                     ('  %s  ' % flag_marks(e.get('restart'), e.get('infmak')), 'normal'),
                     ('%-*s' % (path_w, path), 'focus' if sel else 'normal'),
                     ('  %-*s' % (result_w, result),
                      'bad' if st == 'FAIL' else ('warn' if st == 'skip' else 'normal')),
                     ('  %s' % (duration(wall) if wall is not None else ''), 'normal')])
    return rows


def footer(qv, ui, width):
    if ui.prompt is not None:
        keys = [(' Enter', 'key'), (' add  ', 'bar'), ('Tab', 'key'), (' complete  ', 'bar'),
                ('Esc', 'key'), (' cancel ', 'bar')]
        return _pad(_fit(keys, width), width, 'bar')
    keys = [(' q', 'key'), (' quit  ', 'bar'), ('Enter', 'key'), (' job view  ', 'bar')]
    if qv.live():
        keys += [('p', 'key'), (' resume  ' if qv.queue.get('paused') else ' pause  ', 'bar')]
        if qv.current_entry() is not None:
            keys += [('s', 'key'), (' stop  ', 'bar'), ('K', 'key'), (' kill  ', 'bar'),
                     ('H', 'key'), (' halt  ', 'bar')]
        else:
            keys += [('E', 'key'), (' end  ', 'bar')]
        keys += [('u', 'key'), ('/', 'bar'), ('d', 'key'), (' move  ', 'bar'),
                 ('a', 'key'), (' add  ', 'bar'), ('x', 'key'), (' remove  ', 'bar'),
                 ('r', 'key'), ('/', 'bar'), ('i', 'key'), (' flags  ', 'bar'),
                 ('n', 'key'), (' nodes  ', 'bar'), ('c', 'key'), (' settings ', 'bar')]
    return _pad(_fit(keys, width), width, 'bar')


def message_row(ui, width):
    if ui.prompt is not None:
        p = ui.prompt
        room = width - len(p.label) - 4
        text = p.text if len(p.text) <= room else '...' + p.text[-(room - 3):]
        return _pad(_fit([(' %s ' % p.label, 'title'), (text + '_', 'normal')], width),
                    width, 'normal')
    return render.message_row(ui, width)


def screen(qv, ui, width, height, now=None):
    now = now or time.time()
    if width < MIN_W or height < MIN_H:
        rows = [[('terminal too small (%dx%d); need %dx%d' % (width, height, MIN_W, MIN_H),
                  'warn')]]
        rows += [[] for _ in range(height - 2)]
        rows.append([(' q quit', 'bar')])
        return [_pad(_fit(r, width), width, 'normal' if i < height - 1 else 'bar')
                for i, r in enumerate(rows[:height])]
    settings = qv.queue.get('settings')
    body = [
        _field('Settings', [(describe_settings(settings) if settings else '?', 'normal')]),
        _field('Queue ETA', eta_segments(qv, now)),
    ]
    body += data_rows(qv)
    cur = current_rows(qv, now, width)
    body += cur + [[] for _ in range(2 - len(cur))]
    body.append([('-' * width, 'dim')])
    table_h = height - 3 - len(body)
    body += table_rows(qv, ui, table_h, width, now)
    body = (body + [[] for _ in range(height - 3)])[:height - 3]
    rows = [header(qv, width)]
    rows += [_pad(_fit(r, width), width, 'normal') for r in body]
    rows.append(message_row(ui, width))
    rows.append(footer(qv, ui, width))
    if ui.popup:
        rows = overlay(rows, popup_rows(ui.popup, width), width, height)
    return rows
