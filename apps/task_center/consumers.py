from channels.generic.websocket import AsyncJsonWebsocketConsumer


class TaskInstanceConsumer(AsyncJsonWebsocketConsumer):
    def __init__(self, *args, **kwargs):
        super().__init__(args, kwargs)
        self.task_instance_id = None
        self.group_name = None

    async def connect(self):
        self.task_instance_id = self.scope["url_route"]["kwargs"]["task_instance_id"]
        self.group_name = f"task_{self.task_instance_id}"
        await self.channel_layer.group_add(self.group_name, self.channel_name)
        await self.accept()

    async def disconnect(self, close_code):
        await self.channel_layer.group_discard(self.group_name, self.channel_name)

    async def task_status(self, event):
        await self.send_json(event["data"])
