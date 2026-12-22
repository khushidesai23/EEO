"""GitHub App installation and project-scoped access routes."""

from __future__ import annotations

import hashlib
import secrets
from datetime import UTC, datetime, timedelta
from typing import Annotated
from urllib.parse import urlencode
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, ConfigDict
from sqlalchemy import delete, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from eeo.auth import authenticated_user, local_user
from eeo.config import get_settings
from eeo.db import get_session
from eeo.github import GitHubAPIError, fetch_installation_repositories
from eeo.models import GitHubInstallState, Installation, Project, ProjectMembership, Repository

router = APIRouter(tags=["projects", "github"])
Session = Annotated[AsyncSession, Depends(get_session)]
Actor = Annotated[str, Depends(authenticated_user)]
Operator = Annotated[str, Depends(local_user)]


class ProjectCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    repository_id: int


async def _save_installation(
    session: AsyncSession,
    installation_id: int,
    account: str,
    remote_repositories: list[dict[str, object]],
) -> int:
    installation = await session.scalar(
        select(Installation).where(Installation.github_id == installation_id)
    )
    if installation is None:
        installation = Installation(github_id=installation_id, account_login=account)
        session.add(installation)
        await session.flush()
    else:
        installation.account_login = account

    await session.execute(
        update(Repository).where(Repository.installation_id == installation.id).values(active=False)
    )
    for remote in remote_repositories:
        github_id = remote.get("id")
        full_name = remote.get("full_name")
        if not isinstance(github_id, int) or not isinstance(full_name, str):
            raise HTTPException(
                status_code=502, detail="GitHub returned invalid repository metadata"
            )
        repository = await session.scalar(
            select(Repository).where(Repository.github_id == github_id)
        )
        if repository is None:
            session.add(
                Repository(
                    installation_id=installation.id,
                    github_id=github_id,
                    full_name=full_name,
                    active=True,
                )
            )
        else:
            repository.installation_id = installation.id
            repository.full_name = full_name
            repository.active = True
    return len(remote_repositories)


@router.post("/api/v1/github/installations/start")
async def start_installation(session: Session, actor: Operator) -> dict[str, str]:
    """Create a one-time state token and return the GitHub App installation URL."""
    slug = get_settings().github_app_slug
    if not slug:
        raise HTTPException(status_code=503, detail="GitHub App is not configured")
    state = secrets.token_urlsafe(32)
    now = datetime.now(UTC)
    await session.execute(delete(GitHubInstallState).where(GitHubInstallState.expires_at <= now))
    session.add(
        GitHubInstallState(
            state_hash=hashlib.sha256(state.encode()).hexdigest(),
            expires_at=now + timedelta(minutes=10),
        )
    )
    await session.commit()
    query = urlencode({"state": state})
    return {"url": f"https://github.com/apps/{slug}/installations/new?{query}"}


@router.get("/api/v1/github/installations/callback")
async def complete_installation(
    session: Session,
    installation_id: Annotated[int, Query(gt=0)],
    setup_action: Annotated[str, Query()],
    state: Annotated[str, Query(min_length=32, max_length=128)],
) -> dict[str, int]:
    """Consume callback state once and sync only an installation owned by this App."""
    if setup_action not in {"install", "update"}:
        raise HTTPException(status_code=400, detail="GitHub App installation was not completed")
    state_hash = hashlib.sha256(state.encode()).hexdigest()
    result = await session.execute(
        delete(GitHubInstallState)
        .where(
            GitHubInstallState.state_hash == state_hash,
            GitHubInstallState.expires_at > datetime.now(UTC),
        )
        .returning(GitHubInstallState.state_hash)
    )
    if result.scalar_one_or_none() is None:
        await session.rollback()
        raise HTTPException(status_code=400, detail="Installation state is invalid or expired")
    await session.commit()
    try:
        account, repositories = await fetch_installation_repositories(installation_id)
    except GitHubAPIError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    count = await _save_installation(session, installation_id, account, repositories)
    await session.commit()
    return {"installation_id": installation_id, "registered_repositories": count}


@router.post("/api/v1/github/installations/{installation_id}/sync")
async def sync_installation(installation_id: int, session: Session, _: Operator) -> dict[str, int]:
    """Refresh the inventory of a verified GitHub App installation."""
    try:
        account, repositories = await fetch_installation_repositories(installation_id)
    except GitHubAPIError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    count = await _save_installation(session, installation_id, account, repositories)
    await session.commit()
    return {"registered_repositories": count}


@router.post("/api/v1/projects", status_code=status.HTTP_201_CREATED)
async def create_project(body: ProjectCreate, session: Session, actor: Operator) -> dict[str, str]:
    """Register one authorized repository and grant its creator maintainer access."""
    repository = await session.scalar(
        select(Repository).where(
            Repository.github_id == body.repository_id,
            Repository.active.is_(True),
        )
    )
    if repository is None:
        raise HTTPException(status_code=404, detail="Authorized repository not found")
    project = Project(repository_id=repository.id)
    session.add(project)
    try:
        await session.flush()
    except IntegrityError as exc:
        await session.rollback()
        raise HTTPException(status_code=409, detail="Repository already has a project") from exc
    session.add(ProjectMembership(project_id=project.id, user_id=actor, role="maintainer"))
    await session.commit()
    return {"id": str(project.id), "repository": repository.full_name}


@router.get("/api/v1/projects")
async def list_projects(session: Session, actor: Actor) -> list[dict[str, str]]:
    """List only projects for which the authenticated identity has membership."""
    rows = await session.execute(
        select(Project.id, Repository.full_name)
        .join(ProjectMembership, ProjectMembership.project_id == Project.id)
        .join(Repository, Repository.id == Project.repository_id)
        .where(ProjectMembership.user_id == actor)
        .order_by(Repository.full_name)
    )
    return [{"id": str(project_id), "repository": name} for project_id, name in rows]


@router.get("/api/v1/projects/{project_id}")
async def get_project(project_id: UUID, session: Session, actor: Actor) -> dict[str, str]:
    """Return project details only within the caller's membership scope."""
    row = await session.execute(
        select(Project.id, Repository.full_name)
        .join(ProjectMembership, ProjectMembership.project_id == Project.id)
        .join(Repository, Repository.id == Project.repository_id)
        .where(Project.id == project_id, ProjectMembership.user_id == actor)
    )
    project = row.one_or_none()
    if project is None:
        raise HTTPException(status_code=404, detail="Project not found")
    return {"id": str(project.id), "repository": project.full_name}
