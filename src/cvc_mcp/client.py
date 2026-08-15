"""HTTP client and HTML parsers for CVC Exchange (search.cvc.edu).

The Exchange is a Rails app (Quottly). Three plain-HTTP surfaces cover
everything this server needs:

  GET /api/universities.json          colleges + their GE area catalogs
  GET /api/search.json                course autocomplete -> entity ids
  GET /search?filter[...]             server-rendered result cards
  GET /courses/<id>                   sections, CRNs, live seats, tuition

The search UI looks websocket-driven (StimulusReflex), but the `course`
and GE-requirement search types render fully on a plain GET as long as
`filter[query]` carries the right entity value: `course-<id>` from the
autocomplete, or a bare GE area id from the university's gen_ed_areas.
Free-text `filter[query]` is ignored server-side — always resolve text
to an entity first.
"""

from __future__ import annotations

import json
import re
import ssl
import urllib.error
import urllib.parse
import urllib.request
from html import unescape
from typing import Any

BASE = "https://search.cvc.edu"
USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)

SESSION_NAMES = ("Fall", "Winter", "Spring", "Summer")


class CvcError(Exception):
    """Raised when search.cvc.edu misbehaves or returns something unparseable."""


def _ssl_context() -> ssl.SSLContext:
    # macOS system Python often lacks CA certs; fall back to certifi if present.
    try:
        import certifi  # type: ignore

        return ssl.create_default_context(cafile=certifi.where())
    except ImportError:
        return ssl.create_default_context()


class CvcClient:
    def __init__(self) -> None:
        self._ctx = _ssl_context()
        self._universities: list[dict[str, Any]] | None = None

    # ------------------------------------------------------------- transport

    def _get(self, path: str, params: list[tuple[str, str]] | None = None) -> bytes:
        url = BASE + path
        if params:
            url += "?" + urllib.parse.urlencode(params)
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        try:
            with urllib.request.urlopen(req, timeout=60, context=self._ctx) as resp:
                return resp.read()
        except urllib.error.HTTPError as exc:
            raise CvcError(f"GET {path} returned HTTP {exc.code}") from exc
        except urllib.error.URLError as exc:
            raise CvcError(f"GET {path} failed: {exc.reason}") from exc

    def get_json(self, path: str, params: list[tuple[str, str]] | None = None) -> Any:
        try:
            return json.loads(self._get(path, params))
        except json.JSONDecodeError as exc:
            raise CvcError(f"GET {path} returned non-JSON") from exc

    def get_html(self, path: str, params: list[tuple[str, str]] | None = None) -> str:
        return self._get(path, params).decode("utf-8", errors="replace")

    # ----------------------------------------------------------- data access

    def universities(self) -> list[dict[str, Any]]:
        if self._universities is None:
            data = self.get_json("/api/universities.json")
            self._universities = data.get("universities", [])
        return self._universities

    def find_university(self, name_or_id: str | int) -> dict[str, Any]:
        unis = self.universities()
        text = str(name_or_id).strip()
        if text.isdigit():
            for u in unis:
                if u["id"] == int(text):
                    return u
        needle = text.lower()
        exact = [u for u in unis if u["name"].lower() == needle]
        if exact:
            return exact[0]
        partial = [u for u in unis if needle in u["name"].lower()]
        if len(partial) == 1:
            return partial[0]
        if not partial:
            raise CvcError(f"No college matches {name_or_id!r}")
        names = ", ".join(u["name"] for u in partial[:8])
        raise CvcError(f"{name_or_id!r} is ambiguous: {names}")

    def autocomplete(self, query: str, university_id: int) -> list[dict[str, Any]]:
        data = self.get_json(
            "/api/search.json",
            [("query", query), ("university_id", str(university_id))],
        )
        return [
            {
                "entity_id": r.get("id", ""),
                "label": r.get("text", ""),
                "colleges_offering": r.get("results"),
            }
            for r in data.get("results", [])
        ]

    def search(
        self,
        search_type: str,
        query_entity: str,
        university_id: int,
        sessions: list[str],
        async_only: bool = True,
        available_only: bool = True,
    ) -> list[dict[str, Any]]:
        params: list[tuple[str, str]] = [
            ("filter[search_type]", search_type),
            ("filter[query]", query_entity),
            ("filter[university_id]", str(university_id)),
        ]
        if async_only:
            params.append(("filter[delivery_method_subtypes][]", "online_async"))
        else:
            params.append(("filter[delivery_method_subtypes][]", "online_async"))
            params.append(("filter[delivery_method_subtypes][]", "online_sync"))
        for s in sessions:
            params.append(("filter[session_names][]", s))
        if available_only:
            params.append(("filter[show_only_available]", "true"))
        html = self.get_html("/search", params)
        return parse_search_results(html)

    def course_details(self, course_id: int | str) -> dict[str, Any]:
        html = self.get_html(f"/courses/{course_id}")
        return parse_course_details(html, course_id)


# ------------------------------------------------------------------ parsing


def _text(html: str) -> list[str]:
    """HTML fragment -> non-empty text lines."""
    html = re.sub(r"<(script|style)\b.*?</\1>", "", html, flags=re.S)
    txt = re.sub(r"<[^>]+>", "\n", html)
    return [unescape(l.strip()) for l in txt.splitlines() if l.strip()]


def _labeled(lines: list[str], label: str) -> str:
    """Value following a label line, e.g. Units -> '4.0 Units'."""
    for i, l in enumerate(lines):
        if l == label and i + 1 < len(lines):
            return lines[i + 1]
    return ""


def parse_search_results(html: str) -> list[dict[str, Any]]:
    """Parse /search result cards.

    Cards live inside div.result-items; each has a college name div, an
    <h3>CODE - Title</h3>, labeled Units/Term blocks, and a details link
    to /courses/<id>.
    """
    m = re.search(r'class="result-items[^"]*"', html)
    if not m:
        return []
    zone = html[m.start():]
    results = []
    # Split on card h3 headers; college name precedes each h3.
    chunks = re.split(r"<h3\b", zone)
    for prev, chunk in zip(chunks, chunks[1:]):
        chunk = "<h3" + chunk
        lines = _text(chunk)
        if not lines:
            continue
        header = lines[0]
        hm = re.match(r"(.+?)\s+-\s+(.+)", header)
        link = re.search(r'href="/courses/(\d+)', chunk)
        # College name: last short line of the previous chunk.
        college = ""
        for l in reversed(_text(prev)[-4:]):
            if re.search(r"(College|Center|Academy|City|Institute)", l) and len(l) < 60:
                college = l
                break
        units = _labeled(lines, "Units")
        term = _labeled(lines, "Term")
        tuition = ""
        tm = re.search(r"\$[\d,.]+", chunk)
        if tm:
            tuition = tm.group(0)
        results.append(
            {
                "course_id": int(link.group(1)) if link else None,
                "college": college,
                "code": hm.group(1) if hm else header,
                "title": hm.group(2) if hm else "",
                "units": units,
                "term": term,
                "tuition": tuition,
            }
        )
    # The same /courses/ id appears in multiple links per card; dedupe on id+code.
    seen: set[tuple] = set()
    out = []
    for r in results:
        key = (r["course_id"], r["code"])
        if key not in seen:
            seen.add(key)
            out.append(r)
    return out


def parse_course_details(html: str, course_id: int | str) -> dict[str, Any]:
    lines = _text(html)

    def after(label: str, default: str = "") -> str:
        return _labeled(lines, label) or default

    # Header: "CODE - Title" is the h1-ish line right after "Save to Favorites".
    code_title = ""
    for i, l in enumerate(lines):
        if re.match(r"[A-Z]{1,10}\s?\w{0,6}\d\w*\s+-\s+", l):
            code_title = l
            break
    college = ""
    for l in lines:
        if re.search(r"(College|Center)$", l) and len(l) < 60:
            college = l
            break

    transfers = after("Transfers to:")
    desc = after("Course Description")
    if desc.startswith("Prerequisite"):
        desc = ""

    # Sections: blocks starting at "<Session YYYY>  - <TermType>".
    sections = []
    idx = [
        i
        for i, l in enumerate(lines)
        if re.match(rf"({'|'.join(SESSION_NAMES)})\s+\d{{4}}\s* -", l)
    ]
    for k, i in enumerate(idx):
        end = idx[k + 1] if k + 1 < len(idx) else min(i + 40, len(lines))
        blk = lines[i:end]
        sec: dict[str, Any] = {"session": re.sub(r"\s+", " ", blk[0])}
        if len(blk) > 1 and re.match(r"\w{3}\s+\d+\s+to\s+", blk[1]):
            sec["dates"] = blk[1]
        sec["crn"] = _labeled(blk, "crn:")
        sec["format"] = _labeled(blk, "Format:")
        sec["professor"] = _labeled(blk, "Professor(s):")
        seat = _labeled(blk, "Live Seat Count:")
        if seat:
            sec["seats"] = seat
            # staleness note renders as "- (3 months ago)" nearby
            for l in blk:
                if re.match(r"- \(.+ago\)", l):
                    sec["seats_checked"] = l.strip("- ()")
                    break
        tm = next((l for l in blk if l.startswith("$")), "")
        if tm:
            sec["tuition"] = tm
        if any(l == "Already Started" for l in blk):
            sec["already_started"] = True
        sections.append(sec)

    return {
        "course_id": int(course_id),
        "college": college,
        "course": code_title,
        "c_id": after("C-ID:"),
        "description": desc,
        "prerequisite": after("Prerequisite:"),
        "transfers_to": transfers,
        "units": next((l for l in lines if re.match(r"[\d.]+ (semester|quarter) units", l)), ""),
        "tuition": next((l for l in lines if l.startswith("$")), ""),
        "sections": sections,
        "url": f"{BASE}/courses/{course_id}",
    }
