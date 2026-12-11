"""In-memory stand-in for the Supabase python client.

db.py talks to postgrest through a small chainable surface:

    client.table(name).select("*").eq(col, val).limit(n).execute() -> .data
    client.table(name).insert(payload).execute()                   -> .data
    client.table(name).update(patch).eq("id", src).execute()       -> .data
    client.table(name).delete().eq("id", src).execute()            -> .data

FakeSupabase implements exactly that against plain dicts of lists, so the
whole db read/write pipeline (surrogate ids, column mapping, fk resolution)
runs unchanged in tests without a network or credentials. Rows are stored as
raw Supabase-shaped dicts (string ids, grand_total/quantity/order_type …);
the fixtures seed them to mirror the real project's schema.

Like the real REST client, every row that enters or leaves is a deep copy: no
dict is ever shared between the store and a caller, so db.py cannot alias a
cached row back onto its own storage by accident.
"""
from copy import deepcopy


class _Response:
    def __init__(self, data):
        self.data = data


class _Builder:
    def __init__(self, store, table, op):
        self._store = store
        self._table = table
        self._op = op          # "select" | "insert" | "update" | "delete"
        self._filters = []     # [(col, val)] equality constraints
        self._payload = None
        self._limit = None
        self._ordering = None

    # --- chainable filters -------------------------------------------------
    def select(self, _cols="*"):
        return self

    def insert(self, payload):
        self._op = "insert"
        self._payload = payload
        return self

    def update(self, patch):
        self._op = "update"
        self._payload = patch
        return self

    def delete(self):
        self._op = "delete"
        return self

    def eq(self, col, val):
        self._filters.append((col, val))
        return self

    def limit(self, n):
        self._limit = n
        return self

    def order(self, column, *, ascending=True):
        self._ordering = (column, ascending)
        return self

    def range(self, *_a, **_k):
        return self

    # --- terminal ----------------------------------------------------------
    def execute(self):
        rows = self._store.setdefault(self._table, [])
        if self._op == "insert":
            row = deepcopy(self._payload)
            rows.append(row)
            return _Response([deepcopy(row)])
        if self._op == "update":
            updated = []
            for row in rows:
                if all(row.get(c) == v for c, v in self._filters):
                    row.update(deepcopy(self._payload))
                    updated.append(deepcopy(row))
            return _Response(updated)
        if self._op == "delete":
            kept = [row for row in rows
                    if not all(row.get(c) == v for c, v in self._filters)]
            removed = len(rows) - len(kept)
            self._store[self._table] = kept
            return _Response([{"deleted": removed}])
        # select
        matched = [deepcopy(row) for row in rows
                   if all(row.get(c) == v for c, v in self._filters)]
        if self._ordering is not None:
            column, ascending = self._ordering
            matched.sort(key=lambda row: (row.get(column) is None, row.get(column)),
                         reverse=not ascending)
        if self._limit is not None:
            matched = matched[:self._limit]
        return _Response(matched)


class FakeSupabase:
    """A drop-in for ``supabase.Client`` backed by an in-memory dict."""

    def __init__(self, tables=None):
        self.tables: dict[str, list[dict]] = {
            k: [deepcopy(r) for r in v] for k, v in (tables or {}).items()}

    def table(self, name: str) -> _Builder:
        return _Builder(self.tables, name, "select")
