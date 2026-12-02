# -*- coding: utf-8 -*-
"""Node status over ssh (`ps -A`), like runjob's busy check.

A node is "busy" when any process name contains "dyna" (runjob v2.08's
rule), "unreachable" when ssh fails or times out, otherwise "free".
Unlike runjob, a dead node is reported clearly instead of crashing.
"""
from __future__ import absolute_import, division, print_function, unicode_literals

from . import proc, sitecfg
from ._compat import show

FREE = 'free'
BUSY = 'busy'
UNREACHABLE = 'unreachable'


class NodeStatus(object):
    def __init__(self, node, state, detail='', procs=()):
        self.node = node
        self.state = state
        self.detail = detail
        self.procs = list(procs)

    @property
    def host(self):
        return sitecfg.hostname(self.node)

    def describe(self):
        if self.state == BUSY:
            return '%s busy: %s' % (self.host, ', '.join(self.procs))
        if self.state == UNREACHABLE:
            return '%s unreachable: %s' % (self.host, self.detail)
        return '%s free' % self.host

    def __repr__(self):
        return 'NodeStatus(%r, %r, %r)' % (self.host, self.state, self.detail)


def parse_ps(text):
    """`ps -A` output -> list of 'name (pid N)' for processes whose name
    contains 'dyna'.  Raises ValueError if text is not ps output."""
    lines = text.splitlines()
    if not lines or 'PID' not in lines[0] or 'CMD' not in lines[0]:
        raise ValueError('unexpected reply to "ps -A": %s' % show(text[:80]))
    found = []
    for line in lines[1:]:
        fields = line.split(None, 3)
        if len(fields) == 4 and 'dyna' in fields[3]:
            found.append('%s (pid %s)' % (fields[3].strip(), fields[0]))
    return found


def ssh_argv(node, *command):
    return ['ssh'] + list(sitecfg.SSH_OPTIONS) + [sitecfg.hostname(node)] + list(command)


def query_nodes(nodes, timeout=None):
    """Check all nodes in parallel.  Returns [NodeStatus] in node order."""
    timeout = timeout or sitecfg.SSH_TIMEOUT
    nodes = sorted(nodes)
    results = proc.run_many([ssh_argv(n, 'ps', '-A') for n in nodes], timeout)
    statuses = []
    for node, res in zip(nodes, results):
        if res.timed_out:
            statuses.append(NodeStatus(node, UNREACHABLE,
                                       'no answer within %d s' % timeout))
            continue
        if res.returncode != 0:
            err = [l for l in res.err.splitlines() if l.strip()]
            detail = err[-1].strip() if err else 'ssh exit code %d' % res.returncode
            statuses.append(NodeStatus(node, UNREACHABLE, detail))
            continue
        try:
            procs = parse_ps(res.out)
        except ValueError as exc:
            statuses.append(NodeStatus(node, UNREACHABLE, str(exc)))
            continue
        statuses.append(NodeStatus(node, BUSY if procs else FREE, procs=procs))
    return statuses
