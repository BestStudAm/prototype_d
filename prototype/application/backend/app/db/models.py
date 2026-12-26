"""Import the complete ORM metadata for migrations and schema checks."""

from app.ai.models import AIRequest
from app.modules.analysis.models import CodeRelation, CodeSymbol, UnresolvedReference
from app.modules.auth.models import UserSession
from app.modules.documents.models import (
    Document,
    DocumentProposal,
    DocumentSource,
    DocumentVersion,
    GenerationSummary,
)
from app.modules.git_import.models import ProjectSnapshot, SourceFile
from app.modules.indexing.models import ChunkEmbedding, CodeChunk
from app.modules.jobs.models import Job
from app.modules.projects.models import Project
from app.modules.prompts.models import Prompt
from app.modules.users.models import User

__all__ = [
    "AIRequest", "ChunkEmbedding", "CodeChunk", "CodeRelation", "CodeSymbol", "Document",
    "DocumentProposal", "DocumentSource", "DocumentVersion", "GenerationSummary", "Job",
    "Project", "ProjectSnapshot", "Prompt", "SourceFile",
    "UnresolvedReference", "User", "UserSession",
]
