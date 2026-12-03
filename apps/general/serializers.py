from rest_framework import serializers


class RedisMessageSerializer(serializers.Serializer):
    message_id = serializers.CharField()
    stream = serializers.CharField()
    consumer_group = serializers.CharField()
    task_execution_id = serializers.CharField(allow_null=True)
    consumption_status = serializers.CharField()
    consumer = serializers.CharField(allow_null=True)
    delivery_count = serializers.IntegerField(allow_null=True)
    idle_time_ms = serializers.IntegerField(allow_null=True)
    fields = serializers.DictField()
