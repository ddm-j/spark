# spark

A modern runner for MPP LS-DYNA jobs on the in-house cluster (nodes
n005–n012). It works alongside the legacy `runjob`/`rj` (v2.08); it does not
replace it. The two tools share only `runjob.cfg`, and spark never modifies
rj's binary or files. See [docs/KICKOFF.md](docs/KICKOFF.md) for the full
brief.

**Status: runlists done (Q1-Q3).** Phase 1 added the core library and
compat mode, Phase 2 detached runs, Phase 3 the job view, Phase 4 the
config form. Runlists (queues of jobs, like `rl`) are described in
[docs/RUNLIST.md](docs/RUNLIST.md): Q1 added the queue engine and CLI, Q2
the queue view, Q3 the queue form.

## Requirements

- The system Python 2.7.5 (RHEL/OL7), standard library only. Nothing is
  installed with pip.
- The code also runs under Python 3, so a later port should be small.

## Usage

```bash
bin/spark run                 # config form, then save runjob.cfg and run (see below)
bin/spark run -y              # detached run with runjob.cfg as is; opens the job view
bin/spark run -y -d           # same, but return immediately
bin/spark run -y -n           # dry run: command, node status, exact cleanup list
bin/spark attach [dir]        # open the job view (q quits; the job keeps running)
bin/spark attach --plain      # plain `tail -f`-style output instead (Ctrl-C detaches)
bin/spark stop [dir]          # graceful stop: sw1. to d3kil (asks first; -y to skip)
bin/spark kill [dir]          # force kill, then license cleanup (asks first; -y to skip)
bin/spark ls                  # your jobs (and runlist queues), in all directories

bin/spark run --compat -y     # foreground, exactly like runjob v2.08
bin/spark check               # how rj and spark each read ./runjob.cfg
bin/spark versions -v         # LS-DYNA versions in the registry
```

### No runjob.cfg yet

If the run directory has `dyn.k` but no `runjob.cfg`, spark starts from the
**default runjob.cfg** (see [Site configuration](#site-configuration)):
`spark run -y` and `spark run --compat -y` copy it in (a dry run only says
it would), and the form starts from it and writes `runjob.cfg` when you
save. Without `dyn.k` nothing is copied and spark stops. rj itself stops
when `runjob.cfg` is missing.

### Config form (`spark run`)

Plain `spark run` on a terminal opens a form with the six `runjob.cfg`
settings, shown with what they mean on this cluster:

```
 spark run  /home/user/jobs/crash01
 Nodes     >[x] n005  free
            [x] n006  busy: ls-dyna_mpp_s_R14 (pid 81492)
            [ ] n007  unreachable: no answer within 20 s
            ...
             checked 14:02:11   (r = check again)   2 nodes, 64 ranks
 Version    1420s    14.2.0 single
 Memory     500 Mwords   = 2.0 GB per rank, 64 GB per node (single)
 Infmak     [ ] no infmak file
 Restart    [ ] new run  (no d3dump01 here)
 Clean      [x] deletes 4: d3hsp d3plot d3plot01 glstat
 Command    mpirun -r ssh -genv I_MPI_DYNAMIC_CONNECTION=0 -hosts n005,n006 ...
```

| Key | Action |
|---|---|
| Up / Down | Move between rows |
| Space | Change the row: tick a node or flag, open the version list |
| Left / Right | Previous / next version (on the Version row) |
| digits, Backspace | Memory in megawords (on the Memory row) |
| Enter | Save `runjob.cfg` and run (the job view opens, as with `run -y`) |
| `w` | Save `runjob.cfg` only |
| `q` / Esc | Quit without saving (asks first if anything changed) |
| `r` | Check the nodes again (otherwise every 15 s) |

- **Nodes** are checked over ssh while the form is open. An unreachable
  node must be deselected before running; a busy one asks for confirmation
  (the job then waits for it, and `s` in the job view cancels).
- **Memory** shows the GB per rank and per node (32 ranks) for the
  version's precision.
- **Restart** can only be ticked when `d3dump01` exists. **Clean** lists
  exactly what would be deleted, and says when a restart skips it.
- **Command** is the exact mpirun line that will run.
- **Saving** changes only the keyword lines (`nodes: 5 6`, ...); comments
  and layout stay. The result is re-read with rj's rules and spark's and
  must give exactly the values in the form, so rj keeps working with it
  (checked against the compiled runjob v2.08 on all 82 recorded edge
  cases). The previous file is kept in `.spark/runjob.cfg.bak`.
- Without a terminal, `spark run` stops and points to `spark run -y`.

### Detached runs (`spark run -y`)

- **Config and checks.** spark reads `runjob.cfg` with the strict parser.
  Keys missing from it come from the default runjob.cfg. It then checks
  everything: nodes, version, `dyn.k`, the restart dump, and the path.
- **Launch.** It hands the job to a **supervisor** that runs in its own
  session with no terminal. Closing the terminal, losing ssh, or quitting
  `screen` does not affect the job.
- **What the supervisor does:**
  - waits while nodes are busy; cleanup happens only after the wait;
  - deletes the strict list of LS-DYNA output files, which spares user
    files such as `scripts/` and `status_*`;
  - starts mpirun in its own process group, with all output in `spark.log`;
  - releases the license afterwards, as rj does;
  - records the outcome: `normal`, `stopped`, `error`, `killed`,
    `cancelled`, `failed` or `unknown`.
- **Only the supervisor writes `d3kil` or signals mpirun.** `spark stop` and
  `spark kill` queue a request in `.spark/requests/`, so they work from any
  host that sees the run directory. A stop writes `sw1.` exactly once. A
  kill does what you would do at the terminal: Ctrl-C (SIGINT) to mpirun's
  process group, then Ctrl-C again one second later. Intel MPI passes the
  first one to LS-DYNA, which only stops at its sense-switch prompt; the
  second makes mpiexec abort. If mpirun is still alive `kill_grace` seconds
  later, spark sends SIGTERM, then SIGKILL.
- **If the supervisor itself dies,** `spark ls` shows `supervisor lost`.
  `spark kill`, run on the host that started the job, then kills mpirun
  directly and still releases the license.
- **Files written:** `spark.log` and `.spark/`, which holds `state.json`,
  `job.json`, `appfile`, `supervisor.log`, `license.log`, and `logs/` with
  earlier `spark.log` files. Jobs are also listed in `~/.spark/jobs/`.

### Job view (`spark attach`)

One screen to watch and manage a job. Closing it never affects the job.

| Key | Action |
|---|---|
| `q` or Ctrl-C | Close the view. The job keeps running; `spark attach` reopens it. |
| `s` | Graceful stop: `sw1.` to `d3kil`, after a confirmation popup (`y` confirms, any other key goes back). While the job is still waiting for nodes, `s` cancels it instead. |
| `K` | Force kill after a confirmation popup: Ctrl-C twice to mpirun, then license release. Lower-case `k` does nothing. |
| `1` / `2` / Tab | Progress tab / Output tab |
| Up, Down, PgUp, PgDn, Home, End | Scroll the Output tab; End goes back to following |

- **Progress tab:**
  - state (waiting, running, stopping, killing, finished with its outcome);
  - nodes, version and precision;
  - progress bar (problem time against termination time), cycle, dt and a dt trend;
  - speed, with an ETA measured from the cycle lines. LS-DYNA's own estimate is shown alongside; the measured ETA is usually much better.
  - elapsed time, d3plot and restart dump counts;
  - data written so far, the rate and the projected total at the end, and
    the free space on `/work` (see *Data and disk space* below);
  - warning and error counts by message number. A `+` means LS-DYNA stopped printing that one after 50.
  - recent events (sense switches, terminations, Ctrl-C), and the license messages once the job ends.
- **Output tab:** `spark.log`, following like `tail -f`, with scrollback.
- **Where the numbers come from:** everything is read from `spark.log`. The termination time comes from LS-DYNA's own `termination time = ...` line, with `d3hsp` as a fallback. `status.out` is used for LS-DYNA's estimate when it is newer.
- **Plain ASCII on purpose:** the view works on any terminal, including PuTTY. It needs at least 50x12 characters.
- **Without a terminal** (e.g. in a script), `spark attach` and `spark run -y` fall back to the plain output.

### Data and disk space

The job view and the queue view show how much data a run writes and
whether it will fit on the data disk:

```
 Data      41.2 GB so far, ~1.8 GB/h   ->  ~96 GB at the end
 Disk      /work  212 GB free   ~55 GB still to come
```

- **Measured by the supervisor:** every 30 s (`data_poll`) it adds up the
  files the run has written since it started (everything; results dominate)
  and records them with the problem time, in `.spark/data.json`.
- **Projected with problem time:** LS-DYNA writes output on problem-time
  intervals, so the final size is the data so far plus the recent rate
  (bytes per unit of problem time) up to the termination time. The first
  d3plot state (the geometry) is left out of the rate. Until a few states
  are written it says "measuring".
- **The queue:** finished runs at their actual size, the current run at
  its projection, and each pending run at the median of the runs that
  ended normally (the current projection before any has). The space the
  pending runs' cleanups will free (their old results) is subtracted from
  what is still to come.
- **Free space is measured again every 30 s**, since others write to the
  same disk. Yellow `! tight` when what is still to come needs more than
  80% of it, red `! will not fit` when it needs more than all of it.
- **The disk** is `/work`, or `[data] disk = PATH` in `spark.ini`. Where
  that does not exist, spark measures the run's own filesystem.

### Runlists (`spark rl`)

`spark rl runlist.dat` runs a list of run directories one after another on
one set of nodes, like `rl`. The file has one directory per line: absolute,
or relative to the runlist's own directory. The full design is in
[docs/RUNLIST.md](docs/RUNLIST.md).

```bash
bin/spark rl -n runlist.dat           # dry run: check every run, change nothing
bin/spark rl                          # runlist.dat here (like rl): the queue form, then the queue view
bin/spark rl -y -d runlist.dat        # start without asking, return at once
bin/spark rl -y --cfg team.cfg --restart 4 runlist.dat
bin/spark queue                       # the queue view (q closes it; the queue keeps going)
bin/spark queue status                # the same, as plain text (ok / FAIL / skip per run)
bin/spark queue pause                 # start no more runs (those going finish); resume continues
bin/spark queue halt                  # stop the running jobs (sw1.) and pause
bin/spark queue add DIR | rm N | mv N --to M | flags N --restart
bin/spark queue nodes N --nodes 9,10  # run N on nodes of its own, alongside the others
bin/spark queue nodes N --default     # back on the queue's nodes
bin/spark queue retry                 # runs failed or skipped on a dead node: back in the queue
bin/spark queue settings --memory 800 # for the runs not started yet
bin/spark rl --resume runlist.dat     # continue an ended, failed or lost queue
```

- **The queue form** (`spark rl` on a terminal) sets nodes, version,
  memory and clean for the whole queue, and restart/infmak per run (`r`/`i`).
  It shows how each run's `runjob.cfg` compares ("3 without runjob.cfg,
  1 differ (memory)") and why a run cannot start. You can reorder (`u`/`d`),
  remove (`x`) and add (`a`) runs, and load the settings from one run's
  `runjob.cfg` (`l`). Enter starts the queue, asking first about busy nodes
  and about `d3plot` results the cleanup would delete.
- **One config for the whole queue.** Nodes, version, memory and clean
  start from `--cfg FILE`, else the last queue from this runlist, else the
  default runjob.cfg. Each run's `runjob.cfg` is written from them when the
  run starts (old file in `.spark/runjob.cfg.bak`), so `rj` there later runs
  the same way. Restart and infmak are set per run (`--restart`/`--infmak`
  with numbers or paths, or `spark queue flags`).
- **Everything is checked first:** `dyn.k`, the restart dump, the path, the
  cfg rj would read, the nodes. Runs that would lose `d3plot` results to the
  cleanup need an extra confirmation (`--delete-results` with `-y`).
- **Runs on nodes of their own.** When nodes free up mid-queue, give runs
  that have not started their own nodes (`n` in the queue view, or
  `spark queue nodes N --nodes 9,10`). Such a run starts as soon as no run
  of the queue is on those nodes, so two (or more) runs go at once. Runs on
  the same nodes still go one at a time, in queue order, and a run waiting
  for its nodes keeps its place: later runs cannot take them first.
- **The queue goes on** after an error, a stop (`spark stop`) or a kill of
  a job, and past a run that cannot start (e.g. its `dyn.k` is gone), as
  `rl` does. A **node that is unreachable** when a run is due to start fails
  that run and skips the runs not started on that node; runs on other nodes
  go on, and the queue ends as failed. `spark queue retry` (while it runs)
  or `spark rl --resume` (after) runs them once the node is back.
- **Each run is an ordinary spark job:** `spark attach`, `stop` and `kill`
  work in its directory, and the job view shows `runlist 4/30`.
- **The queue runner is detached** like a job's supervisor. If it dies, or
  you stop it to pick up a new version of spark (`kill <runner pid>`, shown
  by `spark queue status`), the running jobs keep going; `spark rl --resume`
  takes them over.
- **Queue view** (`spark queue`, or `spark rl` without `-d`):

  ```
   spark queue  /home/user/jobs/runlist.dat                running   2 of 5
   Settings   n005 n006  1420s  500 Mwords  clean
   Queue ETA  ~ 1h 47m  (finishes ~Fri 16:25)   3 runs left x ~30m, from 1 finished run
   Current    #3 case03
              [#######-----------]  36.7%   t 3.667E-01 / 1.000E+00   ETA 19m
   ------------------------------------------------------------------------
     #  St    R I  Path       Result                       Wall
     1  ok    . .  case01     normal                       30m 02s
     2  FAIL  . .  case02     not started: dyn.k not found
  >  3  run   . .  case03                                  11m 40s
     4  .     . .  case04
  ```

  | Key | Action |
  |---|---|
  | Up/Down, PgUp/PgDn, Home/End | select a run (follows the current one until you move) |
  | Enter | the job view of the selected run; `q` there comes back |
  | `p` | pause after the current run / resume |
  | `s` / `K` | stop (`sw1.`) / force kill the current run; the queue goes on |
  | `H` | halt: stop the current run and pause the queue (`y` gracefully, `K` kill now) |
  | `E` | end the queue (when no run is going), e.g. to start a new one |
  | `u` / `d` | move the selected run up / down (runs not started yet) |
  | `a` | add a directory after the selected run (Tab completes) |
  | `x` | remove the selected run (not started yet) |
  | `r` / `i` | toggle restart / infmak of the selected run |
  | `c` | the queue form, for the settings of the runs not started yet |
  | `q` or Ctrl-C | close the view; the queue keeps going |

  `s`, `K`, `H` and `x` ask first. **The queue ETA** assumes the runs are
  variants of one case: it takes the median wall time of the runs that
  ended normally (restarts left out) or, before one has, the projected
  total of the current run, and says which.
- **Files:** `.spark/queues/<runlist name>/` next to the runlist holds
  `queue.json`, `requests/`, `runner.log` and `history/`. spark never writes
  to the runlist file itself; `spark queue export` writes the runs not yet
  finished as a plain runlist.

### Compat mode (`spark run --compat -y`)

`spark run --compat -y` builds the same command line as runjob v2.08, byte
for byte. It also deletes the same files and waits on busy nodes the same
way. It runs in the foreground, like rj. On Ctrl-C, mpirun dies but spark
survives and still releases the license, as with rj.

Compat mode differs from v2.08 only where v2.08 crashes, deletes data too
early, or runs something it shouldn't (KICKOFF.md §3.5):

| Situation | runjob v2.08 | spark --compat |
|---|---|---|
| Busy-node check | runs after the cleanup | runs **before** the cleanup |
| Node down / ssh fails | Fortran crash | clear error; nothing deleted or launched |
| cfg crash / uninitialized value (e.g. `memory: 2000M`, missing line) | crash or garbage | error naming the line, with a hint |
| Missing `dyn.k` / `d3dump01` (restart) / `infmak` | LS-DYNA fails later | refused up front |
| Path with spaces or shell characters; command > 500 chars | broken or silently truncated command | refused |
| Command file | `./appfile`, run via `/bin/sh` | `.spark/appfile`, run without a shell |
| `kill_by_pid` left over from an earlier run | executed | ignored (freshness check) |
| `kill_by_pid` in an unexpected format | `lstc_qkill` with a garbage target | skipped, with the line shown |
| `runjob.cfg` missing (but `dyn.k` there) | stops | copies the default runjob.cfg in |

## Site configuration

Site files are found through `$SPARK_DYNA_HOME`. It is not `SPARK_HOME`,
which would collide with Apache Spark. When the variable is unset, spark
uses the `site/` directory of this checkout.

| File | Purpose |
|---|---|
| `$SPARK_DYNA_HOME/versions.ini` | version key → binary directory, name, extra args (the v2.08 table, as data) |
| `$SPARK_DYNA_HOME/defaults.cfg` | the default runjob.cfg, unless `default_cfg` points elsewhere |
| `$SPARK_DYNA_HOME/spark.ini` | supervisor settings (heartbeat, kill grace, status polling (off), busy retry, data_poll), `[run] default_cfg` and `[data] disk` (default `/work`) |
| `~/.spark/spark.ini` | per-user overrides of `spark.ini` |

**The default runjob.cfg** is what a run directory without `runjob.cfg`
starts from. Point to it in `spark.ini`, for the site or for yourself:

```ini
[run]
default_cfg = /path/to/team/runjob.cfg   ; ~ and $VARS work; relative = next to this spark.ini
```

`~/.spark/spark.ini` wins over the site file; with neither set,
`$SPARK_DYNA_HOME/defaults.cfg` is used. The file must be a complete
runjob.cfg that rj and spark read the same way, since the copy is used by
both; spark refuses one that is not (`spark check /path/to/it` shows why).

For detached runs and `spark check`, keys missing from `./runjob.cfg` are
filled in from the default runjob.cfg. Compat mode reads `./runjob.cfg`
alone, exactly as v2.08 does.

## Layout

```
bin/spark              launcher
spark/                 cfg.py (legacy + strict parsers), fortran.py (gfortran read emulation),
                       registry.py, command.py, cleanup.py, cluster.py, license.py,
                       preflight.py, legacy_run.py (compat), launch.py + supervisor.py +
                       jobstate.py (detached runs), control.py (ls/stop/kill),
                       parse_dyna.py (LS-DYNA output), follow.py (plain attach),
                       cli.py, proc.py, sitecfg.py
                       defaults.py (default runjob.cfg), cfgwrite.py (saving runjob.cfg)
                       runlist.py (spark rl: parse, validate, start/resume),
                       qstate.py (queue files), qrunner.py (queue runner),
                       qcontrol.py (spark queue)
spark/tui/             job view: model.py (what), render.py (layout), app.py (curses);
                       form.py (config form); queue view: qmodel.py (incl. the queue
                       ETA), qrender.py, qapp.py
site/                  default SPARK_DYNA_HOME (versions.ini, defaults.cfg, spark.ini)
legacy/                runjob.f v2.08 + example runjob.cfg (reference only, untouched)
tests/                 unit, golden, behaviour and TUI tests; stubs/ = fake cluster
tests/golden/          outputs recorded from the real v2.08 binary
tests/artifacts/       real LS-DYNA output captured on the cluster (redacted)
tests/tools/           make_golden.py, fuzz_compat.py (need gfortran + Python 3)
```

## Development

```bash
tests/run_tests.sh               # Python 2.7.5 (CentOS 7 container) + Python 3
tests/run_tests.sh local         # with the local `python` (e.g. on the head node)
tests/run_tests.sh tui           # job view in tmux, under Python 2.7.5 and 3
tests/demo.py --replay           # try the job view: fake job, fake cluster, no LS-DYNA
tests/demo.py --form             # the same, through the config form
tests/demo.py --runlist          # a fake runlist of 5 short runs, in the queue view
tests/demo.py kill -y            # ...and any spark command against that demo job
python3 tests/tools/make_golden.py        # re-record golden files from legacy/runjob.f
python3 tests/tools/fuzz_compat.py 5000   # differential fuzz vs the real binary
```

The legacy parser emulates gfortran's record and list-directed reads. It is
checked three ways:

- the command line for all 39 version keys;
- 82 recorded edge cases;
- a randomized differential fuzz against the compiled `legacy/runjob.f`
  (thousands of cases, zero mismatches).

The reference compiler is gfortran 13. A few constructs mean different
things on different Fortran runtimes, such as `;`. spark treats those as
undefined and refuses them.
