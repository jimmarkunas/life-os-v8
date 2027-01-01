"""Shared paged source reads through the existing brain Host/readers."""


def plain_text(parts, *, strip=False, coerce=False, dict_only=False):
    """Flatten Notion rich-text fragments, with optional legacy input handling."""
    values = []
    for part in parts or ():
        if dict_only and not isinstance(part, dict):
            continue
        value = part.get("plain_text", "")
        values.append(str(value or "") if coerce else value)
    text = "".join(values)
    return text.strip() if strip else text


def notion_pages(readers, path, body=None, *, page_limit, strict_cursor=False, limit_error=None, require_results=False,
                 empty_results=False):
    """Yield every page result while preserving the caller's cursor and limit policy."""
    cursor = None
    for _ in range(page_limit):
        more = f"&start_cursor={cursor}" if cursor and body is None else ""
        payload = None if body is None else {**body, **({"start_cursor": cursor} if cursor else {})}
        page = readers.notion(path + more, payload)
        results = page["results"] if require_results else page.get("results", [])
        if empty_results and results is None:
            results = []
        yield from results
        if not page.get("has_more"):
            return
        cursor = page.get("next_cursor")
        if not cursor:
            if strict_cursor:
                raise ValueError("PAGING")
            return
    if limit_error:
        raise ValueError(limit_error)


def iter_children(readers, block_id, *, page_limit=50, strict_cursor=False, limit_error=None, require_results=False,
                  empty_results=False):
    """Yield block children by page, preserving streaming callers."""
    path = f"blocks/{block_id}/children?page_size=100"
    return notion_pages(readers, path, page_limit=page_limit, strict_cursor=strict_cursor,
                        limit_error=limit_error, require_results=require_results, empty_results=empty_results)


def children(readers, block_id, *, page_limit=50, strict_cursor=False, limit_error=None, require_results=False,
             empty_results=False):
    """Return all block children, paged by Notion's cursor."""
    return list(iter_children(readers, block_id, page_limit=page_limit, strict_cursor=strict_cursor,
                              limit_error=limit_error, require_results=require_results, empty_results=empty_results))


def database_rows(readers, source_id, *, page_limit=100, strict_cursor=True, limit_error="too many rows"):
    """Return all rows in a Notion data source, in API order."""
    return list(notion_pages(readers, f"data_sources/{source_id}/query", {"page_size": 100},
                             page_limit=page_limit, strict_cursor=strict_cursor, limit_error=limit_error,
                             require_results=True))


def jira_search(readers, params, *, page_limit=100, strict_cursor=False, limit_error=None, require_issues=False):
    """Yield issue rows from the existing paged Jira JQL endpoint."""
    token = None
    for _ in range(page_limit):
        page = readers.jira("/rest/api/3/search/jql", {**params, **({"nextPageToken": token} if token else {})})
        issues = page["issues"] if require_issues else page.get("issues", [])
        yield from issues
        token = page.get("nextPageToken")
        if page.get("isLast", not token):
            return
        if not token:
            if strict_cursor:
                raise ValueError("PAGING")
            return
    if limit_error:
        raise ValueError(limit_error)


def drive_read(readers, file_id):
    """Read a Drive file through the caller's existing Host/reader."""
    return readers.drive(file_id)
