from rest_framework.exceptions import APIException
from rest_framework import status


class ConflictError(APIException):
    status_code = status.HTTP_409_CONFLICT
    default_detail = "Resource cannot be deleted due to existing dependencies."
    default_code = "conflict"
