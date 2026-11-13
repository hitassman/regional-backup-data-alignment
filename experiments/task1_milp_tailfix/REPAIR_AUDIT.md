# Task1 experimental MILP — source-state model repair (2026-11-13)

## Scope and immutable constraints

These fixes apply **only** to experimental model generators on the
`experiment/task1-milp-statefix-20261113` and
`experiment/task1-milp-tailfix-20261113` branches.
Do not change `src/event_replay.py`, `src/independent_validator.py`,
`src/traffic.py`, `src/rules.py`, or the official five tables.
The best independently validated V2 Task1 schedule remains
**791.53619710248 minutes**, 23 actions, from
`experiments/task1_791_postrefine/results/best_schedule.csv`.

## Confirmed defects in earlier MILP candidate generators

1. **Phantom source depletion**. Earlier source-status binary `z[s,k]`
   was constrained in just one direction: if `z=1`, full-stage modeled
   consumption was not allowed to exceed the battery. But setting `z=0`
   could relax that constraint without establishing that the source had
   actually exhausted its battery. Thus an MILP solution could evade
   power-source accounting using artificially dead sources.
2. **Stage-start rather than stage-end viability**. Service and coverage
   could be credited using a source marked alive at the beginning of a
   long stage even though model energy was exhausted inside that stage.
   This matters especially for the explicit V2 requirement of at least
   six actually-working sources.
3. **Incorrect action serialization on wake**. When a group transitioned
   from sleep to work and a carrier-shutdown-capable RRU had `x=0` before
   and after, the previous tail prototype omitted the necessary
   simultaneous mode-4 closure. The formal simulator would therefore
   operate that RRU rather than leave it off. The exporter now emits an
   explicit `关闭/方式4` command for this case.

## Applied repairs

- `tools/task1_milp_statefix.py`: represent survival `z[s,j]` at
  each grid boundary. Apply two-way cumulative expenditure constraints:
  `spent[s,j] <= E0[s] - epsilon + M*(1-z[s,j])` and
  `spent[s,j] >= E0[s] - M*z[s,j]`.
  Survival is monotone, and each stage's source service `v`,
  working-source count, and RSRP coverage use **end-of-stage**
  `z[s,k+1]`. The power surrogate remains approximate; results
  require separate exact replay.
- `tools/task1_tail_milp.py`: take exact source energies and status from
  the certified replay at minute 600; lock all controls at/before minute
  600; optimize only future stages with the same two-way survival and
  stage-end service constraints. The exporter handles simultaneous mode-4
  closure on group wake.
- `tools/test_task1_survival_milp.py`: deterministic tests cover
  premature fake death, legitimate survival, legitimate exhaustion,
  surviving past exhaustion, and illegitimately counting an exhausted
  source among working sources.

## Important correction to prior interpretation

The V2 oracle `traffic.allocate` defines a covered Grid by existence
of an **online cell with RSRP > -100 dBm**. The older MILP's grid
incidence formula is consistent with this criterion for a *given active
RRU set*. It is inaccurate to claim that the coverage incidence rule
itself omits a business-weight condition. The actual inconsistency is
that MILP's surviving/online RRU set may differ from exact replay
because energy and traffic-driven power are approximate. Business
allocation affects cell PRB and battery power; that in turn changes
which RRUs remain active, so actual coverage can drop earlier.

## Experiments and status

- Corrected full-horizon experiment: target 790 produced a candidate
  with exact replay **791.53619710248 min** and independent audit pass.
  Other 795–800 configurations returned model-infeasible, not a formal
  proof of V2 infeasibility.
- Exact-state tail reconstruction: six 795–810 configurations returned
  model-infeasible. Exact baseline at minute 600 had nine alive sources,
  while five late sources were nearly depleted by 791.536 min.
- Regression and corrected exporter retest:
  GitHub Actions run `43424804242` succeeded, all tests passed.
- No improved certified duration was found by these repaired
  models; **791.53619710248 min** remains the certified lower bound.

## Remaining limitations, not yet solved

- Fixed full-PRB or stage-sampled power remains an imperfect predictor
  when online RRU sets change and traffic is reallocated. A solver
  status of infeasible is **not** an upper bound for real V2 Task1.
- The fixed minute-600 prefix is deliberately conservative in search
  scope: earlier power allocation may need to change to exceed 800 min.
- Stage-end survival is a coarse safety proxy; fractional battery
  depletion and reactive load changes inside stages are still exact
  only in formal replay. A practical next version should iterate
  simulator-derived no-good/energy cuts and refine stages at depletion
  events, instead of lowering all power costs with a single factor.

## Reproduction

```bash
python -m pip install -r requirements.txt highspy==1.16.0
python -B tools/test_task1_survival_milp.py
python -B tools/task1_milp_statefix.py
python -B tools/task1_tail_milp.py
```
