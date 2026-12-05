# Phase 1 cluster checklist

This checklist is for running Phase 1 on the real cluster (head node,
Python 2.7.5). Nothing needs installing. spark runs straight from the
checkout and never touches `rj` or its install.

```bash
git clone https://github.com/ddm-j/spark.git && cd spark
git checkout claude/awesome-meitner-9u056e
SPARK=$PWD/bin/spark
```

Steps 1–4 are read-only. Steps 5–8 launch small LS-DYNA jobs. Please note
each step as pass or fail, with output where something looks wrong.

## 1. Test suite on the head node's Python

```bash
python -V                      # expect Python 2.7.5
tests/run_tests.sh local       # expect "OK" (about 65 tests, uses the fake cluster in tests/stubs)
```

## 2. Version registry

```bash
$SPARK versions -v
```

- [ ] 39 versions are listed.
- [ ] Note which versions are marked `[not on this host]`. Binaries under
  `/opt/lsdyna/bin` may exist only on the compute nodes; that is fine. The
  `/home/dmalechuk/LSTC/...` ones should be visible from the head node if
  `/home` is shared.

## 3. Same command as rj (the key check)

In a run directory where `rj` has already run (so `./appfile` exists),
without changing `runjob.cfg`:

```bash
$SPARK check
$SPARK run --compat -y -n | grep -A1 '^command:' | tail -1 | sed 's/^  //' | diff - appfile && echo IDENTICAL
```

- [ ] `check` shows rj and spark reading the file the same way, with no `*` lines.
- [ ] The diff prints `IDENTICAL`. Please try 2–3 directories with different
  versions or node counts. If it differs, send both lines.

## 4. Node status (dry run, changes nothing)

```bash
$SPARK run --compat -y -n
```

- [ ] Nodes running LS-DYNA show as `busy: ls-dyna_...`; idle nodes show as `free`.
- [ ] The listed cleanup matches what you expect rj to delete. Note:
  v2.08's patterns also delete things like `scripts/` and `status_*`, and
  compat mode keeps that behaviour on purpose.
- [ ] If a node is down, it shows as `unreachable` with the ssh message
  (rj crashes in this case).

## 5. Small real run

Use a small deck that finishes in a few minutes, in a fresh directory, with
one free node in `runjob.cfg`:

```bash
$SPARK run --compat -y 2>&1 | tee spark-run.log
cat .spark/license.log
```

- [ ] LS-DYNA output streams as it does with rj, and the run ends normally.
- [ ] The last lines read `spark: mpirun exited with code 0`, then
  `license: ran kill_by_pid` and `license: lstc_qkill <pid>@n0XX.cae.local`.
- [ ] No ghost license is left on the server.
- [ ] Neither `./appfile` nor `jobs.dat`/`path.dat` was created; spark only
  writes to `.spark/`.

## 6. Ctrl-C during a run

Start the same job and press Ctrl-C after a few cycles.

- [ ] mpirun stops, and spark prints `mpirun exited with code ...` and the license lines.
- [ ] No ranks are left on the node (`ssh n0XX ps -A | grep dyna`), and no
  ghost license remains.

## 7. Busy node wait

Set `nodes:` to a node that is running someone else's job:

- [ ] spark prints `Node n0XX Currently in Use (...)` and retries every 30 s.
- [ ] Ctrl-C cancels it with `spark: cancelled`. Nothing in the directory
  was deleted (spark checks nodes before cleaning, unlike rj).

## 8. Restart

In the directory from step 5, after a run that wrote `d3dump01`, set
`restart: Y` and run again.

- [ ] The command ends with `r=d3dump01 memory=...`, as with rj.
- [ ] The license lines show this run's PID, not the previous run's.

## 9. Artifacts needed for Phase 3 (open item §8.1)

From the runs above, please send:

- [x] full stdout of a run: received (R14, stopped with `sw1.`)
- [x] `d3hsp` (excerpt), `kill_by_pid` and `status.out`: received, see
  `tests/artifacts/r14_2/`. The real `kill_by_pid` format works with rj's
  fixed-field read, checked against the v2.08 binary.
- [x] `d3hsp` tail from a finished run, and stdout of a `sw1.` stop: received
- [x] the end of a Ctrl-C run: received. The 1st Ctrl-C only reaches the
  sense-switch prompt and the 2nd aborts, so `spark kill` now sends two.

## 10. Decisions needed (open items §8.2–8.5)

- Install location: `/opt/spark` or a shared group directory? Also, where
  should the `/home/dmalechuk/LSTC/...` binaries live long-term? Only
  `versions.ini` would change.
- ~~Ctrl-C in the coming TUI~~ Decided: `q` (and Ctrl-C) close the TUI and the
  job keeps running. `s` = graceful stop (`sw1.`), `K` = force kill; each
  opens a popup and `y` confirms. The keys are always shown at the bottom.
- Restart: is `i=dyn.k r=d3dump01` together the intended restart mode for our decks?
- Busy-node policy: keep "any `dyna` process = busy", or add per-node lock
  files to close the race between two users starting at once?
- Which Fortran compiler built the rj binary in service (`strings $(which rj)
  | grep -i -m3 'gcc\|ifort'`)? spark's legacy parser matches gfortran.
  Ordinary cfg files read the same under any compiler; only malformed
  lines might differ.

# Phase 2 cluster checklist (detached runs)

Use the same checkout and `$SPARK` as in Phase 1. Use a small deck that
runs for a few minutes. Each step needs its own run directory, or wait for
the previous job to finish. Note: a detached mpirun has no terminal and
reads stdin from `/dev/null`. If LS-DYNA or mpirun misbehaves under those
conditions, that is the most important thing to report.

## 11. Dry run

```bash
$SPARK run -y -n
```

- [ ] It shows the command, node status and the exact list of files it
  would delete, and it deletes nothing.
- [ ] It warns about any keys taken from defaults, and about anything rj
  would read differently.

## 12. Detached run and follow

```bash
$SPARK run -y            # follows the output; Ctrl-C detaches
```

- [ ] `[spark]` status lines appear: waiting (if busy), then running, then
  finished with outcome `normal`.
- [ ] Afterwards, `spark.log` holds the full LS-DYNA output, and
  `.spark/license.log` shows `kill_by_pid` / `lstc_qkill` for this run.
- [ ] `lstc_qstat` (or the usual license check) shows the license released.

## 13. Survives the terminal

Start with `$SPARK run -y -d`, then close the terminal or drop the ssh
session. Log in again:

```bash
$SPARK ls
$SPARK attach <run dir>  # Ctrl-C detaches; the job keeps running
```

- [ ] The job is still running and `ls` shows it with nodes, version and
  elapsed time.
- [ ] `attach` replays the log and follows it to the end.

## 14. Graceful stop

During a run: `$SPARK stop -y <run dir>`.

- [ ] `.spark/supervisor.log` shows `sw1.` written once to `d3kil`.
- [ ] LS-DYNA ends at its next d3kil check (about every 100 cycles) with a
  restart dump, and the outcome is `stopped`.
- [ ] A second `stop` reports "already stopping" and writes nothing.

## 15. Force kill

During a run: `$SPARK kill -y <run dir>`.

- [ ] `spark.log` ends with `Ctrl-C caught... cleaning up processes`, within
  a few seconds of the kill.
- [ ] `.spark/supervisor.log` shows two SIGINTs (signal 2) and no SIGTERM.
- [ ] mpirun and all ranks die (check `ps` on the nodes), and the outcome
  is `killed`.
- [ ] The license is released (`.spark/license.log`, `lstc_qstat`).
- [ ] No `dyna` processes are left on any node, so the next job does not
  wait as "busy".

## 16. Busy wait and cancel

Start a job while the nodes are in use, by your own run or someone else's.

- [ ] Status is `waiting`, naming the busy node. Nothing in the run
  directory was deleted yet.
- [ ] `$SPARK stop -y <dir>` while waiting gives outcome `cancelled`, and
  nothing was deleted or launched.

## 17. Control from another host

Start a job on the head node. From another host that mounts the same
directory (e.g. a workstation or node), run `$SPARK stop -y <dir>` or
`kill -y`.

- [ ] The request is carried out by the supervisor on the head node.
- [ ] `ls` on the other host shows the job only if it shares `~/.spark`.
  The job state itself is read from the run directory.

## 18. Lost supervisor (simulated failure)

During a run, find the supervisor (`ps -ef | grep _supervise`) and run
`kill -9` on it. Do not kill mpirun.

- [ ] `$SPARK ls` shows `(supervisor lost)`.
- [ ] `$SPARK kill -y <dir>` on the same host kills mpirun's process group
  (two SIGINTs, as above) and releases the license.

## 19. Second run refused

- [ ] `$SPARK run -y` in a directory with an active job is refused with a
  message naming the job.
- [ ] After a finished job, a new run moves the old `spark.log` to
  `.spark/logs/<old job id>.log`.

## 20. Artifacts and decisions for Phase 3

As well as the §9 artifacts, please send:

- [ ] `.spark/supervisor.log`, `.spark/state.json` and `spark.log` from the
  stop (§14) and kill (§15) runs.
- [ ] Should status polling be turned on (`status_poll` in `spark.ini`)?
  It writes `file` to `d3kil` every N seconds, so that LS-DYNA writes
  `status.out`. It is off until we confirm this is harmless on our version.

# Phase 3 cluster checklist (job view)

Use the same checkout and `$SPARK` as before, from the terminal you normally
use (PuTTY, a Linux terminal, `screen`/`tmux`, ...). Tell me which one it was.

## 21. Test suite, and the demo (no LS-DYNA needed)

```bash
tests/run_tests.sh local       # expect "OK" (TUI tests skip if tmux is missing)
tests/demo.py --replay         # fake job on a fake cluster, opens the job view
```

The demo is safe on the head node. Its fake `ssh`, `mpirun` and `lstc_qkill`
come first on the PATH, so nothing reaches the nodes or the license server.
Everything stays in `/tmp/spark-demo-$USER`. Try `s`, `K`, `q`, then
`tests/demo.py attach`, `tests/demo.py ls` and `tests/demo.py kill -y`.
`tests/demo.py --busy 20` starts with n006 busy, so you can try cancelling.

- [ ] The demo's job view draws correctly in your terminal, and the keys work.

## 22. Job view on a real run

```bash
$SPARK run -y                  # opens the job view straight away
```

- [ ] The screen draws cleanly, with no garbage characters or broken lines.
  The colours (if any) are readable.
- [ ] Version, revision and precision match the run.
- [ ] Once initialization is done, the progress bar shows `t ... of 6.500E-02`
  (your deck's termination time).
- [ ] Cycle, dt and the dt trend update as d3plots and flushes are written.
- [ ] After 10–20 minutes, check the ETA against what you would expect. How
  far off is LS-DYNA's own estimate shown next to it?
- [ ] The warning counts look right (a `+` after a count means LS-DYNA
  stopped printing that warning after 50).
- [ ] `2` shows `spark.log`. PgUp, PgDn and arrows scroll; End and Home work
  (they are the keys most likely to differ between terminals).
- [ ] Resizing the window redraws correctly.

## 23. Quit and come back

- [ ] `q` closes the view with "left job ... running", and the job carries on.
- [ ] `spark attach` reopens it with the full progress, not just new lines.
- [ ] Ctrl-C closes the view too and does **not** stop the job.
- [ ] Two views of the same job at once (e.g. two terminals) both work.

## 24. Stop and kill from the view

- [ ] `s` shows the stop popup, and `n` (or any key but `y`) goes back with
  "nothing done".
- [ ] `s` then `y`: the state shows `stopping`, then `finished: stopped`, and
  the events list shows the sense-switch lines.
- [ ] On another run, `K` then `y`: the state shows `killing`, then
  `finished: killed` within a few seconds, with the license messages.
- [ ] While a job waits for busy nodes, `s` offers to cancel it, and `y`
  cancels it without deleting or launching anything.

## 25. Feedback for Phase 4 (config form)

- [ ] Anything missing or noisy on the Progress tab?
- [ ] Is 50x12 enough as the minimum size, and does the layout use a wide
  terminal well?

# Phase 4 cluster checklist (config form)

Same checkout and `$SPARK` as before, from your usual terminal.

## 26. Test suite and the demo

```bash
tests/run_tests.sh local       # expect "OK"
tests/demo.py --form           # the form on the fake cluster, then the job view
```

- [ ] The form draws correctly; Up/Down, Space, Left/Right, digits and
  Backspace work. Enter runs the demo job and opens the job view.

## 27. The default runjob.cfg

Put the team default somewhere everyone can read it, and point to it:

```ini
; $SPARK_DYNA_HOME/spark.ini (everyone) or ~/.spark/spark.ini (just you)
[run]
default_cfg = /path/to/default/runjob.cfg
```

```bash
mkdir /tmp/sparktest && cd /tmp/sparktest && touch dyn.k
$SPARK check                   # "no runjob.cfg here; spark run would copy the default from ..."
$SPARK run -y -n               # dry run: "would copy", nothing copied
rm dyn.k && $SPARK run -y -n   # refused: no dyn.k and no runjob.cfg
```

- [ ] `spark check` shows rj and spark reading the default identically.
- [ ] The dry run names the right file and copies nothing.

## 28. Form on a real run directory

In a copy of a real job directory (with its `runjob.cfg`):

```bash
$SPARK run
```

- [ ] The nodes show `free` / `busy: <process>` within a few seconds, and
  match what you know is running. `r` re-checks.
- [ ] The version list (Space on Version) has every version; the labels
  make sense.
- [ ] The GB per rank and per node look right for single and double.
- [ ] The Clean list is exactly what you expect rj's cleanjob to remove (and
  nothing of yours).
- [ ] The Command line matches what rj would run (`spark check` prints rj's).
- [ ] Change a node and the memory, then `w`. Then:
  - `diff .spark/runjob.cfg.bak runjob.cfg` shows only the changed keyword
    lines;
  - **`rj` runs with the saved file** exactly as configured (the key check:
    the saved file must keep working with the old tool).
- [ ] `q` after a change asks first; `y` leaves `runjob.cfg` untouched.
- [ ] Enter starts the run and opens the job view, as `spark run -y` does.
- [ ] With a node busy, Enter asks first; the job then waits for it.

## 29. Feedback

- [ ] Anything you would want in the form that is missing (e.g. a
  per-node RAM check, remembering the last version used)?

# Runlist Q1 cluster checklist (queue engine and CLI)

Same checkout and `$SPARK` as before. You need three copies of a **small**
job (a few minutes each), e.g. `~/rltest/case01..case03`, each with `dyn.k`.
Give one of them a `runjob.cfg` with a different memory, and leave one
without a `runjob.cfg`.

```bash
cd ~/rltest
printf 'case01\ncase02\n%s/case03\n' $PWD > runlist.dat
```

## 30. Test suite and dry run

```bash
tests/run_tests.sh local       # from the checkout: expect "OK"
$SPARK rl -n runlist.dat
```

- [ ] Every run is listed with how its `runjob.cfg` compares to the queue
  settings ("matches", "differs: memory 800", "no runjob.cfg").
- [ ] The settings line shows where they came from (the default runjob.cfg).
- [ ] Nothing is written: no `.spark/queues`, no new `runjob.cfg`.
- [ ] `rm case02/dyn.k` (keep a copy): the dry run marks it `! dyn.k not
  found` and `spark rl -y` refuses to start. Put it back.

## 31. A whole queue

```bash
$SPARK rl -y -d --cfg case01/runjob.cfg runlist.dat
$SPARK queue                   # repeat while it runs
$SPARK ls
```

- [ ] The runs go one at a time, in order; `spark queue` shows `ok` for
  each finished one, `run` with the wall time for the current one.
- [ ] `spark attach case02` while it runs: the job view header says
  `runlist 2/3` (on a terminal 90+ columns wide).
- [ ] At the end: `3 runs: 3 ok`; each folder's `runjob.cfg` has the queue's
  memory; the one that differed has its old file in `.spark/runjob.cfg.bak`.
- [ ] **`rj` in one of the folders runs with the written `runjob.cfg`.**

## 32. Stop, kill, pause, halt

```bash
$SPARK rl -y -d runlist.dat    # again (no --cfg: reuses the last settings)
```

- [ ] Running it again asks for `--delete-results` (the runs have d3plot
  files now). Add it.
- [ ] `spark stop -y case01` stops run 1 (`stopped (sw1.)`), and run 2 starts.
- [ ] `spark queue pause` during run 2: "pausing"; when run 2 ends, run 3
  does not start and the state is `paused`. `spark queue resume` starts it.
- [ ] Start again; `spark queue halt` during run 1: it stops, and the queue
  pauses. `spark queue end` ends it; `spark rl --resume -y -d runlist.dat`
  runs the rest.
- [ ] `spark kill -y case02` during run 2: `FAIL killed`, and the queue goes
  on to run 3.

## 33. Editing the queue

```bash
$SPARK rl -y -d --paused --delete-results runlist.dat
$SPARK queue mv 3 --to 1
$SPARK queue rm case02
$SPARK queue add case02 --at 2
$SPARK queue settings --memory 600
$SPARK queue export
$SPARK queue resume
```

- [ ] Each command prints what it did; `spark queue` shows the new order.
- [ ] `spark queue add` of a directory without `dyn.k` is refused with the
  reason.
- [ ] Once a run has started, `rm`/`mv` on it are refused.
- [ ] The runs pick up memory 600 in their `runjob.cfg`.

## 34. Unreachable node (please do this one on a node you can make unreachable, or skip)

- [ ] With a node in the queue settings that cannot be reached, `spark rl`
  refuses to start (nothing written).
- [ ] If a node becomes unreachable mid-queue, the next run is `FAIL not
  started: n0xx unreachable`, the rest `skip`, and the queue is
  `FAILED: ...`. Once the node is back, `spark rl --resume` runs them.

## 35. Runner lost

```bash
$SPARK rl -y -d --delete-results runlist.dat
kill -9 <runner pid from "spark queue">     # while run 1 is running
$SPARK queue                   # "runner lost"
$SPARK rl -y -d --resume runlist.dat
```

- [ ] Run 1 keeps running through all of this, and the resumed queue
  carries on with run 2 when it ends.
- [ ] From another host that sees the directory, `spark queue pause` and
  `spark queue resume` work.

# Runlist Q2 cluster checklist (queue view)

Same checkout, `$SPARK` and `~/rltest` as in the Q1 checklist, from your
usual terminal (PuTTY included).

## 36. Test suite and the demo

```bash
tests/run_tests.sh local       # expect "OK"
tests/demo.py --runlist        # 5 fake runs of ~30 s on the fake cluster
```

- [ ] The view draws correctly. Run 3 turns `FAIL not started: dyn.k not
  found` and the queue goes on.
- [ ] The queue ETA appears during run 1 ("from the current run"), then
  "from 1 finished run", and roughly matches reality.
- [ ] Up/Down, PgUp/PgDn, Home/End move the selection; Enter opens the job
  view of that run and `q` comes back to the queue.
- [ ] `q` leaves the queue running; `tests/demo.py queue` reopens it.

## 37. A real queue in the view

```bash
cd ~/rltest
$SPARK rl -y --delete-results runlist.dat     # opens the view
```

- [ ] The current run's progress bar and ETA match its job view.
- [ ] `u`/`d` reorder the runs not started yet; `x` removes one (asks
  first); `a` adds a directory back (Tab completes the path).
- [ ] `r` on a run without `d3dump01` is refused with the reason, in red.
- [ ] `p` shows "pausing after this run", and the queue waits when the run
  ends; `p` again resumes.
- [ ] `s` stops the current run and the next one starts; `H` stops it and
  pauses the queue; `K` kills it and the queue goes on.
- [ ] Close the view mid-run, ssh out, log back in: `spark queue` (from the
  runlist's folder, or from inside one of its runs) shows it again.
- [ ] Resize the terminal down to 60x16 and back: no garbage.

# Runlist Q3 cluster checklist (queue form)

Same checkout, `$SPARK` and `~/rltest` as before.

## 38. The form before a queue

```bash
tests/run_tests.sh local       # expect "OK"
cd ~/rltest
$SPARK rl runlist.dat
```

- [ ] The nodes show free / busy / down within a few seconds; Left/Right
  and Space change them; the ranks count follows.
- [ ] The Runs line counts the runs without `runjob.cfg` and those that
  differ, naming the settings that differ.
- [ ] `l` on the run whose `runjob.cfg` differs loads its settings into the
  form.
- [ ] Remove `dyn.k` from one run (keep a copy), press `R`: it shows
  `! dyn.k not found`, and Enter refuses until you remove it (`x`) or put it
  back and press `R`.
- [ ] `r` on a run without `d3dump01` says there is nothing to restart from.
- [ ] With d3plot results in the runs, Enter asks "Delete existing
  results?"; `n` goes back; `y` starts and the queue view opens.
- [ ] `q` before starting writes nothing (no `.spark/queues`, no
  `runjob.cfg` changes).

## 39. Settings mid-queue

- [ ] In the queue view, `c` opens the form for the runs not started yet.
  Change the memory and press Enter: the Settings line in the view
  changes, and those runs get it in their `runjob.cfg` when they start.
- [ ] The running run is not affected.

# Data and disk space checklist

## 40. A single run

```bash
cd ~/sparktest        # a model that writes d3plots for 10+ minutes
$SPARK run -y
```

- [ ] The Data row says "measuring the rate..." at first, then after a few
  d3plot states "X so far, ~Y/h -> ~Z at the end".
- [ ] Compare Z with `du -sh` of the results once the run ends: within ~10%.
- [ ] The Disk row shows `/work` and its free space. `df -h /work` agrees
  within the rounding, and the number follows when someone writes or
  deletes on /work (it updates every 30 s).
- [ ] After the run: "Data  ... written".

## 41. A queue

- [ ] `spark rl`: the Data row says "measuring" until the first run has a
  projection, then "~X per run (current run, projected) -> ~Y for the queue";
  after the first run ends normally, "(1 finished)".
- [ ] Runs with old d3plot results that the cleanup deletes lower "still to
  come" by about their size (`du -sh` them before starting).
- [ ] To check the colours, set `[data] disk` in `~/.spark/spark.ini` to a
  small filesystem (e.g. a nearly full one): yellow `! tight`, red
  `! the queue will not fit`. Remove the setting afterwards.

# Runlist Q4 checklist (runs on nodes of their own)

## 42. Upgrading under your live queue

The queue that is running now was started by the old version. The running
job is never touched; only the queue runner is replaced.

```bash
cd <the runlist's folder>
$SPARK queue status            # note "runner pid" (also in .spark/queues/<runlist>/queue.json)
git -C <spark checkout> pull
kill <runner pid>              # SIGTERM: the runner ends; the job keeps running
$SPARK rl --resume runlist.dat # the new runner takes the running job over
```

- [ ] `spark queue` shows the same run going, with its progress, and the
  runs left as pending.
- [ ] `spark ls`: the job is still running, under the same job id.

## 43. Two runs at once

With two free nodes the queue does not use (here n009 n010):

- [ ] In the queue view, select a run that has not started and press `n`.
  The picker shows the nodes live, and "in use now by this queue" for the
  queue's nodes. Tick n009 n010 only, Enter.
- [ ] Within a few seconds the view shows a **Running** block with both
  runs, the run moves up next to the running one, and its Result column
  says "on n009 n010". `cat <its folder>/runjob.cfg`: `nodes: 9 10`.
- [ ] `ssh n009 ps -A | grep dyna` shows LS-DYNA there.
- [ ] Queue ETA says "on 2 node sets" and drops accordingly.
- [ ] When the run on the queue's nodes ends, the next run on the queue's
  nodes starts; the one on n009 n010 is unaffected.
- [ ] `s` with a pending run selected says to select the run to stop;
  with a running run selected it stops that one only.
- [ ] `spark queue nodes N --default` puts a pending run back on the
  queue's nodes.

## 44. Node failure with two node sets (optional)

Only if you can make a node unreachable safely: with runs on n005 n006 and
on n009 n010, make n009 unreachable before its next run starts.

- [ ] That run is `FAIL  not started: n009 unreachable`, the pending runs on
  n009 are `skip`, the header says "running; n009 unreachable", and the
  runs on n005 n006 go on.
- [ ] Once n009 is back, `spark queue retry` puts them back and they start.
