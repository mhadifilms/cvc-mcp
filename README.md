# cvc-mcp

MCP server for [CVC Exchange](https://search.cvc.edu) — search online courses
across all 115+ California community colleges from Claude (or any MCP client).

The Exchange is the cross-enrollment system built on CCCApply: if your home
college's section is full, another college's online section transfers the same
way. This server makes that searchable without clicking through the site.

## Tools

| Tool | What it does |
|---|---|
| `list_colleges` | Colleges on the Exchange, with ids |
| `list_ge_areas` | GE areas (IGETC / Cal-GETC / CSU GE) searchable for a college |
| `find_course` | Resolve "MATH 1A" to an Exchange entity id |
| `search_sections` | Online sections of an articulated course equivalent, statewide |
| `search_by_ge_area` | Everything online satisfying a GE area |
| `course_details` | CRNs, dates, professor, tuition, live seat counts |

Course search is articulation-aware: searching MATH 1A with Foothill as your
home college returns other colleges' *equivalents of Foothill's MATH 1A*, not a
text match.

## Install

```json
{
  "mcpServers": {
    "cvc": {
      "type": "stdio",
      "command": "uvx",
      "args": ["--from", "git+https://github.com/mhadifilms/cvc-mcp", "cvc-mcp"]
    }
  }
}
```

## Notes

- Read-only. Enrollment still happens through CCCApply at the teaching college.
- Seat counts are the Exchange's own cached numbers and can be stale —
  `course_details` includes when each count was last checked.
- No API key. The server speaks the same plain HTTP the site's own frontend
  uses (`/api/search.json`, `/api/universities.json`, server-rendered
  `/search` and `/courses/<id>` pages).
- Free-text search on the site streams over websockets and is ignored on
  plain GETs — that's why every tool resolves text to an entity id first.
