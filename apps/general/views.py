from rest_framework.exceptions import ValidationError, NotFound
from drf_spectacular.utils import extend_schema, OpenApiParameter

from apps.general.serializers import RedisMessageSerializer
from apps.task_center.services.streams import redisClient, TASK_STREAM_PREFIX, TASK_CONSUMER_GROUP
from apps.task_center.models import TaskInstance, TaskExecution
from convec_control.common.base_views import BaseViews
from convec_control.common.base_response import ErrorResponse


class RedisMessageViews(BaseViews):
    model_class = TaskExecution
    serializer_class = RedisMessageSerializer
    http_method_names = ["get"]

    @extend_schema(
        summary="List or retrieve Redis Stream messages",
        parameters=[
            OpenApiParameter(
                name="task_execution_id",
                type=int,
                location=OpenApiParameter.QUERY,
                description="Filter messages by TaskExecution ID",
            ),
            OpenApiParameter(
                name="task_instance_id",
                type=int,
                location=OpenApiParameter.QUERY,
                description="Filter messages by TaskInstance ID",
            ),
        ],
        responses=RedisMessageSerializer(many=True),
    )
    def get(self, request, *args, **kwargs):
        task_execution_id = request.query_params.get("task_execution_id")
        task_instance_id = request.query_params.get("task_instance_id")

        if task_execution_id and task_instance_id:
            raise ValidationError("Specify either task_execution_id or task_instance_id, not both")

        try:
            # Determine which TaskExecutions should be included.
            if task_execution_id is not None:
                queryset = TaskExecution.objects.filter(id=task_execution_id, deleted_at__isnull=True)
                if not queryset.exists():
                    raise NotFound(f'TaskExecution {task_execution_id} does not exist or has been deleted.')
                execution_ids = {str(task_execution_id)}
                execution_groups = set(queryset.values_list("group", flat=True))

            elif task_instance_id is not None:
                if not TaskInstance.objects.filter(id=task_instance_id, deleted_at__isnull=True).exists():
                    raise NotFound(f'TaskInstance {task_instance_id} does not exist or has been deleted.')

                queryset = TaskExecution.objects.filter(task_instance_id=task_instance_id, deleted_at__isnull=True)
                execution_ids = {str(execution_id) for execution_id in queryset.values_list("id", flat=True)}
                execution_groups = set(queryset.values_list("group", flat=True))

            else:
                execution_ids = None
                execution_groups = None

            if execution_ids is not None and not execution_ids:
                return self.success(data={"items": []})

            # Find Redis Streams.
            if execution_groups is not None:
                stream_names = [f"{TASK_STREAM_PREFIX}:{group}" for group in execution_groups]
            else:
                stream_names = []
                for key in redisClient.scan_iter(match=f"{TASK_STREAM_PREFIX}:*"):
                    key = self.decode(key)
                    if self.decode(redisClient.type(key)) == "stream":
                        stream_names.append(key)

            messages = []

            for stream_name in stream_names:
                stream_messages = redisClient.xrange(stream_name, min="-", max="+")
                if not stream_messages:
                    continue

                # Find the configured Consumer Group.
                group_infos = redisClient.xinfo_groups(stream_name)
                group_info = next(
                    (item for item in group_infos if self.decode(item.get("name")) == TASK_CONSUMER_GROUP), None)
                if group_info is None:
                    continue

                last_delivered_id = self.decode(group_info.get("last-delivered-id", "0-0"))

                # Retrieve Pending Entries List.
                pending_entries = redisClient.xpending_range(
                    stream_name, TASK_CONSUMER_GROUP, min="-", max="+", count=len(stream_messages))

                pending_map = {self.decode(item["message_id"]): item for item in pending_entries}

                for message_id, raw_fields in stream_messages:
                    message_id = self.decode(message_id)

                    fields = {self.decode(key): self.decode(value) for key, value in raw_fields.items()}

                    current_execution_id = fields.get("task_execution_id")

                    # Filter by TaskExecution IDs if requested.
                    if execution_ids is not None and current_execution_id not in execution_ids:
                        continue

                    pending_info = pending_map.get(message_id)

                    if pending_info is not None:
                        consumption_status = "PENDING"
                        consumer = self.decode(pending_info.get("consumer"))
                        delivery_count = pending_info.get("times_delivered")
                        idle_time_ms = pending_info.get("time_since_delivered")

                    elif self.stream_id_leq(message_id, last_delivered_id):
                        consumption_status = "ACKED"
                        consumer = None
                        delivery_count = None
                        idle_time_ms = None

                    else:
                        consumption_status = "PUBLISHED"
                        consumer = None
                        delivery_count = None
                        idle_time_ms = None

                    messages.append({
                        "message_id": message_id,
                        "stream": stream_name,
                        "consumer_group": TASK_CONSUMER_GROUP,
                        "task_execution_id": current_execution_id,
                        "consumption_status": consumption_status,
                        "consumer": consumer,
                        "delivery_count": delivery_count,
                        "idle_time_ms": idle_time_ms,
                        "fields": fields,
                    })

            # Sort messages by Stream ID, newest first.
            messages.sort(key=lambda item: (item["stream"], self.stream_id_sort_key(item["message_id"])), reverse=True)

            # Paginate the in-memory list.
            paginator = self.pagination_class()
            page = paginator.paginate_queryset(messages, request, view=self)
            
            results = self.get_serializer(page if page is not None else messages, many=True,).data
            
            pagination_data = paginator.get_paginated_response(results) if page is not None else {"items": results}
            return self.success(data=pagination_data)

        except Exception as e:
            print(message := f"Failed to query Redis Stream messages: {e}")
            return ErrorResponse(code=500, message=message)

    @staticmethod
    def decode(value: str | bytes) -> str:
        if isinstance(value, bytes):
            return value.decode("utf-8")
        return value

    @staticmethod
    def stream_id_sort_key(message_id: str) -> tuple[int, int]:
        timestamp, sequence = message_id.split("-")
        return int(timestamp), int(sequence)

    @staticmethod
    def stream_id_leq(message_id: str, last_delivered_id: str) -> bool:
        return (
            RedisMessageViews.stream_id_sort_key(message_id) <= RedisMessageViews.stream_id_sort_key(last_delivered_id)
        )
