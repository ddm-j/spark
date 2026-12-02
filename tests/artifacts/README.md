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
