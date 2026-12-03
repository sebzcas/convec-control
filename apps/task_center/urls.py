from django.urls import path

from apps.task_center.views.worker_views import WorkerViews, TaskDefinitionViews
from apps.task_center.views.task_views import (
    TaskViews, TaskInstanceViews, TaskExecutionViews, HistoryTaskInstanceViews, HistoryTaskExecutionViews
)
from apps.task_center.views.operation_views import (
    ScheduleViews, RunTaskViews, RunBatchTaskViews, RetryTaskViews, CancelTaskViews
)

urlpatterns = [
    path("workers/", WorkerViews.as_view(), name="workers"),
    path("workers/<int:pk>/", WorkerViews.as_view(), name="worker"),

    path("task-definitions/", TaskDefinitionViews.as_view(), name="task-definitions"),
    path("task-definitions/<int:pk>/", TaskDefinitionViews.as_view(), name="task-definition"),
    path("task-definitions/<str:pk>/run-task/", RunTaskViews.as_view(), name="run-task"),
    path("task-definitions/<str:pk>/run-batch/", RunBatchTaskViews.as_view(), name="run-batch"),

    path("tasks/", TaskViews.as_view(), name="tasks"),
    path("tasks/<int:pk>/", TaskViews.as_view(), name="task"),

    path("schedules/", ScheduleViews.as_view(), name="schedules"),
    path("schedules/<int:pk>/", ScheduleViews.as_view(), name="schedule"),

    path("task-instances/", TaskInstanceViews.as_view(), name="task-instances"),
    path("task-instances/<int:pk>/", TaskInstanceViews.as_view(), name="task-instance"),
    path("task-instances/<str:pk>/retry/", RetryTaskViews.as_view(), name="retry-task"),
    path("task-instances/<str:pk>/cancel/", CancelTaskViews.as_view(), name="cancel-task"),

    path("task-executions/", TaskExecutionViews.as_view(), name="task-executions"),
    path("task-executions/<int:pk>/", TaskExecutionViews.as_view(), name="task-execution"),

    path("history-task-instances/", HistoryTaskInstanceViews.as_view(), name="history-task-instances"),
    path("history-task-instances/<int:pk>/", HistoryTaskInstanceViews.as_view(), name="history-task-instance"),

    path("history-task-executions/", HistoryTaskExecutionViews.as_view(), name="history-task-executions"),
    path("history-task-executions/<int:pk>/", HistoryTaskExecutionViews.as_view(), name="history-task-execution"),
]
