"""Guide tools (AGENT_SPEC §8.1, §9): search the knowledge base, read a document, list capabilities, link to a page."""
from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field

from ...core.errors import AppError
from ...knowledge import capabilities as cap
from ...knowledge import search as kb
from .registry import ToolContext, ToolResult, tool


class SearchArgs(BaseModel):
    query: str = Field(..., max_length=500)
    k: int = Field(4, ge=1, le=8)
    tags: list[str] | None = None


@tool("search_docs", "Search the platform knowledge base (pages, statistics, ML, data quality, concepts). Returns passages with sources.",
      SearchArgs, "none", timeout_s=10, agents=("guide", "stats", "ml"))
def search_docs(_ctx: ToolContext, a: SearchArgs) -> ToolResult:
    hits = kb.search(a.query, a.k, a.tags)
    return ToolResult(summary={"query": a.query, "hits": hits})


class DocArgs(BaseModel):
    path: str = Field(..., max_length=200)


@tool("get_doc", "Read one knowledge-base document in full (≤ 6 KB).", DocArgs, "none", timeout_s=5, agents=("guide",))
def get_doc(_ctx: ToolContext, a: DocArgs) -> ToolResult:
    try:
        return ToolResult(summary=kb.get_doc(a.path))
    except FileNotFoundError as e:
        raise AppError("NOT_FOUND", f"No such document: {a.path}") from e


class NoArgs(BaseModel):
    pass


@tool("list_capabilities", "What each page of the platform and each assistant specialist can do (generated from the code).",
      NoArgs, "none", timeout_s=5, agents=("guide",))
def list_capabilities(_ctx: ToolContext, _a: NoArgs) -> ToolResult:
    return ToolResult(summary=cap.capabilities())


class LinkArgs(BaseModel):
    page: str
    params: dict[str, Any] | None = None


@tool("page_link", "A link to a page of the platform (with optional query parameters).", LinkArgs, "none", timeout_s=2, agents=("guide", "ml"))
def page_link(_ctx: ToolContext, a: LinkArgs) -> ToolResult:
    try:
        return ToolResult(summary=cap.page_link(a.page, a.params))
    except KeyError as e:
        raise AppError("NOT_FOUND", f"Unknown page: {a.page}") from e
