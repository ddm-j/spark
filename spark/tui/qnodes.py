# -*- coding: utf-8 -*-
"""Nodes of one run (`n` in the queue view; docs/RUNLIST.md section 7.1).

A run that has not started can go on nodes of its own instead of the
queue's.  It then starts as soon as no other run of the queue is on those
nodes, alongside the runs on the queue's nodes.

  Left / Right       previous / next node
  Space              tick / untick the node
  D                  back to the queue's nodes
  Enter              save
  q / Esc            leave without saving
  R / F5             check the nodes again

The nodes are checked live over ssh, as in the queue form, and the picker
shows which of them this queue's runs are on now.
"""
from __future__ import absolute_import, division, print_function, unicode_literals

import time

from .. import qstate, sitecfg
from . import render
from .qform import LABEL_W, node_cells, node_detail
from .render import _fit, _pad

MIN_W, MIN_H = 60, 14


class NodePicker(object):
    def __init__(self, queue, entry, number):
        self.queue = queue
        self.entry = entry
        self.number = number
        self.default = sorted((queue.get('settings') or {}).get('nodes') or [])
        start = entry.get('nodes') or self.default
        self.start = sorted(start)
        self.nodes = set(start)
        self.focus = 0
        self.message = None
        self.result = None            # 'save' / 'quit'
        self.statuses = {}
        self.checked_at = None
        self.checking = False
        self.check_error = None
        self.changed = True
        self.checker = None
        self.in_use = {}              # node -> '#n' of this queue's runs on it now
        entries = queue.get('entries') or []
        for e in qstate.running_entries(queue):
            for n in qstate.entry_nodes(queue, e):
                self.in_use[n] = '#%d' % (entries.index(e) + 1)
        start_focus = self.start[0] if self.start else sitecfg.NODES[0]
        self.focus = list(sitecfg.NODES).index(start_focus) \
            if start_focus in sitecfg.NODES else 0

    def focused(self):
        return sitecfg.NODES[self.focus]

    def chosen(self):
        """The nodes to send: [] means the queue's."""
        nodes = sorted(self.nodes)
        return [] if nodes == self.default else nodes

    def key(self, k):
        self.changed = True
        self.message = None
        if k in ('q', 'Q', 'esc', 'ctrl-c'):
            self.result = 'quit'
        elif k in ('left', 'up'):
            self.focus = max(0, self.focus - 1)
        elif k in ('right', 'down', 'tab'):
            self.focus = min(len(sitecfg.NODES) - 1, self.focus + 1)
        elif k == 'space':
            node = self.focused()
            if node in self.nodes:
                self.nodes.discard(node)
            else:
                self.nodes.add(node)
        elif k == 'D':
            self.nodes = set(self.default)
            self.message = ("the queue's nodes", 'dim')
        elif k in ('R', 'f5'):
            if self.checker is not None:
                self.checker.now()
            self.message = ('checking the nodes again...', 'dim')
        elif k == 'enter':
            if not self.nodes:
                self.message = ('tick at least one node', 'bad')
            elif sorted(self.nodes) == self.start:
                self.result = 'quit'
            else:
                self.result = 'save'


def _summary(picker):
    nodes = sorted(picker.nodes)
    if not nodes:
        return [('no nodes ticked', 'bad')]
    if nodes == picker.default:
        segs = [("the queue's nodes: runs one after another with the queue's runs", 'normal')]
    else:
        shared = sorted(set(nodes) & set(picker.default))
        if shared:
            segs = [('shares %s with the queue: waits for the runs there'
                     % qstate.node_names(shared), 'warn')]
        else:
            segs = [('own nodes: starts as soon as they are free of this queue\'s runs',
                     'good')]
    return segs


def _in_use(picker):
    used = sorted(n for n in picker.nodes if n in picker.in_use)
    if not used:
        return []
    return [('in use now by this queue: %s' % ', '.join(
        '%s by %s' % (sitecfg.hostname(n), picker.in_use[n]) for n in used), 'warn')]


def screen(picker, width, height, now=None):
    if width < MIN_W or height < MIN_H:
        rows = [[('terminal too small (%dx%d); need %dx%d' % (width, height, MIN_W, MIN_H),
                  'warn')]]
        rows += [[] for _ in range(height - 2)]
        rows.append([(' q leave', 'bar')])
        return [_pad(_fit(r, width), width, 'normal' if i < height - 1 else 'bar')
                for i, r in enumerate(rows[:height])]
    path = picker.entry['path']
    title = ' nodes of run #%d  ' % picker.number
    room = width - len(title) - 1
    if len(path) > room:
        path = '...' + path[-(room - 3):]
    rows = [_pad(_fit([(title, 'title'), (path, 'bar')], width), width, 'bar')]
    body = [[]]
    body.append([(' ' * LABEL_W, 'normal'),
                 ("queue's nodes: %s" % qstate.node_names(picker.default), 'dim')])
    body.append([])
    body += node_cells(picker, width)
    body.append(node_detail(picker, width))
    body.append([])
    body.append([(' ' * LABEL_W, 'normal')] + _summary(picker))
    body.append([(' ' * LABEL_W, 'normal')] + _in_use(picker))
    body = (body + [[] for _ in range(height - 3)])[:height - 3]
    rows += [_pad(_fit(r, width), width, 'normal') for r in body]
    ui = render.UiState()
    ui.message = picker.message
    rows.append(render.message_row(ui, width))
    keys = [(' Enter', 'key'), (' save  ', 'bar'), ('q', 'key'), (' leave  ', 'bar'),
            ('Space', 'key'), (' tick  ', 'bar'), ('Left/Right', 'key'), (' move  ', 'bar'),
            ('D', 'key'), (" queue's nodes  ", 'bar'), ('R', 'key'), (' recheck ', 'bar')]
    rows.append(_pad(_fit(keys, width), width, 'bar'))
    return rows


def run(scr, picker, checker_query=None):
    """Show the picker on an open curses screen; returns picker.result."""
    import curses
    from . import app
    from .form import NodeChecker
    from .qform import form_key
    picker.checker = NodeChecker(picker, query=checker_query)
    picker.checker.start()
    attrs = app.init_screen(scr)
    last = 0.0
    try:
        while picker.result is None:
            now = time.time()
            if picker.changed or now - last >= 1.0:
                picker.changed = False
                height, width = scr.getmaxyx()
                app.paint(scr, screen(picker, width, height, now), attrs)
                last = now
            try:
                ch = scr.getch()
            except KeyboardInterrupt:
                picker.result = 'quit'
                break
            if ch == -1:
                continue
            if ch == 27:
                ch = app.read_escape(scr)
            if ch == curses.KEY_RESIZE:
                scr.clear()
                picker.changed = True
                continue
            name = form_key(ch)
            if name:
                picker.key(name)
    finally:
        picker.checker.done = True
        picker.checker.now()
    return picker.result
