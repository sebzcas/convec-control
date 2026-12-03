# Task Orchestration and Lifecycle

## 1. Logical task versus execution attempt

CloudConvection distinguishes a logical task instance from an individual execution attempt:

- `TaskInstance` represents the logical task run.
- `TaskExecution` represents one concrete attempt to execute that task.
- `exec_index` identifies the attempt sequence and begins at 1.

A task may therefore have multiple execution records over its lifetime. The task instance summarizes the logical outcome, while each execution preserves the result of one attempt.

## 2. Control-loop task management

`manage_tasks()` reconciles task-instance state with execution records.

### Running synchronization

For task instances in `PENDING` or `RETRYING` whose latest execution is `RUNNING`, Control updates the logical task instance to `RUNNING`. The original `started_at` is preserved across retries rather than being reset for each attempt.

### Terminal execution processing

Control selects terminal executions whose `fetched_at` is still null. It locks the corresponding task instance and identifies the latest execution by `exec_index`.

If a terminal execution is an older attempt rather than the latest attempt, Control marks it fetched but does not use it to overwrite the current logical task state.

For the latest attempt, Control copies relevant result, error, and end-time information to the task instance and applies the outcome:

| Execution outcome | Task-instance handling |
|---|---|
| `SUCCEEDED` | Mark the logical task `SUCCEEDED` |
| `FAILED` | Evaluate retry policy; create another attempt when eligible, otherwise finish as failed |
| `TIMEOUT` | Evaluate retry policy; create another attempt when eligible, otherwise finish as timed out |
| `CANCELED` | Mark the logical task `CANCELED` |
| `NEEDS_RECONCILIATION` | Mark the logical task as requiring reconciliation |

The processed terminal execution is marked as fetched so it is not repeatedly synchronized.

### Retry creation

When policy permits another attempt, Control creates the next `TaskExecution`, moves the task instance to `RETRYING`, clears the logical task's `ended_at`, and dispatches the new execution after the database transaction.

Retry policy does not automatically retry `NEEDS_RECONCILIATION`.

## 3. Retry policy semantics

The supplied policy defaults are:

| Setting | Default |
|---|---:|
| `max_retries` | `0` |
| `retry_interval` | `0` |
| `retry_when_failed_only` | `true` |

`max_retries` counts additional attempts, not the initial attempt. With `max_retries=1`, the initial attempt (`exec_index=1`) may be followed by one additional attempt (`exec_index=2`).

With `retry_when_failed_only=true`, only `FAILED` is eligible. When false, the policy can also allow `TIMEOUT`. Eligibility also depends on the configured retry interval.

The policy is evaluated by Control; Runtime reports the execution outcome.

## 4. Sequential batch progression

For sequential batches, Control looks for the next child task instance in `PENDING` state, ordered by `zindex`. The child must have a latest execution in `PENDING` with dispatch status `BLOCKED`.

Control changes that execution's dispatch status to `PENDING` while holding the parent batch lock, then dispatches it after the transaction.

Progression stops when the parent batch is `CANCELED` or `NEEDS_RECONCILIATION`.

## 5. Cancellation and reconciliation boundary

Control is responsible for persisted lifecycle decisions. Runtime is responsible for cooperative handler interruption and reporting whether cleanup completed. If execution ownership expires or a handler's side effects cannot be safely determined, the task may require reconciliation rather than automatic retry.

## 6. Implementation note

The task lifecycle is intentionally split across `TaskInstance` and `TaskExecution`. When adding behavior, preserve the distinction between logical task state and per-attempt execution state, and ensure that only the latest attempt updates the logical task outcome.
