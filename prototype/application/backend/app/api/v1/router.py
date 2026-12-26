from fastapi import APIRouter

from app.modules.analysis.routes import router as analysis_router
from app.modules.auth.routes import router as auth_router
from app.modules.auth.routes import users_router
from app.modules.documents.routes import router as documents_router
from app.modules.git_import.routes import router as git_router
from app.modules.jobs.routes import router as jobs_router
from app.modules.projects.routes import router as projects_router
from app.modules.prompts.routes import router as prompts_router
from app.modules.retrieval.routes import router as retrieval_router

router = APIRouter(prefix="/api/v1")
router.include_router(auth_router)
router.include_router(users_router)
router.include_router(projects_router)
router.include_router(git_router)
router.include_router(analysis_router)
router.include_router(retrieval_router)
router.include_router(documents_router)
router.include_router(prompts_router)
router.include_router(jobs_router)
