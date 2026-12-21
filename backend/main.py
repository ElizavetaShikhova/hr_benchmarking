from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from backend.api.auth import handle_auth_validation_error
from backend.api.routes import router
from backend.services.hr_import import HRImportError, HRImportTooLarge

app = FastAPI(exception_handlers={RequestValidationError: handle_auth_validation_error})
app.include_router(router)


@app.exception_handler(HRImportError)
async def handle_import_error(request: Request, exc: HRImportError) -> JSONResponse:
    return JSONResponse(status_code=413 if isinstance(exc, HRImportTooLarge) else 422, content={"detail": str(exc)})
