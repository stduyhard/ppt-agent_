from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from fastapi import HTTPException
from openai import APITimeoutError
from pptx import Presentation
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app.models.base import Base
from app.models.entities import DesignVersion, PageBriefVersion, Project, ProjectMessage, ProjectPage
from app.services.orchestrator import PptAgentService


def _svg(label: str) -> str:
    return f"""<svg xmlns="http://www.w3.org/2000/svg" width="1280" height="720" viewBox="0 0 1280 720">
  <rect width="1280" height="720" fill="#ffffff"/>
  <text x="80" y="120" font-size="48">{label}</text>
</svg>"""


def _ready_project(session: Session) -> Project:
    project = Project(title="Trace Test", request_text="生成调用链测试", current_stage="design", style_preset="business")
    session.add(project)
    session.flush()

    for sort_order, title in enumerate(("封面", "结论"), start=1):
        page = ProjectPage(
            project_id=project.id,
            page_code=f"page-{sort_order:02d}",
            page_role="cover" if sort_order == 1 else "end",
            sort_order=sort_order,
            outline_status="ready",
            search_status="confirmed",
            summary_status="confirmed",
            draft_status="ready",
            design_status="ready",
        )
        session.add(page)
        session.flush()
        brief = PageBriefVersion(
            project_id=project.id,
            page_id=page.id,
            title=title,
            content_outline_json=[],
        )
        design = DesignVersion(
            project_id=project.id,
            page_id=page.id,
            status="ready",
            style_pack_id="business",
            design_svg_markup=_svg(title),
        )
        session.add_all((brief, design))
        session.flush()
        page.current_brief_version_id = brief.id
        page.current_design_version_id = design.id

    session.commit()
    return project


def test_pptx_export_records_replayable_trace(tmp_path: Path) -> None:
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)

    with Session(engine, expire_on_commit=False) as session:
        project = _ready_project(session)
        service = PptAgentService(session)
        service.settings = SimpleNamespace(export_path=tmp_path)

        export = service.create_export(project.id, "pptx")

        export_path = Path(export["file_path"])
        assert export_path.exists()
        assert len(Presentation(export_path).slides) == 2

        history = service.list_project_events(
            project.id,
            agent_run_id=export["agent_run_id"],
        )
        assert [item["event_type"] for item in history["items"]] == [
            "agent.run.started",
            "router.decision",
            "action.step.started",
            "workspace.data.updated",
            "action.step.completed",
            "agent.run.completed",
        ]
        change = history["items"][3]["payload"]["changes"]
        assert change["before"] is None
        assert change["after"]["page_count"] == 2
        assert change["after"]["file_size_bytes"] == export_path.stat().st_size
        assert history["next_after"] == history["items"][-1]["stream_id"]

        first_page = service.list_project_events(project.id, limit=2)
        second_page = service.list_project_events(project.id, after=first_page["next_after"], limit=2)
        assert len(first_page["items"]) == 2
        assert second_page["items"][0]["stream_id"] > first_page["next_after"]


def test_failed_export_records_failed_trace(tmp_path: Path) -> None:
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)

    with Session(engine, expire_on_commit=False) as session:
        project = Project(title="Trace Failure", request_text="验证失败调用链")
        session.add(project)
        session.commit()
        service = PptAgentService(session)
        service.settings = SimpleNamespace(export_path=tmp_path)

        with pytest.raises(HTTPException) as exc_info:
            service.create_export(project.id, "pptx")

        assert exc_info.value.status_code == 422
        history = service.list_project_events(project.id)
        assert [item["event_type"] for item in history["items"]] == [
            "agent.run.started",
            "router.decision",
            "action.step.started",
            "action.step.failed",
            "agent.run.completed",
        ]
        assert history["items"][-1]["payload"]["status"] == "failed"


def test_batch_draft_continues_after_one_page_times_out(monkeypatch: pytest.MonkeyPatch) -> None:
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)

    with Session(engine, expire_on_commit=False) as session:
        project = Project(title="Draft timeout", request_text="Generate drafts", current_stage="draft")
        session.add(project)
        session.flush()

        pages: list[ProjectPage] = []
        for sort_order in range(1, 4):
            page = ProjectPage(
                project_id=project.id,
                page_code=f"page-{sort_order:02d}",
                page_role="content",
                sort_order=sort_order,
                outline_status="ready",
                search_status="ready",
                summary_status="ready",
                draft_status="empty",
                design_status="empty",
                page_summary_md=f"Summary {sort_order}",
            )
            session.add(page)
            session.flush()
            brief = PageBriefVersion(
                project_id=project.id,
                page_id=page.id,
                title=f"Page {sort_order}",
                content_outline_json=[f"Point {sort_order}"],
            )
            session.add(brief)
            session.flush()
            page.current_brief_version_id = brief.id
            pages.append(page)
        session.commit()

        service = PptAgentService(session)
        called_page_codes: list[str] = []

        def fake_run_page_draft(*, project: Project, page: ProjectPage, latest_instruction: str) -> dict[str, str]:
            called_page_codes.append(page.page_code)
            if page.page_code == "page-02":
                raise APITimeoutError(request=httpx.Request("POST", "https://model.invalid/chat/completions"))
            page.draft_status = "ready"
            return {"draft_version_id": f"draft-{page.page_code}"}

        monkeypatch.setattr(service, "_run_page_draft", fake_run_page_draft)

        service.run_batch_action_flow(project.id, "project_batch_draft", "draft-timeout-run")

        assert called_page_codes == ["page-01", "page-02", "page-03"]
        assert [page.draft_status for page in pages] == ["ready", "failed", "ready"]
        history = service.list_project_events(project.id, agent_run_id="draft-timeout-run")["items"]
        assert history[-1]["event_type"] == "agent.run.completed"
        assert history[-1]["payload"]["status"] == "failed"
        assert any(
            item["event_type"] == "action.step.progress"
            and item["payload"]["progress"]["current"] == 3
            and item["payload"]["result"] == {"processed": 2, "skipped": 0, "failed": 1}
            for item in history
        )
        failure_message = session.scalar(
            select(ProjectMessage).where(
                ProjectMessage.project_id == project.id,
                ProjectMessage.role == "assistant",
            )
        )
        assert failure_message is not None
        assert "page-02" in failure_message.content_md
