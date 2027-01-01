"""Shared, bounded reads through the existing Notion, Jira and Drive readers.

Callers choose their existing page ceiling and whether an incomplete listing is a failure.
This module owns only transport pagination and text flattening; source-specific parsing stays
with each caller.
"""


def plain_text(rich_text):
    """Join Notion rich-text fragments without changing spacing or trimming the result."""
    return "".join(str(part.get("plain_text") or "") for part in rich_text or () if isinstance(part, dict))


def _pages(read, path, body, limit, missing_cursor, limit_error, strict):
    rows, cursor = [], None
    for _ in range(limit):
        if body is None:
            suffix = f"&start_cursor={cursor}" if cursor else ""
            data = read(path + suffix)
        else:
            data = read(path, {**body, **({"start_cursor": cursor} if cursor else {})})
        rows.extend(data["results"] if strict else data.get("results", []))
        cursor = data.get("next_cursor")
        if not data.get("has_more"):
            return rows
        if not cursor:
            if missing_cursor:
                raise ValueError("PAGING")
            return rows
    if limit_error:
        raise ValueError(limit_error)
    return rows


def children(readers, block_id, *, max_pages=100, require_cursor=False, limit_error="too many blocks", strict=False):
    """Return every available page of Notion block children, or the caller's bounded failure."""
    return _pages(readers.notion, f"blocks/{block_id}/children?page_size=100", None, max_pages,
                  require_cursor, limit_error, strict)


def database_rows(readers, source_id, *, max_pages=100, require_cursor=False, limit_error="too many rows", strict=False):
    """Return raw rows from every page of a Notion data-source query."""
    return _pages(readers.notion, f"data_sources/{source_id}/query", {"page_size": 100}, max_pages,
                  require_cursor, limit_error, strict)


def jira_pages(readers, params, *, max_pages=100, require_cursor=False, limit_error="too many issues", strict=False):
    """Yield each page of Jira search issues, preserving the caller's query parameters."""
    token = None
    for _ in range(max_pages):
        got = readers.jira("/rest/api/3/search/jql", {**params, **({"nextPageToken": token} if token else {})})
        yield got["issues"] if strict else got.get("issues", [])
        token = got.get("nextPageToken")
        if got.get("isLast", not token):
            return
        if not token:
            if require_cursor:
                raise ValueError("PAGING")
            return
    if limit_error:
        raise ValueError(limit_error)


def jira_search(readers, params, *, max_pages=100, require_cursor=False, limit_error="too many issues", strict=False):
    """Return all Jira search issues, preserving the caller's JQL, fields and failure policy."""
    return [issue for page in jira_pages(readers, params, max_pages=max_pages, require_cursor=require_cursor,
                                         limit_error=limit_error, strict=strict) for issue in page]


def drive_read(readers, file_id):
    """Return the existing Drive reader's result unchanged."""
    return readers.drive(file_id)
