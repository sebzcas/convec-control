import django.utils.timezone
import django.forms.models
import datetime

from rest_framework.exceptions import ValidationError

from apps.task_center.models import TaskExecution, Task


class RetryPolicy:
    DEFAULT_POLICY = {
        "max_retries": 0,
        "retry_interval": 0,
        "retry_when_failed_only": True,
    }

    @staticmethod
    def parse(policy: dict | None, warnings: list | None = None) -> dict:
        """
        Parse and validate retry policy.
        Invalid or missing fields will fall back to default values.

        :param policy: retry policy configuration with fields below:
          max_retries - max retry times for a task instance (default is 0)
          retry_interval - interval seconds after the last task execution finished (default is 0)
          retry_when_failed_only - retry when task execution is FAILED, rather than FAILED or TIMEOUT (default is true)
        :param warnings: optional list for collecting validation warnings
        
        :return:
        """

        policy = policy or dict()

        max_retries = policy.get("max_retries", default_value := RetryPolicy.DEFAULT_POLICY["max_retries"])
        if not (isinstance(max_retries, int) and max_retries >= 0):
            max_retries = default_value
            if warnings is not None:
                warnings.append(f'`max_retries` must be a non-negative integer')

        retry_interval = policy.get("retry_interval", default_value := RetryPolicy.DEFAULT_POLICY["retry_interval"])
        if not (isinstance(retry_interval, int) and retry_interval >= 0):
            retry_interval = default_value
            if warnings is not None:
                warnings.append(f'`retry_interval` must be a non-negative integer')
        
        retry_when_failed_only = policy.get(
            "retry_when_failed_only", default_value := RetryPolicy.DEFAULT_POLICY["retry_when_failed_only"])
        if retry_when_failed_only not in (True, False, 1, 0):
            retry_when_failed_only = default_value
            if warnings is not None:
                warnings.append(f'`retry_when_failed_only` must be a boolean')

        policy = {
            "max_retries": max_retries,
            "retry_interval": retry_interval,
            "retry_when_failed_only": retry_when_failed_only
        }
        return policy

    @staticmethod
    def can_retry(
            latest_task_execution: TaskExecution, retry_policy: dict = None, now: datetime.datetime = None
    ) -> bool:
        if latest_task_execution is None:
            return False

        retry_policy = RetryPolicy.parse(retry_policy or dict())

        if latest_task_execution.exec_index > retry_policy["max_retries"]:
            return False

        if retry_policy["retry_when_failed_only"] and latest_task_execution.status != TaskExecution.Status.FAILED:
            return False

        now = now or django.utils.timezone.now()
        last_ended_at = latest_task_execution.ended_at
        if last_ended_at and (now - last_ended_at).total_seconds() < retry_policy["retry_interval"]:
            return False

        return True


class DispatchPolicy:
    DEFAULT_POLICY = {
        "max_redispatches": 0,
        "dispatch_timeout": 60,
        "dispatching_timeout": 30,
        "redispatch_interval": 0,
        "redispatch_statuses": [TaskExecution.DispatchStatus.UNKNOWN]
    }

    @staticmethod
    def parse(policy: dict | None, warnings: list | None = None) -> dict:
        """
        Parse and validate dispatch policy.
        Invalid or missing fields will fall back to default values.

        :param policy: dispatch policy configuration with fields below:
          max_redispatches - max redispatch times for a task execution (default is 0)
          dispatch_timeout - redispatch after the last dispatch timeout in seconds (default is 60)
          dispatching_timeout - timeout in seconds for multiple servers dispatch (default is 30)
          redispatch_interval - interval seconds after the last task execution failed to dispatch (default is 0)
          redispatch_statuses - redispatch when task execution is in specific dispatch statues (default is (UNKNOWN,))
        :param warnings: optional list for collecting validation warnings
        
        :return:
        """
        policy = policy or dict()

        max_redispatches = policy.get(
            "max_redispatches", default_value := DispatchPolicy.DEFAULT_POLICY["max_redispatches"])
        if not (isinstance(max_redispatches, int) and max_redispatches >= 0):
            max_redispatches = default_value
            if warnings is not None:
                warnings.append(f'`max_redispatches` must be a non-negative integer')

        dispatch_timeout = policy.get(
            "dispatch_timeout", default_value := DispatchPolicy.DEFAULT_POLICY["dispatch_timeout"])
        if not (isinstance(dispatch_timeout, int) and dispatch_timeout >= 0):
            dispatch_timeout = default_value
            if warnings is not None:
                warnings.append(f'`dispatch_timeout` must be a non-negative integer')

        redispatch_interval = policy.get(
            "redispatch_interval", default_value := DispatchPolicy.DEFAULT_POLICY["redispatch_interval"])
        if not (isinstance(redispatch_interval, int) and redispatch_interval >= 0):
            redispatch_interval = default_value
            if warnings is not None:
                warnings.append(f'`redispatch_interval` must be a non-negative integer')

        redispatch_statuses = policy.get(
            "redispatch_statuses", default_value := DispatchPolicy.DEFAULT_POLICY["redispatch_statuses"])
        if any(x not in (allowed_statues := (
                TaskExecution.DispatchStatus.PENDING, TaskExecution.DispatchStatus.PUBLISHED,
                TaskExecution.DispatchStatus.FAILED, TaskExecution.DispatchStatus.UNKNOWN
        )) for x in redispatch_statuses):
            redispatch_statuses = default_value
            if warnings is not None:
                warnings.append(f'`redispatch_statuses` must be one of {", ".join(allowed_statues)}')

        policy = {
            "max_redispatches": max_redispatches,
            "dispatch_timeout": dispatch_timeout,
            "redispatch_interval": redispatch_interval,
            "redispatch_statuses": list({TaskExecution.DispatchStatus(x).value for x in redispatch_statuses})
        }
        return policy

    @staticmethod
    def can_redispatch(
            task_execution_or_ref: TaskExecution | dict, dispatch_policy: dict = None, now: datetime.datetime = None
    ) -> bool:
        if isinstance(task_execution_or_ref, TaskExecution):
            task_execution_ref = django.forms.models.model_to_dict(task_execution_or_ref)
        else:
            task_execution_ref = task_execution_or_ref

        dispatch_policy = DispatchPolicy.parse(dispatch_policy or dict())

        if (task_execution_ref["dispatch_detail"] or dict()).get("attempt", 0) > dispatch_policy["max_redispatches"]:
            return False

        if task_execution_ref["dispatch_status"] not in dispatch_policy["redispatch_statuses"]:
            return False

        now = now or django.utils.timezone.now()
        last_dispatched_at = task_execution_ref["dispatched_at"]
        dispatch_timeout = dispatch_policy["dispatch_timeout"]
        redispatch_interval = dispatch_policy["redispatch_interval"]
        if last_dispatched_at and (now - last_dispatched_at).total_seconds() < dispatch_timeout + redispatch_interval:
            return False

        return True


class BatchPolicy:
    DEFAULT_POLICY = {
        "execution_mode": Task.BatchExecutionMode.Sequential,
        "max_concurrency": 200,
        "continue_when_failed": True,
        "run_interval": 0,
    }

    @staticmethod
    def parse(policy: dict | None, warnings: list | None = None) -> dict:
        """
        Parse and validate batch policy.
        Invalid or missing fields will fall back to default values.

        :param policy: batch policy configuration with fields below:
          execution_mode - batch execution mode (default is SEQUENTIAL)
          max_concurrency - maximal number of concurrent executions (default is 200)
          continue_when_failed - whether continue the next execution if the last one failed (default is true)
          run_interval - interval seconds after the last task instance completed (default is 0)
        :param warnings: optional list for collecting validation warnings

        :return:
        """
        policy = policy or dict()

        execution_mode = policy.get("execution_mode", default_value := BatchPolicy.DEFAULT_POLICY["execution_mode"])
        if execution_mode not in (allowed_modes := list(Task.BatchExecutionMode)):
            execution_mode = default_value
            if warnings is not None:
                warnings.append(f'`execution_mode` must be in {", ".join(allowed_modes)}')

        max_concurrency = policy.get("max_concurrency", default_value := BatchPolicy.DEFAULT_POLICY["max_concurrency"])
        if not (isinstance(max_concurrency, int) and max_concurrency >= 0):
            max_concurrency = default_value
            if warnings is not None:
                warnings.append(f'`max_concurrency` must be a non-negative integer')

        continue_when_failed = policy.get(
            "continue_when_failed", default_value := BatchPolicy.DEFAULT_POLICY["continue_when_failed"])
        if continue_when_failed not in (True, False, 1, 0):
            max_concurrency = default_value
            if warnings is not None:
                warnings.append(f'`continue_when_failed` must be a boolean')

        run_interval = policy.get("run_interval", default_value := BatchPolicy.DEFAULT_POLICY["run_interval"])
        if not (isinstance(run_interval, int) and run_interval >= 0):
            run_interval = default_value
            if warnings is not None:
                warnings.append(f'`run_interval` must be a non-negative integer')

        policy = {
            "execution_mode": Task.BatchExecutionMode(execution_mode).value,
            "max_concurrency": max_concurrency,
            "continue_when_failed": continue_when_failed,
            "run_interval": run_interval
        }
        return policy


def validate_policies(policies: dict):
    policies["retry_policy"] = RetryPolicy.parse(policies.get("retry_policy"), warnings := [])
    if warnings:
        raise ValidationError({"config": f'Retry policy is invalid, since: {", ".join(warnings)}'})

    policies["dispatch_policy"] = DispatchPolicy.parse(policies.get("dispatch_policy"), warnings := [])
    if warnings:
        raise ValidationError({"config": f'Dispatch policy is invalid, since: {", ".join(warnings)}'})

    policies["batch_policy"] = BatchPolicy.parse(policies.get("batch_policy"), warnings := [])
    if warnings:
        raise ValidationError({"config": f'Batch policy is invalid, since: {", ".join(warnings)}'})
