# spark — Modern LS-DYNA MPP Job Runner (Kickoff Brief)

This brief is for Claude Code. It describes `spark`, a modern alternative to `runjob`/`rj`, the legacy Fortran program (v2.08) that launches MPP LS-DYNA jobs on our in-house HPC.

**`spark` does not replace `rj`.** `rj` stays in service for everyone and is maintained separately by someone else. `spark` is for Brandon and a small group of users. The two tools must coexist on the same cluster and in the same run directories:
- **Shared:** the only file `spark` shares with `rj` is `runjob.cfg`. Anything `spark` writes there must stay fully readable by `rj` v2.08 (see §5.1).
- **Separate:** `spark`'s own state lives under its own names (`.spark/`, `spark.log`, `~/.spark/`, `$SPARK_DYNA_HOME`). It never modifies `rj`'s binary or install.
- **Run directories:** a user may alternate between `rj` and `spark` in one directory. `spark` must not assume it launched the previous run there; for example, check `kill_by_pid` freshness.
- **Naming:** `spark` is the command name. The site env var is `SPARK_DYNA_HOME`, not `SPARK_HOME`, to avoid colliding with Apache Spark.

The repo will contain:
- `legacy/runjob.f`: the original source, the authoritative behaviour reference
- `legacy/runjob.cfg`: an example input file
- `tests/golden/runjob_golden_commands.txt`: the exact command line v2.08 builds for every version key

**Read `legacy/runjob.f` in full before writing any code.** The legacy tool is battle-tested. The new tool must start from an exact understanding of what it does. Section 3 summarizes that behaviour, but the source is the ground truth.

---

## 1. Goal

Build `spark`, a lightweight terminal tool. It has to:

1. Launch MPP LS-DYNA jobs exactly as `runjob` does today, with a compatibility mode that reproduces the legacy command lines byte-for-byte.
2. Show a **pre-launch config form**:
   - It is filled from `./runjob.cfg`, or from site defaults when that file is missing.
   - Edits are written back to `./runjob.cfg`. If no file existed, one is created.
   - Pressing Enter accepts everything as shown.
3. Run the job **detached from the user's terminal**, so a dropped ssh session never kills or orphans it. Reconnecting is just `spark attach`.
4. Provide a **curses TUI** with:
   - the raw LS-DYNA output (what `runjob` shows today)
   - progress (problem time vs. termination time) and live stats (cycle, dt, ETA)
   - graceful stop (`sw1.` written to `d3kil`) and force kill.

---

## 2. Hard constraints

| Item | Constraint |
|---|---|
| Language | **Python 2.7.5**, the RHEL/OL7 system interpreter. **Standard library only.** No pip and nothing installed on the cluster. A port to Python 3 will happen on a future HPC. Write code that eases that: `from __future__ import print_function, division, absolute_import, unicode_literals` where safe, and no Py2-only idioms that aren't needed. |
| Verified on cluster | `python -c "import curses, json, subprocess"` passes on the head node. |
| OS | Oracle Linux 7 / RHEL 7, glibc 2.17. |
| MPI | Intel MPI. Launched as `mpirun -r ssh ...` with an explicit host list. **There is no scheduler.** |
| Nodes | Hostnames `n005`–`n012`, 32 cores each (`-ppn 32`). Passwordless ssh between nodes. A shared filesystem holds the run directories. |
| License | LSTC license server. Stuck licenses are cleared with `lstc_qkill <pid>@<node>.cae.local`. |
| Terminal | Used over ssh, often inside GNU `screen`. Use **ASCII-only** borders and glyphs and basic colours, degrading cleanly to monochrome. Handle resize (`KEY_RESIZE`). |
| Install location | Not decided yet, probably `/opt/spark/` or a group-owned shared directory. Resolve every site path through a `SPARK_DYNA_HOME` env var with a sensible fallback. **Never hardcode a user's home directory.** |

Python 2.7.5 details to keep in mind:
- `subprocess` has no `DEVNULL` and no `start_new_session`. Use `open(os.devnull)` and `preexec_fn=os.setsid`.
- There is no `shlex.quote`. Use `pipes.quote`.
- There is no `pathlib` and no TOML. Use `ConfigParser` (INI) or `json`.
- `curses` has no wide-character API (`get_wch`), so keep everything ASCII.
- Use `io.open(..., encoding=...)` for text files.

---

## 3. Legacy behaviour: what `runjob` v2.08 does

Every point here was verified by compiling `runjob.f` with gfortran and running it against stubbed `ssh`/`mpirun`/`lstc_qkill`.

### 3.1 Execution order
1. **Read `runjob.cfg`.** Stop if it is missing, if 0 nodes are selected, or if the version is not recognized.
2. **Clean.** Only when `restart: N` **and** `cleand: Y`, run `rm -rf` on this list of patterns in the cwd:
   ```
   part_des adptmp disk8* d3plot* dbout* scr* runrsf* mes0* binout* d3ful* glst* d3dump* d3hsp* runfu* alevfrc.* bg_* status* matsum rbdout elout d3forc dbfsi d3iff* ndout lspost.cfile lspost.msg kill_by* dyna.lsda* mppt* switch.rd spooles.* messag d3drlf* d3eigv* ./EROSION
   ```
3. **Node-busy check.** For each requested node, run `ssh n0XX ps -A`. If any process name contains `dyna`, count down 30 s and recheck all nodes. This repeats indefinitely and Ctrl-C cancels it.
4. **Get the path** with `pwd -P`, which resolves symlinks.
5. **Write a one-line shell command to `./appfile`** (it is not an MPI appfile) and run it with `system()` in the foreground:
   ```
   mpirun -r ssh -genv I_MPI_DYNAMIC_CONNECTION=0 -hosts n005,n006 -ppn 32 -np 64 \
     <bindir>/<binary> [plabels=yes] i=<pwd>/dyn.k [l=infmak ][r=d3dump01 ]memory=<M>M memory2=<M>M
   ```
   - The input deck is always `dyn.k`.
   - `np` = nodes × 32.
   - `memory2` = `memory`. Units are **megawords**, not MB, despite the cfg comment.
   - `l=infmak` reads an interface segment file. `r=d3dump01` is a restart.
6. **License cleanup, after mpirun returns.**
   - Run `./kill_by_pid` to kill any leftover ranks.
   - Parse the first line of `kill_by_pid` as fixed fields: 7-char prefix, 4-char hostname, 9 chars, then the PID. This is consistent with `ssh -x n005 kill -9 12345`, but **the real format still needs confirming**; see §8.
   - Run `lstc_qkill <pid>@<host>.cae.local`.

### 3.2 Ctrl-C behaviour (must preserve the effect)
`system()` ignores SIGINT in the parent. So when the user presses Ctrl-C during a run, **mpirun dies but runjob survives** and still runs the license cleanup. This was verified by sending SIGINT to the process group.

Sending SIGINT to an LS-DYNA rank directly does **not** stop it. LS-DYNA treats `kill -2` as a sense-switch interrupt and defaults to `sw2.` (status). Force kill must target **mpirun's process group**.

### 3.3 Version table
There are 39 keys mapped to a binary directory plus a binary name. `tests/golden/runjob_golden_commands.txt` has the exact output for each.
- **Directories:**
  - `/opt/lsdyna/bin/` for 9.1, 10.1, 10.2, 11.0 and 11.1 s/d
  - `/home/dmalechuk/LSTC/MPP/` for most versions from 11.2.2 on
  - `/home/dmalechuk/LSTC/USRMAT/<ver>/` for the `*su`/`*du` sharelib (user material) builds
- `plabels=yes` is added for every version from 11.2.2 onward.
- 14.0.0 s/d uses an `F14_0_0` binary. Every other version uses `R…`.
- In the new tool this table becomes a **site registry file**, `$SPARK_DYNA_HOME/versions.ini`. Paths are data, not code.

### 3.4 Config parsing quirks (reproduce in compat mode; fix in the new parser)
- **Keywords:** the keyword must be the first token on its line, lowercase, with the colon attached (`nodes:`). `Version:` or `nodes:5` is silently ignored.
- **Column 1:** `memory:`, `infmak:`, `cleand:` and `restart:` must start in column 1. An indented line crashes. `memory` must be a plain integer; `2000M` crashes.
- **Nodes:** nodes 5–9 are matched as `' N '` with spaces both sides, so `5,6` gives 0 nodes. Nodes 10–12 are matched as a bare substring anywhere on the line, so `nodes: 5 ! not 12` selects n012.
- **Version:** substring tests where the **last match in code order wins**, regardless of position on the line. `1410s ! was 1420s` gives 14.2.0, and `1610su` gives 1610s.
  - Keys that work but aren't listed in the cfg: `1010su`, `1020s`, `1020d`.
  - Keys that are rejected: `1200d`, `1300d`.
- **Y/N fields:** anything containing `Y` or `y` counts as yes.
- **Missing lines:** the value is left uninitialized (gfortran gave `memory=0M`). The new tool should fall back to defaults.

### 3.5 Known legacy defects (do NOT reproduce outside compat mode)
- **Cleanup deletes too much.** The globs delete user files and directories; `scr*` removed a `scripts/` directory in testing. Cleanup also runs *before* the busy check. `ndout` is probably a typo for `nodout`.
- **Node down or ssh failure** crashes the tool (EOF reading `jobs.dat`).
- **No `kill_by_pid`** (LS-DYNA never started) crashes the tool at cleanup. On a restart, the *previous* run's `kill_by_pid` gets executed.
- **Long paths:** the command is read back into a 500-char buffer and truncated silently at roughly 220 chars of cwd in the worst case.
- **Paths with spaces** break the command, since nothing is quoted.
- **Busy check:** it has no locking (race between users) and only detects LS-DYNA processes.
- **Temp files:** `jobs.dat` and `path.dat` are written to the cwd.
- **Cosmetic:** "Node 10 Currently in Us" (format width truncation).

---

## 4. Architecture

```
spark run [-y] [--compat]
   ├─ load config: ./runjob.cfg  >  the default runjob.cfg ([run] default_cfg, else $SPARK_DYNA_HOME/defaults.cfg)
   ├─ config form (skipped with -y) ─► write ./runjob.cfg (legacy v2.08 layout)
   ├─ preflight: node busy/down status, version registry, dyn.k exists, path sanity
   ├─ clean (exact file list, shown in the form before deletion)
   ├─ spawn detached SUPERVISOR (double-fork + setsid, stdin=/dev/null)
   │     ├─ writes .spark/state.json  (host, supervisor pid, mpirun pid/pgid, cmd, start, status)
   │     ├─ runs mpirun ... > spark.log 2>&1   (exact command also saved to .spark/appfile)
   │     ├─ owns all writes to d3kil (queue: user stop requests, optional status polls)
   │     ├─ handles force-kill requests: SIGINT → mpirun pgid, escalate SIGTERM/SIGKILL after timeout
   │     └─ on mpirun exit: kill_by_pid (if present & fresh) → lstc_qkill → record exit code/status
   ├─ register job in ~/.spark/jobs/
   └─ open TUI (attach)

spark attach [dir]   TUI on a run dir; read-only on files + requests to the supervisor
spark ls             list jobs from ~/.spark/jobs (prune finished/dead)
spark stop [dir]     graceful (sw1.) without the TUI
spark kill [dir]     force kill without the TUI
```

Key rules:
- **The TUI never owns the job.** Quitting it, losing ssh or closing screen does nothing to the run. Reattaching just reads files again.
- **The supervisor is the only process that signals mpirun or writes `d3kil`.** The TUI and CLI send it requests through a small file-based queue in `.spark/`, so there are no new daemons and no sockets.
- **Signals are host-bound.** If `spark attach`/`kill` runs on a different host from the one recorded in `state.json`, either ssh there or say so clearly.
- **Freshness checks.** Before running `kill_by_pid`, confirm it was written by *this* run: compare its mtime with the job start and check the PIDs are plausible.
- **Clear job states:** `preflight → waiting(nodes busy) → running → stopping(sw1 sent) → finished(normal|error|killed)`, all derived from `state.json` and `spark.log`.

---

## 5. Features

### 5.1 Pre-launch config form
- **Nodes:** checkboxes for n005–n012, each with **live status** (free / busy-dyna / unreachable) from the ps-over-ssh check, refreshed periodically.
- **Version:** a selection list from `versions.ini`. No free text.
- **Memory:** an integer field labelled in **megawords**, with the equivalent GB shown for single (×4 B) and double (×8 B) precision per rank.
- **infmak / restart / clean** toggles:
  - Restart is offered only when `d3dump01` is present.
  - When clean is on, show the exact files that will be deleted.
- **Keys:** Enter accepts everything as shown, `q` aborts, and edits write `./runjob.cfg`.
- **File format:** always write the legacy v2.08 layout (header, comments, keywords in column 1, lowercase, nodes separated by spaces, plain-integer memory), so the old Fortran `runjob` can still read it during the changeover.

### 5.2 TUI (attach)
- **Output tab:** follows `spark.log` with scrollback, like `tail -f`.
- **Progress tab:**
  - progress bar = t / t_term
  - cycle, current dt, dt history (a sparkline is fine), simulated-time rate, ETA
  - nodes/version/memory, elapsed wall time, state
- **Files tab (optional, later):** run-directory summary (d3plot count/size, d3dump, messag/mes0000 errors).
- **Keys:**
  - `s`: graceful stop (`sw1.`) with confirmation. Show "pending" until LS-DYNA deletes `d3kil`; it checks the file every 100 cycles.
  - `K`: force kill, with confirmation.
  - `q` and Ctrl-C: detach from the TUI; the job keeps running. **Confirmed with Brandon.**
  - The key bar at the bottom always shows `q quit · s stop (sw1.) · K kill`. `s` and `K` each open a popup; `y` confirms, and any other key cancels.
  - Tab or 1/2/3: switch tabs.

### 5.3 Progress data sources
1. **stdout (`spark.log`):** cycle lines in the form `<cycle> t <time> dt <dt> <event> <date> <time>`, printed on output events.
2. **Termination time:** from the `*CONTROL_TERMINATION` echo in **d3hsp** once initialization is done. Do not parse `dyn.k` (includes and parameters).
3. **Optional live status:** the supervisor periodically writes `file` to `d3kil`, and LS-DYNA writes the sw2 info to `status.out` and keeps running. This must go through the same `d3kil` queue as stop requests so a status poll can never overwrite `sw1.`. Make it configurable, off by default until it is validated on the cluster.

All parsers must be written against **real captured output from our cluster** (see §8), version-tolerant, and never crash on unrecognized lines.

---

## 6. Development & test environment (cloud)

Claude Code develops in the cloud, not on the HPC. Brandon pulls the repo on the cluster to test.

- **Target interpreter:** a CentOS 7 container has the same Python 2.7.5 / GCC 4.8.5 as the cluster, with `curses` working. In this environment Docker may need to be started first: `(dockerd >/tmp/dockerd.log 2>&1 &)`, then `docker run --rm -v $PWD:/src -w /src centos:7 python ...`. **All tests run under 2.7.5 in this container.**
- **Reference binary:** compile `legacy/runjob.f` with `gfortran -std=legacy` (on the host) to cross-check compat mode.
- **Stub cluster** (`tests/stubs/`, put first on PATH):
  - `ssh`: emits `ps -A`-style output. Env vars mark nodes as busy (adds a `ls-dyna_mpp_s_R` process) or down (exit 255).
  - `mpirun`: logs its argv and starts a **fake LS-DYNA**, which replays a captured stdout log at a configurable pace, writes `d3hsp` and `kill_by_pid`, honours `d3kil` (`sw1.` → write a fake `d3dump01`, print a normal-termination line, exit; `file` → write `status.out`; delete `d3kil` after reading), and exits non-zero on SIGINT.
  - `lstc_qkill`: logs its argv.
- **Golden tests:** compat mode must reproduce `tests/golden/runjob_golden_commands.txt` exactly, plus the edge cases in §3.4.
- **Headless TUI tests:** drive the TUI inside `tmux` with `send-keys` and assert on `capture-pane` output. Cover the form, tab switching, stop/kill confirmations, resize, and detach/reattach while the fake job keeps running.
- **Behaviour tests:**
  - closing the terminal mid-run leaves the job running and reattachable
  - force kill kills the whole mpirun process group and then runs the license cleanup
  - stopping writes `d3kil` exactly once
  - an unreachable node produces a clear message rather than a crash

---

## 7. Phased plan

1. **Core library + compat mode.** Cfg parser (legacy-quirk mode and strict mode), `versions.ini` registry, command builder, cleanup list, golden tests, a `spark run --compat -y` path matching runjob's behaviour (foreground, no TUI), and stub harness v1.
2. **Supervisor + detached runs.** `state.json`, `spark.log`, the request queue, graceful stop and force kill, license cleanup with freshness checks, `spark ls`/`stop`/`kill`, and behaviour tests.
3. **TUI attach.** Output and progress tabs, parsers driven by real logs, and headless tmux tests.
4. **Config form.** Live node status, writing the cfg in legacy layout, and site/user default layering.
5. **Optional extras.** Status polling via `d3kil file`, the Files tab, job registry polish, and a deployment script that installs to `$SPARK_DYNA_HOME`.

Each phase ends with a short `TESTING.md` checklist for Brandon to run on the real cluster.

---

## 8. Open items (need input from Brandon)

1. **Real run artifacts** from one finished job (ideally R14–R16, which are the most used): stdout, `d3hsp`, `kill_by_pid`, and `status.out` if available. Ideally also one job stopped with `sw1.` and one killed with Ctrl-C. These are **required before Phase 3 parsers are finalized.**
2. **Install location** (`/opt/spark` vs. a shared group directory). Also where the `/home/dmalechuk/LSTC/...` binaries should live long-term; they are only referenced through `versions.ini`.
3. **Ctrl-C semantics in the TUI** (detach vs. kill).
4. **Restart semantics:** legacy passes `i=dyn.k r=d3dump01` together. Confirm that this is the intended restart mode for our decks.
5. **Busy-node policy:** keep "any `dyna` process = busy", or add a lock file per node on the shared filesystem to close the race between users?

---

## 9. Conventions
- Small modules with clear separation: `cfg.py`, `registry.py`, `command.py`, `cluster.py` (ssh/ps), `supervisor.py`, `parse_dyna.py`, `tui/`, `cli.py`.
- Never call `shell=True` with interpolated user paths. Build argv lists. Where a shell string is unavoidable, quote with `pipes.quote`.
- Every file the tool writes lives in `.spark/` within the run directory, except `runjob.cfg` and `spark.log`. In particular, do not write `./appfile`, which belongs to `rj`.
- **Fail loudly and clearly**, with no Fortran-style runtime crashes and no silent fallbacks to a different version or node set.
- Commit in small, tested steps. Keep `legacy/` untouched.
