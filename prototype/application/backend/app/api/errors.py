from uuid import uuid4

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy.exc import SQLAlchemyError
from starlette.exceptions import HTTPException


class APIError(Exception):
    def __init__(self, status_code: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message


def error_response(
    status_code: int, code: str, message: str, details: list[dict[str, object]] | None = None
) -> JSONResponse:
    request_id = str(uuid4())
    return JSONResponse(
        status_code=status_code,
        content={
            "code": code,
            "message": message,
            "details": details or [],
            "request_id": request_id,
        },
        headers={"X-Request-ID": request_id},
    )


def install_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(APIError)
    async def application_error(_: Request, error: APIError) -> JSONResponse:
        return error_response(error.status_code, error.code, error.message)

    @app.exception_handler(RequestValidationError)
    async def validation_error(_: Request, error: RequestValidationError) -> JSONResponse:
        details: list[dict[str, object]] = []
        for issue in error.errors():
            path = list(issue["loc"])
            if issue["type"] == "extra_forbidden":
                path = path[:-1]
            details.append({"path": path, "type": issue["type"]})
        return error_response(422, "validation_error", "Проверьте параметры запроса.", details)

    @app.exception_handler(HTTPException)
    async def http_error(_: Request, error: HTTPException) -> JSONResponse:
        response = error_response(error.status_code, "http_error", "Запрос не выполнен.")
        if error.headers:
            response.headers.update(error.headers)
        return response

    @app.exception_handler(SQLAlchemyError)
    async def db_error(_: Request, error: SQLAlchemyError) -> JSONResponse:
        return error_response(503, "database_unavailable", "Не удалось выполнить операцию с БД.")
