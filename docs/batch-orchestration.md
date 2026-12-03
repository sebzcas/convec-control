# Batch Orchestration

## 1. Parent and child task instances

A batch is represented by a parent `TaskInstance` with child task instances. The parent tracks the aggregate outcome; children represent the individual work items.

The supplied control code includes sequential progression and parent-state aggregation. The runtime explicitly rejects direct execution of a parent task instance whose definition type is `BATCH`; it executes child task executions instead.

## 2. Sequential mode

In sequential mode, Control releases one child at a time:

1. Lock the parent batch.
2. Stop if the parent is `CANCELED` or `NEEDS_RECONCILIATION`.
3. Find the next child in `PENDING` state ordered by `zindex`.
4. Confirm the child's latest execution is `PENDING` and dispatch status is `BLOCKED`.
5. Change dispatch status to `PENDING`.
6. Dispatch after the transaction.

The child completion path calls the sequential progression logic so the next eligible child can be released.

## 3. Parallel mode and concurrency

The supplied `BatchPolicy` parser defines:

| Setting | Default |
|---|---|
| `execution_mode` | `SEQUENTIAL` |
| `max_concurrency` | `200` |
| `continue_when_failed` | `true` |
| `run_interval` | `0` |

These are policy defaults. The exact parallel scheduling and failure-continuation behavior must be read together with the current `task_orchestrator.py` implementation; this document does not infer behavior from configuration names alone.

## 4. Parent-state aggregation

The control loop aggregates child states into the parent task instance. The aggregation considers success, failure, pending, cancellation, reconciliation, and active states, and updates the parent accordingly.

When changing aggregation rules, explicitly define precedence for mixed outcomes. A broad condition such as “at least one failure” must not shadow later checks for all-canceled, all-pending, or all-reconciliation states.

## 5. Operational considerations

- Keep the parent batch's state separate from each child's execution state.
- Sequential progression should be performed under a parent lock to avoid releasing multiple next children concurrently.
- A child that requires reconciliation should not be treated as an ordinary retryable failure.
- Parent aggregation should be deterministic for mixed terminal and non-terminal child states.
- Empty batches need an explicit policy rather than relying on a vacuous “all children succeeded” condition.
