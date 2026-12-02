# spark

A modern runner for MPP LS-DYNA jobs on the in-house cluster (nodes
n005–n012). It works alongside the legacy `runjob`/`rj` (v2.08); it does not
replace it. The two tools share only `runjob.cfg`, and spark never modifies
rj's binary or files. See [docs/KICKOFF.md](docs/KICKOFF.md) for the full
brief.

**Status: Phase 1 (core library + compat mode).** Detached runs, the TUI and
the config form come in later phases.

## Requirements

- The system Python 2.7.5 (RHEL/OL7), standard library only. Nothing is
  installed with pip.
- The code also runs under Python 3, so a later port should be small.

## Usage

```bash
bin/spark run --compat -y     # launch ./dyn.k exactly like runjob v2.08
bin/spark run --compat -y -n  # dry run: command, node status, cleanup list
bin/spark check               # how rj and spark each read ./runjob.cfg
bin/spark versions -v         # LS-DYNA versions in the registry
```

`spark run --compat -y` builds the same command line as runjob v2.08, byte
for byte. It also deletes the same files and waits on busy nodes the same
way. On Ctrl-C, mpirun dies but spark survives and still releases the
license, as with rj.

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

## Site configuration

Site files are found through `$SPARK_DYNA_HOME`. It is not `SPARK_HOME`,
which would collide with Apache Spark. When the variable is unset, spark
uses the `site/` directory of this checkout.

| File | Purpose |
|---|---|
| `$SPARK_DYNA_HOME/versions.ini` | version key → binary directory, name, extra args (the v2.08 table, as data) |
| `$SPARK_DYNA_HOME/defaults.cfg` | site defaults (runjob.cfg format) |
| `~/.spark/defaults.cfg` | per-user defaults; these override the site defaults |

`runjob.cfg` in the run directory takes priority over both defaults files.
The defaults files only fill in keys it leaves out. In Phase 1, the layered
defaults are used only by `spark check`; compat mode reads `./runjob.cfg`
alone, exactly as v2.08 does.

## Layout

```
bin/spark              launcher
spark/                 cfg.py (legacy + strict parsers), fortran.py (gfortran read emulation),
                       registry.py, command.py, cleanup.py, cluster.py, license.py,
                       legacy_run.py, cli.py, proc.py, sitecfg.py
site/                  default SPARK_DYNA_HOME (versions.ini, defaults.cfg)
legacy/                runjob.f v2.08 + example runjob.cfg (reference only, untouched)
tests/                 unit, golden and behaviour tests; stubs/ = fake cluster
tests/golden/          outputs recorded from the real v2.08 binary
tests/tools/           make_golden.py, fuzz_compat.py (need gfortran + Python 3)
```

## Development

```bash
tests/run_tests.sh               # Python 2.7.5 (CentOS 7 container) + Python 3
tests/run_tests.sh local         # with the local `python` (e.g. on the head node)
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
