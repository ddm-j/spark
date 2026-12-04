# -*- coding: utf-8 -*-
"""Screen layout as pure functions, so it can be tested without curses.

A screen is a list of rows; a row is a list of (text, style) segments.
Styles are names ('title', 'good', 'warn', 'bad', 'dim', 'bar', 'key',
'normal'); app.py maps them to curses attributes.  All text is plain ASCII
so it draws the same on any terminal and under Python 2's curses.
"""
from __future__ import absolute_import, division, print_function, unicode_literals

import time

from .. import datarate, jobstate

PROGRESS, OUTPUT = 'progress', 'output'
TABS = (PROGRESS, OUTPUT)
MIN_W, MIN_H = 50, 12
LABEL_W = 11
SPARK_CHARS = ' .:-=+*#'

STATUS_STYLE = {
    jobstate.STARTING: 'warn', jobstate.WAITING: 'warn', jobstate.RUNNING: 'good',
    jobstate.STOPPING: 'warn', jobstate.KILLING: 'bad',
}
OUTCOME_STYLE = {
    jobstate.NORMAL: 'good', jobstate.STOPPED: 'good', jobstate.CANCELLED: 'warn',
    jobstate.UNKNOWN: 'warn', jobstate.ERROR: 'bad', jobstate.KILLED: 'bad',
    jobstate.FAILED: 'bad',
}


class UiState(object):
    """What the user is looking at (not job data)."""

    def __init__(self):
        self.tab = PROGRESS
        self.scroll = 0               # Output tab: lines up from the bottom; 0 = follow
        self.popup = None             # Popup or None
        self.message = None           # (text, style)


class Popup(object):
    def __init__(self, action, title, lines, style='warn', yes=None, no='go back', alt=None):
        self.action = action          # 'stop' / 'kill' / None (information only)
        self.title = title
        self.lines = lines
        self.style = style
        self.yes = yes or action      # label for y
        self.no = no                  # label for any other key
        self.alt = alt                # (key, label, request data): a second answer


# ---------------------------------------------------------------------------
# small formatting helpers
# ---------------------------------------------------------------------------

def ascii_text(text):
    out = []
    for ch in text.replace('\t', '    '):
        o = ord(ch)
        out.append(ch if 32 <= o < 127 else '?')
    return ''.join(out)


def duration(seconds):
    if seconds is None:
        return '--'
    s = int(round(seconds))
    if s >= 100 * 86400:
        return '>99d'
    d, s = divmod(s, 86400)
    h, s = divmod(s, 3600)
    m, s = divmod(s, 60)
    if d:
        return '%dd %dh' % (d, h)
    if h:
        return '%dh %02dm' % (h, m)
    if m:
        return '%dm %02ds' % (m, s)
    return '%ds' % s


def sci(value, digits=3):
    return '--' if value is None else '%.*E' % (digits, value)


def bar(fraction, width):
    if width < 3:
        return ''
    inner = width - 2
    if fraction is None:
        return '[' + '?' * 0 + ' ' * inner + ']'
    filled = int(round(fraction * inner))
    return '[' + '#' * filled + '-' * (inner - filled) + ']'


def sparkline(values, width):
    """Last `width` values on an 8-level ASCII scale."""
    vals = list(values)[-width:]
    if not vals:
        return ''
    lo, hi = min(vals), max(vals)
    if hi <= lo:
        return '=' * len(vals)
    n = len(SPARK_CHARS) - 1
    return ''.join(SPARK_CHARS[1 + int((v - lo) / (hi - lo) * (n - 1) + 0.5)] for v in vals)


def clock(epoch):
    return time.strftime('%H:%M', time.localtime(epoch)) if epoch else '--'


def describe_state(view, now):
    """(text, style) for the job's state line."""
    st = view.state
    status = st.get('status')
    if not status:
        return 'no job state yet', 'dim'
    if status == jobstate.FINISHED:
        outcome = st.get('outcome') or 'finished'
        text = 'finished: %s' % outcome
        if st.get('detail'):
            text += ' (%s)' % st['detail']
        return text, OUTCOME_STYLE.get(outcome, 'normal')
    live = view.liveness()
    if live == jobstate.LOST:
        return '%s, but its supervisor is gone (host %s) - K to kill and clean up' % (
            status, st.get('host')), 'bad'
    if status == jobstate.WAITING:
        busy = st.get('waiting_on') or []
        return ('waiting for nodes: %s' % '; '.join(busy)) if busy else \
            'checking nodes', 'warn'
    if status == jobstate.STOPPING:
        return 'stopping: sw1. sent %s, waiting for LS-DYNA (checks every 100 cycles)' % \
            clock(st.get('stop_requested_at')), 'warn'
    if status == jobstate.KILLING:
        sigs = st.get('kill_signals') or []
        return 'killing: %d signal(s) sent to mpirun since %s' % (
            len(sigs), clock(st.get('kill_requested_at'))), 'bad'
    if status == jobstate.RUNNING:
        prompt = view.progress.at_prompt or 'enter sense switch:' in view.pending_line()
        if prompt:
            return 'running, but LS-DYNA is waiting at its sense-switch prompt ' \
                '(after a Ctrl-C) - K to kill', 'warn'
        return 'running', 'good'
    return status, STATUS_STYLE.get(status, 'normal')


# ---------------------------------------------------------------------------
# rows
# ---------------------------------------------------------------------------

def _fit(segments, width):
    """Clip a row of segments to width."""
    out, used = [], 0
    for text, style in segments:
        text = ascii_text(text)
        if used >= width:
            break
        text = text[:width - used]
        out.append((text, style))
        used += len(text)
    return out


def _pad(segments, width, style):
    used = sum(len(t) for t, _ in segments)
    return segments + ([(' ' * (width - used), style)] if used < width else [])


def _field(label, segments):
    return [(' %-*s' % (LABEL_W - 1, label), 'dim')] + segments


def header(view, ui, width):
    job = view.state.get('job_id') or '-'
    left = ' spark  %s ' % job
    queue = view.job.get('queue') if view.job.get('job_id') == view.state.get('job_id') else None
    if queue and queue.get('number') and width >= 90:
        left += ' runlist %d/%d ' % (queue['number'], queue.get('total') or 0)
    tabs = []
    for i, tab in enumerate(TABS):
        name = ' %d %s ' % (i + 1, tab.capitalize())
        tabs.append((name, 'tab_on' if tab == ui.tab else 'bar'))
    used = len(left) + sum(len(t) for t, _ in tabs)
    run_dir = view.run_dir
    room = width - used - 2
    if room > 8:
        if len(run_dir) > room:
            run_dir = '...' + run_dir[-(room - 3):]
        middle = [(' ' * (room - len(run_dir) + 1), 'bar'), (run_dir + ' ', 'bar')]
    else:
        middle = [(' ', 'bar')]
    return _pad(_fit([(left, 'title')] + tabs + middle, width), width, 'bar')


def footer(view, ui, width):
    keys = [(' q', 'key'), (' quit (job keeps running)  ', 'bar')]
    if view.active:
        if view.status in (jobstate.STARTING, jobstate.WAITING):
            keys += [('s', 'key'), (' cancel  ', 'bar')]
        else:
            keys += [('s', 'key'), (' stop (sw1.)  ', 'bar')]
        keys += [('K', 'key'), (' kill  ', 'bar')]
    keys += [('1', 'key'), ('/', 'bar'), ('2', 'key'), (' tabs  ', 'bar')]
    if ui.tab == OUTPUT:
        keys += [('Up/Dn PgUp/PgDn', 'key'), (' scroll  ', 'bar'),
                 ('End', 'key'), (' follow ', 'bar')]
    return _pad(_fit(keys, width), width, 'bar')


def message_row(ui, width):
    if not ui.message:
        return [(' ' * width, 'normal')]
    text, style = ui.message
    return _pad(_fit([(' ' + text, style)], width), width, 'normal')


FIT_STYLE = {datarate.NO_FIT: 'bad', datarate.TIGHT_FIT: 'warn'}


def disk_segments(disk, to_come, what):
    """'/work  212 GB free' and, when the data to come is known, whether it fits."""
    if disk is None or disk.free is None:
        return [('free space not known', 'dim')]
    segs = [('%s  %s free' % (disk.path, datarate.size_text(disk.free)), 'normal')]
    if to_come is None:
        return segs
    verdict = datarate.fit(to_come, disk.free)
    if verdict == datarate.NO_FIT:
        segs.append(('   ! the %s will not fit: ~%s still to come' % (
            what, datarate.size_text(to_come)), 'bad'))
    elif verdict == datarate.TIGHT_FIT:
        segs.append(('   ! tight: ~%s still to come' % datarate.size_text(to_come), 'warn'))
    else:
        segs.append(('   ~%s still to come' % datarate.size_text(to_come), 'dim'))
    return segs


def job_data_rows(view):
    data = view.run_data()
    size = datarate.size_text
    if view.status == jobstate.FINISHED:
        if data.written:
            return [_field('Data', [('%s written' % size(data.written), 'normal')])]
        return []
    if view.status not in (jobstate.RUNNING, jobstate.STOPPING, jobstate.KILLING):
        return [_field('Disk', disk_segments(view.disk, None, 'run'))]
    if data.final is None:
        segs = [('%s so far' % size(data.written), 'normal'),
                ('   measuring the rate...', 'dim')]
    else:
        segs = [('%s so far, ~%s/h' % (size(data.written), size(data.per_hour)), 'normal'),
                ('   ->  ~%s at the end' % size(data.final), 'title')]
    return [_field('Data', segs), _field('Disk', disk_segments(view.disk, data.to_come, 'run'))]


def progress_rows(view, now, width):
    p = view.progress
    st = view.state
    conf = st.get('config') or {}
    rows = [[]]
    text, style = describe_state(view, now)
    rows.append(_field('State', [(text, style)]))

    nodes = conf.get('nodes') or []
    where = ','.join('n%03d' % n for n in nodes) if nodes else '?'
    ranks = p.procs or (len(nodes) * 32 if nodes else None)
    sup = ''
    live = view.liveness()
    if live == jobstate.ALIVE:
        sup = '   supervisor on %s' % st.get('host')
    elif live == jobstate.UNVERIFIED:
        sup = '   supervisor on %s (heartbeat %s ago)' % (
            st.get('host'), duration(now - (st.get('heartbeat') or now)))
    rows.append(_field('Nodes', [('%s  (%s ranks)%s' % (where, ranks or '?', sup), 'normal')]))

    label = view.job.get('version_label')
    key = conf.get('version')
    version = ['%s (%s)' % (label, key) if label and key else (label or key or '?')]
    for key in ('Revision', 'Precision'):
        if p.banner.get(key):
            version.append(p.banner[key])
    rows.append(_field('Version', [('  '.join(version), 'normal')]))
    rows.append([])

    frac = p.fraction()
    pct = '  --.-%' if frac is None else '%6.1f%%' % (frac * 100)
    tail = '   t %s of %s' % (sci(p.t), sci(p.term_time))
    bar_w = max(10, min(60, width - LABEL_W - len(pct) - len(tail) - 3))
    rows.append(_field('Progress', [(bar(frac, bar_w), 'good' if frac is not None else 'dim'),
                                    (' ' + pct, 'title'), (tail, 'normal')]))
    if p.term_time is None and view.status == jobstate.RUNNING:
        rows.append(_field('', [('termination time not known yet (read from LS-DYNA '
                                 'output once initialization is done)', 'dim')]))
    cyc = '--' if p.cycle is None else '{:,}'.format(p.cycle)
    dtr = p.dt_range()
    dt_text = '   dt %s' % sci(p.dt, 2)
    if dtr:
        dt_text += '   (min %s, max %s)' % (sci(dtr[0], 2), sci(dtr[1], 2))
    rows.append(_field('Cycle', [(cyc, 'normal'), (dt_text, 'normal')]))
    spark_w = max(0, min(len(p.dts), width - LABEL_W - 2, 120))
    if spark_w >= 2:
        rows.append(_field('dt trend', [(sparkline(p.dts, spark_w), 'good')]))
    rate = p.rate()
    rows.append(_field('Speed', [('--' if rate is None else
                                  '%s problem time per hour' % sci(rate * 3600), 'normal')]))
    if view.active:
        eta = p.eta()
        eta_seg = [(duration(eta) + ' left' if eta is not None else '--', 'title')]
        if eta is not None and p.stamp:
            eta_seg.append(('  (measured, from %s)' % p.stamp[9:14], 'dim'))
        est = view.dyna_estimate()
        if est:
            eta_seg.append(('   LS-DYNA estimate: %s (%s)' % (duration(est[0]), est[1]), 'dim'))
        rows.append(_field('ETA', eta_seg))
    el = view.elapsed(now)
    rows.append(_field('Elapsed', [('%s   started %s' % (
        duration(el), clock(st.get('started_at'))) if el is not None else '--', 'normal')]))
    out = '%d d3plot  %d restart dump%s' % (p.d3plots, p.dumps, '' if p.dumps == 1 else 's')
    if p.event:
        out += '   last: %s at %s' % (p.event, p.stamp[9:] if p.stamp else '?')
    rows.append(_field('Output', [(out, 'normal')]))
    rows.extend(job_data_rows(view))
    rows.append([])

    warn = p.top_warnings(3)
    if warn:
        segs = []
        for code, n in warn:
            segs.append(('%s x %d%s   ' % (code, n, '+' if code in p.capped else ''), 'warn'))
        more = len(p.warnings) - len(warn)
        if more > 0:
            segs.append(('(+%d more types)' % more, 'dim'))
        rows.append(_field('Warnings', segs))
        if p.capped:
            rows.append(_field('', [('+ = LS-DYNA stopped printing this one after 50', 'dim')]))
    else:
        rows.append(_field('Warnings', [('none', 'dim')]))
    if p.errors:
        rows.append(_field('Errors', [('  '.join('%s x %d' % e for e in p.errors.most_common(3)),
                                       'bad')]))
    if p.events:
        rows.append([])
        for i, (stamp, text) in enumerate(list(p.events)[-5:]):
            rows.append(_field('Events' if i == 0 else '',
                               [((stamp[9:] + '  ' if stamp else ''), 'dim'), (text, 'normal')]))
    lic = st.get('license') if st.get('status') == jobstate.FINISHED else None
    if lic:
        rows.append([])
        for i, msg in enumerate(lic[:3]):
            rows.append(_field('License' if i == 0 else '', [(msg, 'dim')]))
    if view.loading:
        rows.append([])
        rows.append(_field('', [('reading spark.log...', 'dim')]))
    return rows


def output_rows(view, ui, height, width):
    """Visible spark.log lines; ui.scroll counts lines up from the bottom."""
    lines = list(view.lines)
    pending = view.pending_line()
    if pending:
        lines.append(pending)
    body = height - 1
    max_scroll = max(0, len(lines) - body)
    ui.scroll = max(0, min(ui.scroll, max_scroll))
    end = len(lines) - ui.scroll
    shown = lines[max(0, end - body):end]
    first = view.total_lines - len(view.lines) + max(0, end - body) + 1
    where = 'following' if ui.scroll == 0 else 'scrolled up %d lines - End to follow' % ui.scroll
    info = ' spark.log  lines %d-%d of %d   %s' % (
        first, first + len(shown) - 1, view.total_lines + (1 if pending else 0), where)
    if view.total_lines > len(view.lines):
        info += '   (older lines: less spark.log)'
    rows = [[(info, 'dim')]]
    rows += [[(line, 'normal')] for line in shown]
    return rows


def screen(view, ui, width, height, now=None):
    """The whole screen: rows of segments, each exactly `width` wide."""
    now = now or time.time()
    if width < MIN_W or height < MIN_H:
        rows = [[('terminal too small (%dx%d); need %dx%d' % (width, height, MIN_W, MIN_H),
                  'warn')]]
        rows += [[] for _ in range(height - 2)]
        rows.append([(' q quit', 'bar')])
        return [_pad(_fit(r, width), width, 'normal' if i < height - 1 else 'bar')
                for i, r in enumerate(rows[:height])]
    body_h = height - 3
    if ui.tab == OUTPUT:
        body = output_rows(view, ui, body_h, width)
    else:
        body = progress_rows(view, now, width)
    body = (body + [[] for _ in range(body_h)])[:body_h]
    rows = [header(view, ui, width)]
    rows += [_pad(_fit(r, width), width, 'normal') for r in body]
    rows.append(message_row(ui, width))
    rows.append(footer(view, ui, width))
    if ui.popup:
        rows = overlay(rows, popup_rows(ui.popup, width), width, height)
    return rows


# ---------------------------------------------------------------------------
# popups
# ---------------------------------------------------------------------------

def popup_rows(popup, width):
    if popup.action:
        alt = '%s = %s     ' % (popup.alt[0], popup.alt[1]) if popup.alt else ''
        keys = ' y = %s     %sany other key = %s' % (popup.yes, alt, popup.no)
    else:
        keys = ' any key = close'
    inner = min(width - 4, max(len(popup.title) + 4, max(len(l) for l in popup.lines) + 2,
                               len(keys) + 1, 30))
    edge = [('+' + '-' * inner + '+', popup.style)]
    rows = [edge,
            [('|', popup.style), (' ' + popup.title.ljust(inner - 1)[:inner - 1], 'title'),
             ('|', popup.style)],
            [('|' + ' ' * inner + '|', popup.style)]]
    for line in popup.lines:
        rows.append([('|', popup.style), ((' ' + line).ljust(inner)[:inner], 'normal'),
                     ('|', popup.style)])
    rows.append([('|' + ' ' * inner + '|', popup.style)])
    rows.append([('|', popup.style), (keys.ljust(inner)[:inner], 'key'), ('|', popup.style)])
    rows.append(edge)
    return rows


def _cells(row):
    cells = []
    for text, style in row:
        cells.extend((ch, style) for ch in text)
    return cells


def _segments(cells):
    out = []
    for ch, style in cells:
        if out and out[-1][1] == style:
            out[-1] = (out[-1][0] + ch, style)
        else:
            out.append((ch, style))
    return out


def overlay(rows, box, width, height):
    """Draw `box` (rows of segments) centred over `rows`."""
    box_w = max(sum(len(t) for t, _ in r) for r in box)
    top = max(1, (height - len(box)) // 2)
    left = max(0, (width - box_w) // 2)
    out = list(rows)
    for i, brow in enumerate(box):
        y = top + i
        if y >= height:
            break
        cells = _cells(out[y])
        for j, cell in enumerate(_cells(brow)):
            if left + j < width:
                cells[left + j] = cell
        out[y] = _segments(cells)
    return out


def plain(rows):
    """Screen rows as text lines (tests and debugging)."""
    return [''.join(t for t, _ in r).rstrip() for r in rows]
