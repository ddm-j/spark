# Real LS-DYNA artifacts

Captured on the cluster and given to spark as reference formats. Phase 3
parsers are tested against these, and the fake LS-DYNA in `tests/stubs/`
copies their layout.

## r14_2/ (R14.2 MPP single precision, Intel MPI 2018, n005+n006, 64 ranks)

| File | Notes |
|---|---|
| `kill_by_pid` | Complete. One line per node: `ssh -x nXXX 'kill -9 PID PID ...'`, one PID per rank. rj's fixed-field read gives the first PID on the first node (checked against the v2.08 binary; see `KILL_CASES`). |
| `status.out` | Complete. Written after `echo file > d3kil`. It holds only time estimates, with no cycle or simulation time. |
| `d3hsp.excerpt` | Three pieces joined: `head -150`, `grep -n -A8 "termination time"` (so those lines keep their `NNNN:` / `NNNN-` prefixes), and `tail -100`. The run was still going (failed-element reports at t=0.0558 of 0.065), so there is no termination block. The "Issued by" name and the license server are redacted. Input paths and the company were redacted at the source. |
| `d3hsp.tail` | `tail -100` of a run that finished normally (t=0.0598, 506001 cycles, 3h23m). |
| `stdout_sw1_stop.log` | Complete stdout (`rj 2>&1 \| tee`) of a run stopped by hand with `echo sw1. > d3kil`. It contains `*** Sense switch: sw1. detected in kill file` and `*** termination due to sense switch: sw1. ***`, and `N o r m a l    t e r m i n a t i o n` is printed **twice**. |
| `stdout_ctrlc.log` | stdout of a run stopped with Ctrl-C under rj. It ends mid-warning, because Ctrl-C also killed `tee`, so the real ending was not captured. |
| `stdout_ctrlc_end.log` | The end of a Ctrl-C run, captured without `tee`. The 1st Ctrl-C gives `[mpiexec@…] Sending Ctrl-C to processes as requested`, `Press Ctrl-C again to force abort`, and LS-DYNA waits at ` .enter sense switch:`. The 2nd gives `Ctrl-C caught... cleaning up processes` / `APPLICATION TERMINATED WITH THE EXIT STRING: job ending due to timeout = -1`. The mpiexec hostname is redacted. |

What stdout gives us, so the TUI does not need `d3hsp` or `status.out`:

- cycle lines: `%8d t %.4E dt %.2E <event, 29 wide><mm/dd/yy hh:mm:ss>`; events include `write d3plot file`, `flush i/o buffers` and `write d3dump01 file`
- `termination time                  = 6.500E-02`, printed once after initialization
- the estimated-time block (the same text as `status.out`)
- warnings: `*** Warning NNNNN (XXX+NNN) (processor # N)`, then indented detail lines. After 50 of one kind: `Message NNNNN ... exceeds 50 times`.
