from rest_framework.response import Response


class SuccessResponse(Response):
    """Unified success response."""

    def __init__(self, data=None, message="success", status_code=200, code=0, **kwargs):
        body = {"code": code, "message": message, "data": data}
        super().__init__(data=body, status=status_code, **kwargs)


class ErrorResponse(Response):
    """Unified business error response."""

    def __init__(self, message="Execution failed", status_code=500, code=400, errors=None, data=None, **kwargs):
        body = {"code": code, "message": message, "data": data}

        if errors is not None:
            body["errors"] = errors

        super().__init__(data=body, status=status_code, **kwargs)
