from rest_framework.views import exception_handler as drf_exception_handler
from rest_framework.exceptions import ValidationError

from convec_control.common.base_response import ErrorResponse


def custom_exception_handler(exc, context):
    response = drf_exception_handler(exc, context)

    if response is None:
        return None

    status_code = response.status_code
    detail = response.data

    if isinstance(exc, ValidationError):
        code = 40000
        message = "Validation failed"
    elif status_code == 404:
        code = 40400
        message = "Resource not found"
    elif status_code == 403:
        code = 40300
        message = "Permission denied"
    elif status_code == 401:
        code = 40100
        message = "Authentication required"
    else:
        code = status_code * 100
        message = "Request failed"

    return ErrorResponse(message=message, status_code=status_code, code=code, errors=detail)
