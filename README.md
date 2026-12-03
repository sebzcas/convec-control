# convec-control

Part of [CloudConvection](https://github.com/sebzcas/CloudConvection).

`convec-control` is the orchestration and control-plane service of CloudConvection. It manages task definitions and instances, creates execution attempts, schedules work, dispatches eligible executions, applies retry and redispatch policies, and aggregates batch state.

```mermaid
flowchart TB
    API[REST API / Django]

    subgraph Control["convec-control"]
        Scheduler[Task Scheduler]
        Dispatcher[Task Dispatcher]
        Recovery[Recovery Manager]
        Aggregator[Task / Batch Aggregator]
    end

    subgraph Messaging["Redis"]
        Streams[Redis Streams]
    end

    subgraph Runtime["convec-runtime"]
        Consumer[Stream Consumer]
        Lease[Lease Manager]
        Executor[Task Executor]
        Handler[Handler Registry]
    end

    DB[(PostgreSQL)]
    Cloud[Cloud Platforms]

    API --> Scheduler
    Scheduler --> DB
    Dispatcher --> Streams
    Recovery --> DB
    Recovery --> Streams
    Aggregator --> DB

    Streams --> Consumer
    Consumer --> Lease
    Lease --> DB
    Lease --> Executor
    Executor --> Handler
    Handler --> Cloud
    Executor --> DB
```

It does **not** execute cloud-operation handlers. Handler execution belongs to `convec-runtime` (https://github.com/sebzcas/convec-runtime).

_See the [CloudConvection Architecture Overview](https://github.com/sebzcas/CloudConvection/blob/main/docs/architecture.md) for the overall system architecture._


## Responsibilities

- Expose task, worker, and operation-related API endpoints through the Django application.
- Coordinate task and batch lifecycle transitions.
- Create subsequent `TaskExecution` attempts when retry policy permits.
- Advance sequential batches by releasing the next blocked child execution.
- Dispatch executions to Redis Streams.
- Recover stale or uncertain dispatch states.
- Detect expired runtime leases and mark uncertain executions for reconciliation.
- Aggregate child task outcomes into parent batch state.
- Archive eligible task records.

## Main implementation areas

| Path                                                      | Responsibility                                                          |
|-----------------------------------------------------------|-------------------------------------------------------------------------|
| `apps/task_center/controllers/control_loop.py`            | Periodic task, lease, batch, dispatch, and archival management          |
| `apps/task_center/controllers/task_orchestrator.py`       | Task and batch orchestration entry points                               |
| `apps/task_center/controllers/scheduler.py`               | Scheduling integration                                                  |
| `apps/task_center/services/streams.py`                    | Stream resolution, idempotent dispatch, and dispatch-message inspection |
| `apps/task_center/services/policy.py`                     | Retry, dispatch, and batch policy parsing and evaluation                |
| `apps/task_center/services/schedule_lock.py`              | Scheduling lock support                                                 |
| `apps/task_center/views/`                                 | Task, worker, and operation API views                                   |
| `apps/task_center/models.py` and `apps/general/models.py` | Django-side data models                                                 |
| `convec_control/`                                         | Django project configuration and application entry points               |

## Control-loop overview

The supplied `run_loop_once()` implementation performs the following work in order:

1. `manage_tasks()` — synchronizes task-instance state with terminal and running executions, creates retry attempts when allowed, and advances sequential batches.
2. `manage_leases()` — detects expired leases and marks affected executions as requiring reconciliation.
3. `update_batch_parent_task_instance()` — aggregates child states for affected parent batches.
4. `manage_dispatches()` — resolves stale dispatch claims and recovers uncertain dispatches.
5. Task archival.

The control loop coordinates persisted state. It does not run the task's business handler.

## Related documentation

- [Task orchestration and lifecycle](docs/task-orchestration.md)
- [Dispatch and recovery](docs/dispatch-and-recovery.md)
- [Batch orchestration](docs/batch-orchestration.md)

## Boundary with Runtime

Control decides **what execution should be dispatched and how its state should progress**. Runtime decides **whether it can acquire the execution lease and then run the handler**. Redis messages are not a substitute for database execution ownership.


## Getting Started

### 1. Install Dependencies

It is recommended to use a Python virtual environment.

```bash
pip install -r requirements.txt
```

### 2. Configure the Service

Review the service configuration in `start.py` before starting the application.

In particular, check the host and port settings to ensure that the Control service is accessible at the expected address.

Also make sure the required database and Redis configurations are correctly configured.

### 3. Start Control

```bash
python start.py
```

