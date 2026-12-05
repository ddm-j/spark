# spark runlists: design brief

This brief describes **runlists** in spark: running a list of LS-DYNA jobs
one after another on one set of nodes, as the in-house `rl` ("runlist")
tool does today. It extends [KICKOFF.md](KICKOFF.md); everything there
(constraints, conventions, coexistence with `rj`) still applies.

**Status: done: Q1 (queue engine and CLI), Q2 (queue view), Q3 (queue form),
Q4 (runs on nodes of their own, §7.1).**

---

## 1. What `rl` does today

`rl` reads `runlist.dat`, a plain text file with one absolute directory per
line (no comments), and does:

```
for directory in runlist.dat:
    cd directory && rj
```

So each entry gets exactly what `rj` does: the cleanup, the busy-node wait
and the license release. Whatever happens to one job, the loop goes on:
an error, a Ctrl-C, or a `sw1.` stop all end that job and the next one
starts. A runlist uses one set of nodes. Each job's settings come from that
folder's own `runjob.cfg`.

**The main pain point:** with 30 simulations, 30 `runjob.cfg` files have to
be kept in sync by hand.

---

## 2. Goals

1. **Run a runlist like `rl`:** one job at a time, in order, and the queue
   keeps going after any job ends, whatever the outcome.
2. **One config for the whole queue.** A runlist starts through a config form
   whose settings apply to every run. It works whether the folders have no
   `runjob.cfg`, some, or all (§5).
3. **Validate every entry before anything starts:** `dyn.k` exists, the
   config works for that folder, and the user is warned about results the
   cleanup would delete.
4. **Show progress:** the path of the current run, the ETA of the current
   run, and the ETA of the whole runlist.
5. **Edit the queue while it runs:** reorder, add and remove entries that
   have not started, and set restart/infmak per entry.
6. **Pause the queue** after the current job, and **stop the current job
   and halt the queue** in one step.
7. **Several queues at once** (rare, but it happens), e.g. one per node set,
   from different directories.
8. **Use nodes that free up mid-queue** (Q4): give runs that have not
   started nodes of their own, and they run alongside the others without
   restarting anything (§7.1).

**Non-goals:**
- Writing back to `runlist.dat`. spark never modifies it.
- Per-entry memory or version. One value for the whole queue is enough for
  now. Nodes are the one exception (§7.1).
- An `rl`-style mode that runs each folder's own `runjob.cfg` unchanged.
  Anyone who wants that keeps using `rl`. Per-run configuration stays
  limited to the restart and infmak flags, which can be set per entry
  when the queue starts and later (§5.2).

---

## 3. Architecture

A runlist adds one more detached process, the **queue runner**, above the
existing per-job supervisors. It runs entries **exactly as `spark run -y`
runs a single job**; it adds no new way of running LS-DYNA.

```
spark rl runlist.dat
   ├─ read runlist.dat, resolve paths, refuse duplicates
   ├─ validate every entry (§6)
   ├─ queue form: queue settings + per-entry restart/infmak (§5, §8)
   ├─ write .spark/queues/<name>/queue.json, register in ~/.spark/queues/
   ├─ spawn the detached QUEUE RUNNER (same double-fork as the supervisor)
   │     loop:
   │       ├─ apply pending requests (pause, halt, add, rm, mv, flags, settings)
   │       ├─ paused? wait
   │       ├─ next pending entry:
   │       │     ├─ re-validate it (§6); refused -> entry "failed", next
   │       │     │   (node unreachable -> the whole queue fails, §6.2)
   │       │     ├─ write its runjob.cfg from the queue settings + entry flags (§5)
   │       │     ├─ start it exactly like `spark run -y` (job.json, per-job SUPERVISOR)
   │       │     └─ wait for the job's outcome, record it in queue.json
   │       └─ no pending entries left -> queue finished
   └─ open the queue view (§8)
```

Key rules:

- **Each job is an ordinary spark job.** `spark attach DIR`, `spark stop DIR`,
  `spark kill DIR`, the job view and `spark ls` all work on it unchanged.
  The job's `job.json` records the queue it belongs to, so the job view can
  show "runlist: 4 of 30".
- **The queue runner never signals mpirun or writes `d3kil`.** To stop the
  current job, it submits the same request to the job's supervisor that
  `spark stop` does. The supervisor stays the only process that touches the
  job (KICKOFF §4).
- **Only the queue runner writes `queue.json`.** The CLI and the queue view
  send it requests through `.spark/queues/<name>/requests/`, as jobs already
  do, so control works from any host that sees the directory. No sockets,
  no new daemons beyond the runner.
- **If the queue runner dies,** the running jobs keep running under their own
  supervisors. The queue just stops advancing, and `spark ls` and the queue
  view show it as `runner lost`, using the same heartbeat and liveness rules
  as jobs. `spark rl --resume runlist.dat` picks it up again (§7).

---

## 4. The runlist file and queue state

### 4.1 `runlist.dat`

- One directory per line, as `rl` reads it.
- **Absolute paths**, as today. **Relative paths** are also accepted and
  resolved against the directory that contains `runlist.dat`, not the
  current directory.
- Blank lines and surrounding whitespace are ignored. Lines are not
  otherwise interpreted. A line that is not a directory is a validation
  error (§6), not silently skipped.
- **Duplicates** (after resolving) are refused.
- The file is only read when the queue starts. Later edits to it do
  nothing; the queue is changed through spark (§7).

### 4.2 Where the queue lives

Next to the runlist file, under the name of the file:

```
<runlist dir>/.spark/queues/<runlist file name>/
    queue.json          live queue: written only by the queue runner
    requests/*.json     pause / resume / halt / add / rm / mv / flags / settings
    settings.cfg        the queue settings, as a complete runjob.cfg (v2.08 layout)
    runner.log          the queue runner's own event log
```

Per user, `~/.spark/queues/<queue id>.json` points at it, for `spark ls`.

`queue.json` holds:
- the queue id, the runlist path, host, runner pid and heartbeat;
- state (`running`, `paused`, `halting`, `finished`, `failed`), and for
  `failed` the reason;
- `running`: the ids of the entries going now (queues from before Q4 have
  `current`, a single id, instead; spark reads both), and `node_failure`:
  why runs failed or were skipped on a node, while the queue goes on;
- the entries in queue order, each with:
  - path, restart and infmak flags, and its own `nodes` (null: the queue's);
  - status: `pending`, `running`, `done`, `failed`, `skipped` (not run
    because the queue failed) or `removed`;
  - the job id, the outcome (the job's own: `normal`, `stopped`, `error`,
    `killed`, `cancelled`, `failed`, `unknown`), and start and end times;
  - for `failed` entries that never started, the reason.

`spark queue export [FILE]` writes the current order of entries that have not
finished as a plain runlist, which `rl` can also read.

### 4.3 Several queues

- Each queue is identified by its runlist file, so two queues need two
  runlist files. They can be in the same directory.
- A directory can be in only one active queue. Starting or adding to a
  queue is refused when the directory is in another active queue or a spark
  job is running there.
- If two active queues have nodes in common, spark warns when the second
  starts, or when the settings of either change. The busy-node wait already
  keeps their jobs from running on the same node at once.
- `rj` started by hand in a queue directory is not detected beyond what the
  busy-node check sees, the same as for `spark run` today.

---

## 5. One config for the whole queue

### 5.1 Queue settings

The queue has one set of **queue settings**: nodes, version, memory and
clean. They apply to every entry.

When the queue starts, the form is filled in from, in order of preference:
1. the queue settings of the last queue started from this runlist file;
2. otherwise the default runjob.cfg (README, "Site configuration").

The form can also load the settings from any entry's existing `runjob.cfg`.

### 5.2 Per-entry flags

**Restart** and **infmak** belong to the folder, not the queue, so they are
set per entry in the queue list:
- **Restart** can only be ticked when that folder has `d3dump01`. It
  defaults to off.
- **Infmak** can only be ticked when that folder has the infmak file. It
  defaults to off.
- A restart entry skips the cleanup, as for a single run.

### 5.3 What is written to each folder

When an entry **starts**, the queue runner writes that folder's `runjob.cfg`
from the queue settings plus the entry's flags. This is the same writer the
config form uses (`cfgwrite.py`):
- only keyword lines change, and comments and layout stay;
- if there is no `runjob.cfg`, one is created from the default runjob.cfg;
- the previous file is kept in `.spark/runjob.cfg.bak`;
- the result is re-read with rj's rules and spark's, and must give exactly
  the queue's values.

As a result, every folder records exactly what it ran with, and a later `rj`
or `spark run` there runs the same way.

**Writing at start time, not queue time,** means:
- **Settings can change mid-queue.** Changes made from the queue view apply
  to every entry that has not started yet. The new settings are validated
  against all of those entries before they are saved.
- **A folder's `runjob.cfg` is overwritten only when that folder runs,** so
  entries that are removed or never reached are left untouched.

### 5.4 Showing what gets unified

When the queue starts, validation compares each existing `runjob.cfg` with
the queue settings. The form then shows a summary, such as "30 runs: 12 have
no runjob.cfg, 5 differ (memory, version)", and lists the differences per
entry, so overwriting those settings is a visible choice.

---

## 6. Validation

### 6.1 When the queue starts

Every entry is checked before anything is deleted or launched. This is
`spark run -y`'s full preflight for each folder, using the queue settings
and the entry's flags:

- the directory exists, and its path is safe (no spaces or shell
  characters, command under the length limit);
- `dyn.k` exists;
- `d3dump01` exists if restart is ticked, and the infmak file exists if
  infmak is ticked;
- the version is in the registry and its binary is there;
- the resulting `runjob.cfg` would read the same with rj's rules and
  spark's;
- the directory is not in another active queue and has no active spark job.

Entries that fail are listed with the reason, and the queue does not start
until they are fixed or removed from the list in the form.

**Existing results.** Cleanup deletes LS-DYNA output, so a stale line could
wipe a finished run. **Results means `d3plot` files.** Validation lists the
entries whose cleanup would delete `d3plot` files (restart entries skip the
cleanup, so they never count), and starting the queue then needs an extra,
explicit confirmation that names how many runs are affected. This mirrors
the form's **Clean** row for a single run.

**Nodes** are checked live in the form, as for `spark run`. An unreachable
node must be deselected, and a busy one needs confirmation.

`spark rl -n runlist.dat` is a dry run: the validation report for every
entry, the command line for the first one, and the cleanup list for each.

### 6.2 When each entry starts

The entry is validated again, since files may have changed during a long
queue. **A refused entry is marked `failed` with the reason, and the queue
moves on**, as `rl` would. This covers a missing `dyn.k`, an entry added
later whose folder has since gone, and so on.

**Nodes at entry start** (the entry's own nodes, §7.1, else the queue's):
- **Busy:** wait, exactly as a single job does.
- **Unreachable: every run on that node fails, the others go on.** An
  unreachable node means a facilities problem or a resource conflict, not a
  problem with one entry, and starting the next run there would fail within
  seconds anyway. Runs on other nodes are not affected, and stopping them
  would throw away their work. The queue runner:
  - marks the entry `failed` ("n007 unreachable"), with nothing deleted or
    launched in its folder;
  - marks every pending entry that needs that node `skipped`;
  - goes on with the other runs, showing "running; n007 unreachable" in the
    queue view, `spark queue status` and `spark ls`;
  - once nothing is left, ends the queue as `failed`, with the reason.

  The same happens when a job's supervisor finds a node dead while the job
  waits for busy nodes (it records which nodes in `dead_nodes`).

  Once the problem is fixed, `spark queue retry` puts the failed and
  skipped entries back while the queue still runs, and `spark rl --resume
  runlist.dat` does after it ended (§7), after the settings form if the
  nodes need changing.

A job that ends badly *after* it started (a node drops out mid-run, mpirun
errors) is an ordinary `error` outcome: that entry is `done` with outcome
`error`, and the queue goes on.

---

## 7. Queue control

| Action | Effect | Queue afterwards |
|---|---|---|
| Job ends: normal, error, killed, ... | record the outcome | **goes on** |
| Entry refused at start (no `dyn.k`, ...) | entry `failed`, with the reason | **goes on** |
| Node unreachable at entry start | entry `failed`, the pending entries on that node `skipped` | **goes on** on the other nodes, then **fails** (§6.2) |
| **Stop job** (`s` / `spark stop DIR`) | `sw1.` to that job only | **goes on** |
| **Kill job** (`K` / `spark kill DIR`) | force kill that job only | **goes on** |
| **Pause** (`p` / `spark queue pause`) | nothing happens to the running jobs | starts nothing more; `p` / `resume` continues |
| **Halt** (`H` / `spark queue halt`) | `sw1.` to every running job, after a confirmation | paused once they end |
| **End queue** (`spark queue end`) | only allowed while no job is going | finished; the remaining entries stay `pending` in `queue.json` |

- **Stop and kill keep their single-job meaning** (§1). Halt is the one
  action that also stops the queue, so it has its own key and confirmation.
- **Pause while a job is still waiting for nodes** cancels nothing
  and still takes effect when that job ends. To get the nodes back now, stop
  the job (which cancels it while it is waiting) and pause.
- **Resume after a lost runner or an ended queue:** `spark rl --resume
  runlist.dat` runs the entries that are still `pending`, and after a failed
  queue also the `skipped` entries and the entries that failed on a node,
  in the queue's order, with the queue's settings (validated again as in
  §6.1, including the live node check). It takes over every job that was
  `running` when the runner went (it keeps going meanwhile); one that has
  since finished is recorded with its outcome first.
- **Upgrading spark under a live queue:** stop only the runner (`kill`
  its pid, from `spark queue status`; SIGTERM ends it cleanly), update the
  checkout, and `spark rl --resume runlist.dat`. The running jobs are never
  touched.

**Editing entries that have not started** (from the queue view or the CLI):

- `add DIR [--at N] [--restart] [--infmak]`: validated as in §6.1 against the
  current queue settings; refused if it fails.
- `rm N|DIR`: marks the entry `removed`.
- `mv N|DIR --to M`, or `u`/`d` in the queue view: reorder.
- `flags N|DIR --restart/--no-restart --infmak/--no-infmak`.
- `nodes N|DIR --nodes LIST`, or `--default`: the entry's own nodes (§7.1).
- `settings`: opens the settings form (§8.2). Entries with nodes of their
  own keep them when the queue's nodes change.
- `retry`: the entries failed or skipped on a node go back to `pending`
  (§6.2).

Running and finished entries cannot be moved or removed. When an entry
starts, fails or is skipped, it moves up to just after the other entries
that are not pending, so the pending entries always stay together at the
bottom, in their order.

### 7.1 Runs on nodes of their own (Q4)

Typical case: a queue of 8 runs on n005 n006 is a quarter done when n009
and n010 free up. Give some runs that have not started those nodes (`n` in
the queue view, or `spark queue nodes 6 --nodes 9,10`), and they run there
alongside the queue's runs. Nothing is restarted or re-queued.

- **Scheduling.** Every tick, the runner goes through the pending entries in
  queue order and starts each one whose nodes no running entry of this queue
  is on. **An entry that has to wait reserves its nodes:** no later entry may
  start on any of them. So entries on the same nodes go one at a time, in
  order, as before; an entry on separate nodes goes at once; and an entry on
  nodes that overlap two groups (say n006 n009) cannot be kept waiting for
  ever by later runs on either side. Without any own nodes, the queue runs
  exactly as before Q4.
- **Validation.** The entry is checked with the queue settings and its own
  nodes (§6.1) when the nodes are set and again when it starts. The node
  picker checks the nodes live and shows which of them this queue's runs
  are on now. Nodes that other users or queues are on are handled by the
  busy-node wait, as always.
- **Each entry's `runjob.cfg`** gets its own nodes when it starts (§5.3).
- **Controls** with several jobs going: `s` and `K` act on the selected
  running entry (or the only one), `H` and `spark queue halt` stop all of
  them, and pause starts nothing more until resumed.

---

## 8. Interface

### 8.1 CLI

```bash
bin/spark rl runlist.dat              # the queue form, then the queue view (no terminal: needs -y)
bin/spark rl                          # the same: the file defaults to runlist.dat, like rl
bin/spark rl -n runlist.dat           # dry run: validation report, nothing changed
bin/spark rl -y runlist.dat           # no questions: settings from the last queue / default runjob.cfg
bin/spark rl -y --cfg FILE runlist.dat   # queue settings from FILE
bin/spark rl -y --restart 2,case07 --infmak 3 runlist.dat   # per-entry flags (numbers or paths)
bin/spark rl -y --paused runlist.dat  # start paused, to edit the queue before the first run
bin/spark rl -y --delete-results ...  # confirms deleting existing d3plot files (needed with -y)
bin/spark rl -y -d runlist.dat        # return immediately
bin/spark rl --resume runlist.dat     # continue an ended, failed or lost queue

bin/spark queue                       # the queue view (plain status without a terminal, or with --plain)
bin/spark queue status                # plain-text status, for scripts
bin/spark queue pause|resume|end
bin/spark queue halt [-y] [--kill]    # stop the running jobs (sw1.) and pause
bin/spark queue add DIR [--at N] [--restart] [--infmak]
bin/spark queue rm N|DIR
bin/spark queue mv N|DIR --to M
bin/spark queue flags N|DIR [--restart|--no-restart] [--infmak|--no-infmak]
bin/spark queue nodes N|DIR --nodes 9,10    # (or --default) run it on nodes of its own
bin/spark queue retry                 # runs failed or skipped on a dead node: pending again
bin/spark queue settings [--nodes 5,6] [--version KEY] [--memory N] [--clean|--no-clean] [--cfg FILE]
bin/spark queue export [FILE]
bin/spark ls                          # jobs, plus a line per queue
```

`spark queue` finds the queue by itself when the current directory holds
exactly one runlist queue, or is one of a queue's run directories;
otherwise name it with `-l RUNLIST` (`spark queue -l runlist.dat pause`).

**Existing results with `-y`:** without a terminal to ask, the d3plot
confirmation (§6.1) has to be given as `--delete-results`; otherwise the
queue does not start.

### 8.2 Queue form (start, and `c` in the queue view)

`spark rl runlist.dat` on a terminal opens this form before anything is
written or started (`-y` skips it). It is built from the single-run form:

```
 spark rl  /home/user/jobs/runlist.dat
 Nodes     >[x] n005 free     [x] n006 busy     [ ] n007 free     [ ] n008 free
            [ ] n009 free     [ ] n010 free     [ ] n011 down     [ ] n012 free
            2 nodes, 64 ranks   checked 16:41:42 (R = again)
 Version    1420s    14.2.0 single
 Memory     500 Mwords   = 2.0 GB per rank, 64 GB per node (single)
 Clean      [x] 1 run has d3plot results that will be deleted
 Runs       4 runs, 3 without runjob.cfg, 1 differ (memory), 1 cannot start
 ------------------------------------------------------------------------
   #  R I  Path      Check
   1  . .  case01    no runjob.cfg (one is written when it starts)
   2  . .  case02    runjob.cfg differs: memory 800
   3  R .  case03    restart from d3dump01 (no cleanup); no runjob.cfg ...
   4  . .  case04    ! dyn.k not found (the input deck)
```

- **Settings rows:** the nodes (checked live over ssh, as in the single-run
  form; Left/Right and Space), Version, Memory and Clean. Restart and Infmak
  are in the run list instead.
- **Runs line:** how the runs' own `runjob.cfg` files compare with these
  settings, and how many cannot start. Each run's Check column says why.
- **In the run list:**
  - `r` / `i` toggle restart and infmak, only where `d3dump01` / `infmak`
    exist;
  - `u` / `d` reorder, `x` removes, and `a` adds a directory (Tab completes);
  - `l` loads the settings from that run's `runjob.cfg`.
- **Checks:** every run is checked against the settings on screen as they
  change. `R` checks the nodes and folders again.
- **Enter** starts the queue once every run passes, the nodes are reachable
  and at least one is selected. It asks first about busy nodes, then about
  existing results: "N runs have d3plot results (M files) that the cleanup
  will DELETE". `q` leaves without writing anything.
- **From the queue view** (`c`), the same form edits the settings, and the
  restart/infmak flags, of the runs that have not started. Enter saves them
  through the runner, which checks them again; nothing restarts. Reordering
  and removing stay in the queue view there.

### 8.3 Queue view

```
 spark queue  /home/user/jobs/runlist.dat            running   4 of 30
 Settings   n005 n006  1420s  500 Mwords  clean
 Queue ETA  ~ 21h 40m  (finishes ~Sat 09:15)  26 runs left x ~48m, from 3 finished runs

 Current    /home/user/jobs/case04
            [##########............]  t 0.0412 / 0.1000   ETA 31m
 ------------------------------------------------------------------------
   #  St    R I  Path                         Result                Wall
   1  ok    . .  /home/user/jobs/case01       normal                47m
   2  ok    R .  /home/user/jobs/case02       normal                22m
   3  FAIL  . .  /home/user/jobs/case03       not started: no dyn.k
   4  FAIL  . .  /home/user/jobs/case04       error termination     12m
   5  run   . .  /home/user/jobs/case05                             19m
 > 6  .     . .  /home/user/jobs/case06
   ...
 q quit  Enter job view  p pause  s stop  K kill  H halt (E end between runs)  u/d move  a add  x remove  r/i flags  c settings
```

| Key | Action |
|---|---|
| `q` or Ctrl-C | Close the view. The queue keeps going. |
| Up, Down, PgUp, PgDn, Home, End | Select an entry. The selection follows the current run until you move it. |
| Enter | Open the job view of the selected (or current) entry. `q` there comes back here. |
| `p` | Pause / resume |
| `s` | Stop the selected running job (or the only one) (`sw1.`), after a confirmation. The queue goes on. |
| `K` | Force kill the selected running job (or the only one), after a confirmation. The queue goes on. |
| `H` | Halt: stop every running job and pause the queue. The confirmation offers `y` (stop gracefully, sw1.) or `K` (kill now, no restart dump); `spark queue halt --kill` is the same as `K`. |
| `E` | End the queue, after a confirmation, when no job is going (after `H`, or while paused between runs). Pending runs stay for `spark rl --resume`; `spark rl` can start a new queue. |
| `u` / `d` | Move the selected pending entry up / down |
| `a` | Add a directory after the selected entry: a path prompt (relative to the runlist's folder, Tab completes, Esc cancels) |
| `x` | Remove the selected pending entry, after a confirmation |
| `r` / `i` | Toggle restart / infmak on the selected pending entry |
| `n` | The nodes of the selected pending entry (§7.1): the nodes, checked live, with the ones this queue is on now; Space ticks, `D` goes back to the queue's nodes, Enter saves. |
| `c` | The queue form (§8.2) for the runs not started yet |

With one run going, the view shows it as **Current** with its progress, as
above. With several, a **Running** block shows one line per run (number,
path, progress, ETA), and runs with their own nodes show them in the Result
column ("on n009 n010").

**Succeeded and failed runs are told apart at a glance.** The status column
reads `ok` for outcome `normal` (and `stopped`, which the user asked for),
and `FAIL` for anything else: refused at start (with the reason, e.g. "not
started: no dyn.k", "not started: n007 unreachable"), `error`, `killed`,
`cancelled`, `failed` or `unknown`. Skipped entries read `skip`. On a colour
terminal `FAIL` is also shown in red, but the text alone carries the
meaning. When the queue has failed, the header says so with the reason:

```
 spark queue  /home/user/jobs/runlist.dat     FAILED: n007 unreachable   7 of 30
```

`spark queue status` prints the same table without curses, and the end of a
queue adds a one-line summary: "30 runs: 26 ok, 3 failed, 1 skipped".

Like the job view, it is plain ASCII and works on any terminal.

---

## 9. ETA

**Current run:** the measured ETA the job view already computes from the
cycle lines.

**Whole queue:** entries in a runlist are usually variants of one case, so
the ETA assumes they all take about as long:

```
queue ETA = current run remaining + (pending entries) x typical run time
```

With runs on nodes of their own (§7.1), the running and pending entries are
grouped by node set (entries whose nodes overlap, directly or through
others, are one group, since they go one at a time). The formula applies to
each group, and the queue ETA is the largest. The view then says "on N node
sets".

**Typical run time:**
1. the median wall time of the entries in this queue that ended `normal`
   (restart entries are left out);
2. before any has finished: the projected total of a running run (elapsed
   plus measured remaining), once it has a measured ETA;
3. before that: unknown, and the view says so.

- The view always says where the estimate comes from ("from 3 finished
  runs" / "from the current run") and marks it with `~`.
- Entries that failed before starting, or were removed, do not count.
- The view also shows the expected finish as a wall-clock time.
- While the queue is paused, the queue ETA is shown as "paused".

**Data and disk** (rows under the queue ETA): the same assumption applied
to the data each run writes. Finished runs count at their measured size,
the current run at its projection (problem-time based, see the README),
pending runs at the median of the runs that ended normally. What the
pending runs' cleanups will delete is subtracted from what is still to
come, and that is compared with the free space on `/work`, re-measured
every 30 s: yellow when tight (over 80%), red when it will not fit. Before
anything can be projected the row says "measuring"; spark does not guess
from earlier queues.

---

## 10. Phased plan

1. **Q1: core queue and CLI.**
   - Runlist parsing, the validation report, and `queue.json` with its
     requests.
   - The queue runner: start, wait for outcome, next; pause, halt, end and
     resume; writing `runjob.cfg` per entry.
   - `spark rl -y / -n / -d / --resume`, `spark queue status / pause /
     resume / halt / end / add / rm / mv / flags / export`, queues in
     `spark ls`, and the job view's "runlist: N of M".
   - Behaviour tests on the stub cluster: the queue goes on after error,
     stop and kill; pause, halt, lost runner, a refused entry, two queues,
     settings changed mid-queue.
2. **Q2: queue view.** The curses view of §8.3, the ETA of §9, and Enter
   into the job view. tmux tests, and `tests/demo.py --runlist` with a fake
   queue.
3. **Q3: queue form.** The settings form of §8.2 with the run list, the
   per-entry flags, the "runs differ" summary, the existing-results
   confirmation, and `c` from the queue view.
4. **Q4: runs on nodes of their own** (§7.1). Per-entry nodes, the
   scheduler with reserved nodes, per-node failures (§6.2), `spark queue
   nodes` / `retry`, the node picker (`n`), the view and ETA with several
   runs going, and resume taking over every running job.

Each phase ends with a `TESTING.md` checklist for the cluster.

---

## 11. Decisions

1. **Unreachable node at entry start:** the runs on that node fail or are
   skipped; runs on other nodes go on, and the queue then ends as failed
   (§6.2). (Before Q4 the whole queue failed at once; with runs going on
   other nodes, that would have meant abandoning or killing them.)
2. **No `rl`-style per-folder-cfg mode;** `rl` stays available for that.
3. **Results for the extra confirmation:** `d3plot` files (§6.1).
4. **Runs of one queue in parallel** (Q4, §7.1): only through nodes set per
   run, never by splitting the queue's own nodes. A run that waits for its
   nodes reserves them, so later runs cannot overtake it for ever.
