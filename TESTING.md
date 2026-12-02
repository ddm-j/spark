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
tests/run_tests.sh local       # expect "OK" (about 42 tests, uses the fake cluster in tests/stubs)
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

- [ ] `spark-run.log` (full stdout) from a normal run, ideally R14–R16
- [ ] `d3hsp`, `kill_by_pid` and `status.out` (if present) from that run
- [ ] stdout from a run stopped with `echo "sw1." > d3kil`
- [ ] stdout from the Ctrl-C run (step 6)
- [ ] the exact first line of a real `kill_by_pid`. spark currently assumes
  `ssh -x n005 kill -9 12345`. If the real format differs, rj's
  `lstc_qkill` call is already wrong today.

## 10. Decisions needed (open items §8.2–8.5)

- Install location: `/opt/spark` or a shared group directory? Also, where
  should the `/home/dmalechuk/LSTC/...` binaries live long-term? Only
  `versions.ini` would change.
- Ctrl-C in the coming TUI: detach (job keeps running) or kill (rj habit)?
- Restart: is `i=dyn.k r=d3dump01` together the intended restart mode for our decks?
- Busy-node policy: keep "any `dyna` process = busy", or add per-node lock
  files to close the race between two users starting at once?
- Which Fortran compiler built the rj binary in service (`strings $(which rj)
  | grep -i -m3 'gcc\|ifort'`)? spark's legacy parser matches gfortran.
  Ordinary cfg files read the same under any compiler; only malformed
  lines might differ.
