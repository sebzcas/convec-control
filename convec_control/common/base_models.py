import uuid
from django.db import models
from django.core.exceptions import FieldDoesNotExist


class BaseModel(models.Model):
    id = models.BigAutoField(primary_key=True)

    created_at = models.DateTimeField(null=False)
    updated_at = models.DateTimeField(null=False)
    deleted_at = models.DateTimeField(null=True, blank=True)

    created_by = models.CharField(max_length=36, null=True, blank=True)
    updated_by = models.CharField(max_length=36, null=True, blank=True)
    deleted_by = models.CharField(max_length=36, null=True, blank=True)

    class Meta:
        abstract = True
        managed = False

    @classmethod
    def field_exists(cls, field: str):
        try:
            getattr(cls, "_meta").get_field(field)
        except FieldDoesNotExist:
            return False
        return True
    models.Model.field_exists = field_exists


class BaseModelWithUUIDPrimaryKey(BaseModel):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)

    class Meta:
        abstract = True
