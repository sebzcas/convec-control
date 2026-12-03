# Dispatch and Recovery

## 1. Dispatch states

The dispatch service uses persisted dispatch states to coordinate a database claim with Redis Streams:

- `PENDING`
- `DISPATCHING`
- `PUBLISHED`
- `FAILED`
- `UNKNOWN`

The exact state is stored on the `TaskExecution`. Dispatch metadata records the attempt count, timestamps, token, message ID, and confirmation details.

## 2. Dispatch protocol

The supplied `dispatch(task_execution_id)` implementation follows a two-stage protocol.

1. Generate a dispatch token.
2. In a database transaction, lock and validate the execution. It must exist, not be deleted, have execution status `PENDING`, and have dispatch status `PENDING`.
3. Increment the dispatch attempt count and mark the execution `DISPATCHING`, recording the timestamp and token.
4. Outside the database transaction, invoke the Redis Lua dispatch operation.
5. Conditionally update the database row using the execution ID, `DISPATCHING` state, and matching token.

The conditional update prevents an obsolete dispatch attempt from overwriting a newer claim.

### Dispatch sequence

The following sequence diagram illustrates the dispatch protocol, including the database claim, Redis-side idempotent message creation, and conditional persistence of the dispatch result.

```mermaid
sequenceDiagram
    participant C as Control
    participant DB as PostgreSQL
    participant R as Redis Streams

    C->>DB: Lock TaskExecution
    DB-->>C: Verify PENDING / PENDING
    C->>DB: Set DISPATCHING + dispatch_token
    C->>R: Execute DISPATCH_LUA
    Note over R: Check dispatch index<br/>Reuse existing message or XADD
    R-->>C: message_id + deduplicated
    C->>DB: Conditionally record dispatch result
    Note over DB: Update PUBLISHED only if dispatch_token matches
    DB-->>C: Dispatch result
```

## 3. Redis-side idempotency

The Lua script checks a Redis hash index for the execution ID. If an indexed stream message still exists, the script returns that message ID rather than appending another message. Otherwise it appends a new stream entry and updates the index.

This makes the Redis append idempotent while the indexed message remains available. It does not make Redis and the relational database one atomic transaction.

## 4. Dispatch outcomes

After Redis returns:

- a successful dispatch is conditionally recorded as `PUBLISHED`, with message ID and confirmation metadata;
- known authentication, authorization, data, or response errors are classified as `FAILED`;
- other Redis errors are classified as `UNKNOWN`;
- if the claim token no longer matches, the old attempt does not overwrite the current state.

A lost claim after Redis accepted a message is an uncertain cross-system outcome. Recovery must inspect Redis rather than assume that no message was created.

## 5. Message inspection

`inspect_dispatch_message()` checks the dispatch index and, when necessary, the message ID saved in dispatch metadata. It checks the exact stream entry and the consumer group's pending-entry list.

The result is conceptually one of:

- `FOUND` — the message exists in the stream or remains pending in the consumer group;
- `MISSING` — no corresponding stream or pending entry is found;
- `UNAVAILABLE` — Redis could not be inspected reliably.

A missing consumer group (`NOGROUP`) is treated as an empty pending-entry result by the supplied implementation.

## 6. Control recovery loop

`manage_dispatches()`:

1. Changes stale `DISPATCHING` claims to `UNKNOWN` when their `dispatching_at` exceeds the configured timeout, clearing the claim timestamp/token.
2. Examines pending executions whose dispatch state is `PENDING`, `FAILED`, `UNKNOWN`, or `PUBLISHED`.
3. Dispatches `PENDING` executions as initial candidates.
4. Inspects Redis for `FAILED`, `UNKNOWN`, and `PUBLISHED` executions.
5. If Redis is unavailable, skips recovery rather than guessing.
6. If the message is found, records `PUBLISHED`.
7. If the message is missing, locks and revalidates the execution and policy before returning it to `PENDING` and dispatching again.

Control does not redispatch `RUNNING` or terminal executions.

## 7. Redis dispatch policy

Supplied defaults:

| Setting | Default |
|---|---:|
| `max_redispatches` | `0` |
| `dispatch_timeout` | `60` seconds |
| `dispatching_timeout` | `30` seconds |
| `redispatch_interval` | `0` |
| `redispatch_statuses` | `UNKNOWN` |

The attempt counter includes the initial dispatch. `max_redispatches=1` permits one additional dispatch beyond the initial attempt. The default status list means `FAILED` and `PUBLISHED` are not automatically eligible for redispatch.

## 8. Runtime pending-entry recovery is different

Runtime uses Redis consumer-group pending-entry recovery (`XAUTOCLAIM`) for messages that remain pending. This is not the same as Control's dispatch-state recovery. See Runtime's [execution lifecycle](../../convec-runtime/docs/execution-lifecycle.md).

## 9. Delivery guarantee

Do not describe this protocol as exactly-once delivery. The database claim, Redis Lua operation, and database result update are separate operations. Duplicate messages can occur; Runtime lease acquisition and execution-state validation protect the actual execution boundary.
