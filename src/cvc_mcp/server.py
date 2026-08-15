"""MCP server exposing CVC Exchange (search.cvc.edu) cross-enrollment search.

Tools mirror how the Exchange is actually used: pick your home college,
find the course (or GE area) you need, list online sections across all
California community colleges, then pull live seat counts and CRNs for
a specific course.
"""

from __future__ import annotations

import json
from typing import Any

try:  # mcp < 2
    from mcp.server.fastmcp import FastMCP as MCPServer

    _MCP_V2 = False
except ImportError:  # mcp >= 2 renamed FastMCP to MCPServer
    from mcp.server.mcpserver import MCPServer

    _MCP_V2 = True

from . import __version__
from .client import CvcClient, CvcError

mcp = MCPServer(
    "cvc",
    instructions=(
        "Search CVC Exchange (search.cvc.edu) for online courses at any "
        "California community college — the cross-enrollment system layered "
        "on CCCApply. Typical flow: list_colleges to get your home college "
        "id, find_course to resolve a course name to an entity id, then "
        "search_sections to see which colleges offer it online in a given "
        "term, and course_details for CRNs, live seat counts, professor, "
        "and tuition. search_by_ge_area finds anything satisfying an "
        "IGETC/Cal-GETC/CSU GE area. Course search is articulation-aware: "
        "results for a course search are equivalents of YOUR college's "
        "course. Seat counts may be stale — course_details shows when they "
        "were last checked. Enrollment itself happens through CCCApply at "
        "the teaching college; this server is read-only."
    ),
    **({"version": __version__} if _MCP_V2 else {}),
)

if not _MCP_V2:
    # FastMCP takes no version argument, and the underlying server falls back
    # to reporting the mcp SDK's version in the initialize response. Set ours.
    mcp._mcp_server.version = __version__

client = CvcClient()

DEFAULT_SESSIONS = ["Fall 2026"]


def _dump(obj: Any) -> str:
    return json.dumps(obj, indent=2, ensure_ascii=False)


@mcp.tool()
def list_colleges(name_filter: str = "") -> str:
    """List California community colleges on the Exchange, with their ids.

    Args:
        name_filter: optional substring to narrow the list (e.g. "foothill").
    """
    try:
        unis = client.universities()
    except CvcError as exc:
        return f"Error: {exc}"
    needle = name_filter.lower()
    rows = [
        {"id": u["id"], "name": u["name"]}
        for u in unis
        if needle in u["name"].lower()
    ]
    return _dump(rows)


@mcp.tool()
def list_ge_areas(college: str, system: str = "") -> str:
    """List the GE areas a college's courses can be searched by.

    Args:
        college: college name or id (e.g. "Foothill" or 51).
        system: optional filter — "IGETC", "Cal-GETC", or "CSU".
    """
    try:
        uni = client.find_university(college)
    except CvcError as exc:
        return f"Error: {exc}"
    areas = [
        {"id": a["id"], "name": a["name"]}
        for a in uni.get("gen_ed_areas", [])
        if not a.get("hidden")
        and (not system or system.lower().replace("-", "") in a["name"].lower().replace("-", ""))
    ]
    return _dump({"college": uni["name"], "college_id": uni["id"], "areas": areas})


@mcp.tool()
def find_course(query: str, home_college: str = "Foothill College") -> str:
    """Resolve a course name/number to Exchange entity ids.

    Args:
        query: course text, e.g. "MATH 1A" or "calculus".
        home_college: your college name or id — matching is relative to its catalog.

    Returns entity ids like "course-297383" for use with search_sections,
    plus how many colleges offer an online equivalent.
    """
    try:
        uni = client.find_university(home_college)
        matches = client.autocomplete(query, uni["id"])
    except CvcError as exc:
        return f"Error: {exc}"
    if not matches:
        return f"No courses matching {query!r} in {uni['name']}'s catalog."
    return _dump({"home_college": uni["name"], "matches": matches})


@mcp.tool()
def search_sections(
    course_entity: str,
    home_college: str = "Foothill College",
    sessions: list[str] | None = None,
    async_only: bool = True,
    available_only: bool = True,
) -> str:
    """Find online sections of a course across all California community colleges.

    Args:
        course_entity: entity id from find_course ("course-297383"), or free
            text ("MATH 1A") — text is auto-resolved to the best match.
        home_college: your college; results are articulated equivalents of
            YOUR course, not a fuzzy text match.
        sessions: term names, e.g. ["Fall 2026", "Winter 2027"]. Defaults to
            ["Fall 2026"].
        async_only: only fully-online asynchronous sections (default True).
        available_only: only sections with open seats (default True).
    """
    sessions = sessions or DEFAULT_SESSIONS
    try:
        uni = client.find_university(home_college)
        entity = course_entity.strip()
        resolved_label = None
        if not entity.startswith("course-"):
            matches = client.autocomplete(entity, uni["id"])
            if not matches:
                return f"No course matching {course_entity!r} at {uni['name']}."
            entity = matches[0]["entity_id"]
            resolved_label = matches[0]["label"]
        results = client.search(
            "course", entity, uni["id"], sessions, async_only, available_only
        )
    except CvcError as exc:
        return f"Error: {exc}"
    return _dump(
        {
            "home_college": uni["name"],
            "course": resolved_label or entity,
            "sessions": sessions,
            "async_only": async_only,
            "results": results,
            "note": "Use course_details(course_id) for CRNs and live seat counts.",
        }
    )


@mcp.tool()
def search_by_ge_area(
    ge_area_id: int,
    home_college: str = "Foothill College",
    sessions: list[str] | None = None,
    async_only: bool = True,
    available_only: bool = True,
    max_results: int = 40,
) -> str:
    """Find online courses satisfying a GE area (IGETC / Cal-GETC / CSU GE).

    Args:
        ge_area_id: area id from list_ge_areas.
        home_college: your college name or id.
        sessions: term names, defaults to ["Fall 2026"].
        async_only: only fully-online asynchronous sections (default True).
        available_only: only sections with open seats (default True).
        max_results: cap on returned rows (default 40).
    """
    sessions = sessions or DEFAULT_SESSIONS
    try:
        uni = client.find_university(home_college)
        area_name = next(
            (a["name"] for a in uni.get("gen_ed_areas", []) if a["id"] == ge_area_id),
            None,
        )
        search_type = "igetc_req"
        if area_name:
            flat = area_name.lower()
            if "cal-getc" in flat or "calgetc" in flat:
                search_type = "cal_getc_req"
            elif flat.startswith("csu"):
                search_type = "csu_req"
        results = client.search(
            search_type, str(ge_area_id), uni["id"], sessions, async_only, available_only
        )
    except CvcError as exc:
        return f"Error: {exc}"
    return _dump(
        {
            "home_college": uni["name"],
            "ge_area": area_name or ge_area_id,
            "sessions": sessions,
            "results": results[:max_results],
            "truncated": len(results) > max_results,
        }
    )


@mcp.tool()
def course_details(course_id: int) -> str:
    """Full detail for one course at one college: description, prerequisites,
    UC/CSU transferability, tuition, and every section with CRN, format,
    dates, professor, and live seat count.

    Args:
        course_id: id from search results (the /courses/<id> page).
    """
    try:
        return _dump(client.course_details(course_id))
    except CvcError as exc:
        return f"Error: {exc}"


def main() -> None:
    mcp.run()


if __name__ == "__main__":
    main()
