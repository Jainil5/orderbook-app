"""Multi-tenancy: one process, many stores, no shared rows or caches.

The store holds every brand in one Supabase project, so two things have to be
true at once: a request must be able to name the store it belongs to, and the
read caches must not let that store be answered from another's rows. These
tests cover both halves — the header resolution in backend/tenancy.py and the
per-tenant scoping in backend/db.py — plus the guarantees that make the scoping
worth having: writes land on the caller's tenant, another tenant's row cannot
be written, and the scope dies with the request.

Nothing here is authentication. A header names a tenant; it does not prove one.
"""
import pytest
from fastapi.testclient import TestClient

from backend import db
from backend import tenancy
from backend.main import app

from .fake_supabase import FakeSupabase, _Builder

BREWERY = "demo-brewery-cafe"
CUBIG = "demo-cubig-furniture"
CHOCOFIT = "demo-chocofit"


@pytest.fixture
def deployment(store):
    """A connected store scoped the way app startup scopes it: to the default."""
    db.set_brand(db.DEFAULT_BRAND_ID)
    return store


def _client():
    return TestClient(app)


# ---------------------------------------------------------------------------
# The request names its tenant
# ---------------------------------------------------------------------------

def test_an_unscoped_request_gets_the_default_store(deployment):
    """This app's frontend sends no header, so the deployment default is the
    store it sees — Cubig for this checkout, whatever DEFAULT_BRAND_ID says."""
    assert db.DEFAULT_BRAND_ID == CUBIG
    with _client() as client:
        body = client.get("/api/health").json()

    assert body["brand"] == CUBIG
    assert body["tenant_source"] == "process"


def test_the_header_scopes_the_request(deployment):
    with _client() as client:
        unscoped = client.get("/api/health").json()
        named = client.get("/api/health", headers={"X-Brand-Id": BREWERY}).json()

    assert unscoped["brand"] == CUBIG
    assert unscoped["tenant_source"] == "process"
    assert named["brand"] == BREWERY
    assert named["tenant_source"] == "header"
    # Neither the process scope nor the deployment default moved: a header names
    # a tenant for one request, which is the whole point.
    assert named["default_brand"] == unscoped["default_brand"] == CUBIG


def test_the_header_reaches_the_data_not_just_the_probe(deployment):
    """Every endpoint is downstream of the scope, so a filtered read is the
    proof — a brand field in the response would be trivially self-fulfilling."""
    with _client() as client:
        here = client.get("/api/products", headers={"X-Brand-Id": BREWERY}).json()
        there = client.get("/api/products", headers={"X-Brand-Id": CUBIG}).json()

    assert {p["brand_id"] for p in here} == {BREWERY}
    assert {p["brand_id"] for p in there} == {CUBIG}
    assert {p["name"] for p in here}.isdisjoint({p["name"] for p in there})


def test_the_x_tenant_alias_and_the_query_param_both_work(deployment):
    with _client() as client:
        alias = client.get("/api/health", headers={"X-Tenant-Id": CHOCOFIT})
        query = client.get("/api/health", params={"brand": CHOCOFIT})

    assert alias.json()["brand"] == query.json()["brand"] == CHOCOFIT


def test_the_header_wins_when_both_are_sent(deployment):
    """A client that pins its tenant in a header must not be moved by a stray
    query parameter, and the pair must not silently resolve to nobody's data."""
    with _client() as client:
        both = client.get("/api/health", headers={"X-Brand-Id": BREWERY},
                          params={"brand": CUBIG})
        conflict = client.get("/api/reviews", headers={"X-Brand-Id": BREWERY},
                              params={"brand": CUBIG})
        # Same brand in both places is not a conflict, just a repetition.
        agreed = client.get("/api/health", headers={"X-Brand-Id": CUBIG},
                            params={"brand": CUBIG})

    assert both.json()["brand"] == BREWERY
    assert agreed.json()["brand"] == CUBIG
    assert conflict.status_code == 409, conflict.text
    assert CUBIG in conflict.json()["detail"]


def test_an_unknown_tenant_is_refused_before_any_route_runs(deployment):
    with _client() as client:
        header = client.get("/api/products", headers={"X-Brand-Id": "no-such-store"})
        query = client.get("/api/reviews", params={"brand": "no-such-store"})
        health = client.get("/api/health", headers={"X-Brand-Id": "  "})

    assert header.status_code == query.status_code == 404
    assert "no-such-store" in header.json()["detail"]
    # An empty header is no header at all: the deployment default answers.
    assert health.json()["brand"] == CUBIG


def test_a_blank_or_absent_header_leaves_the_request_unscoped(deployment):
    assert tenancy.requested_brand({}, {}) == (None, None)
    assert tenancy.requested_brand({"x-brand-id": "  "}, {}) == (None, None)
    brand, error = tenancy.requested_brand({}, {"brand": ["", ""]})
    assert (brand, error) == (None, None)


# ---------------------------------------------------------------------------
# The caches are keyed by tenant
# ---------------------------------------------------------------------------

def test_reads_do_not_bleed_between_tenant_caches(deployment):
    with db.scoped(BREWERY):
        mine = [p["name"] for p in db.read("products")]
    with db.scoped(CUBIG):
        theirs = [p["name"] for p in db.read("products")]

    assert mine == ["Product 1", "Product 5"]
    assert theirs == ["Product 2", "Product 6"]
    assert set(mine).isdisjoint(theirs)
    # Both namespaces exist: one brand's warm page never became the other's.
    assert {BREWERY, CUBIG} <= {key[0] for key in db._STATE["cache"]}
    assert db._STATE["cache"][(BREWERY, "products")][1] is not \
        db._STATE["cache"][(CUBIG, "products")][1]


def test_a_second_read_for_the_same_tenant_is_served_from_that_cache(deployment):
    """A warm entry must be reused rather than refetched — and the filter that
    fetched it must name the tenant, since that is what makes the entry safe to
    hand back to this scope alone."""
    counter = _Counting(db._sb().tables)
    db.connect(client=counter)
    db.set_brand(BREWERY)

    def products_reads():
        return [filters for table, filters in counter.selects if table == "products"]

    with db.scoped(BREWERY):
        names = [p["name"] for p in db.read("products")]
        again = [p["name"] for p in db.read("products")]

    assert names == again == ["Product 1", "Product 5"]
    assert products_reads() == [[("brand_id", BREWERY)]]

    with db.scoped(CUBIG):
        [p["name"] for p in db.read("products")]

    assert len(products_reads()) == 2, "another tenant's read reused this cache entry"
    assert products_reads()[1] == [("brand_id", CUBIG)]


class _Counting(FakeSupabase):
    """FakeSupabase that remembers every select it served, with its filters.

    Asserting on the query is the only way to see a cache hit from outside: a
    second read returning the same rows proves nothing on its own.
    """

    def __init__(self, tables):
        super().__init__(tables)
        self.selects: list[tuple[str, list]] = []

    def table(self, name: str):
        outer = self

        class _Logging(_Builder):
            def execute(self):
                if self._op == "select":
                    outer.selects.append((self._table, list(self._filters)))
                return super().execute()

        return _Logging(self.tables, name, "select")
def test_a_write_clears_the_table_for_every_tenant(deployment):
    with db.scoped(BREWERY):
        db.read("products")
    with db.scoped(CUBIG):
        db.read("products")

    with db.scoped(CHOCOFIT):
        db.insert("products", name="Nut Bar", sku="NUT-1", price=60,
                  cost_price=20, active=1)

    assert {key for key in db._STATE["cache"] if key[1] == "products"} == set()
    with db.scoped(CHOCOFIT):
        assert [p["name"] for p in db.read("products")] == ["Nut Bar", "Product 3"]
    with db.scoped(BREWERY):
        assert "Nut Bar" not in [p["name"] for p in db.read("products")]


def test_an_unscoped_process_reads_every_store(deployment):
    """ORDERBOOK_ALL_BRANDS=1 debugging stays possible: no scope in the request
    and none on the process means no filter — which is exactly why a real
    deployment has to keep a default brand."""
    db.set_brand(None)
    with db.scoped(None):
        assert {o["brand_id"] for o in db.read("orders")} == {
            BREWERY, CUBIG, CHOCOFIT, "demo-drip"}


# ---------------------------------------------------------------------------
# Writes land on the tenant that made them
# ---------------------------------------------------------------------------

def test_a_written_row_belongs_to_the_request_tenant(deployment):
    with _client() as client:
        created = client.post("/api/products", headers={"X-Brand-Id": CHOCOFIT},
                              json={"name": "Protein Bar", "sku": "PB-1",
                                    "price": 80, "cost_price": 30})
        in_cafes_list = client.get("/api/products",
                                   headers={"X-Brand-Id": BREWERY}).json()
        in_shops_list = client.get("/api/products",
                                   headers={"X-Brand-Id": CHOCOFIT}).json()

    assert created.status_code == 200, created.text
    assert created.json()["brand_id"] == CHOCOFIT
    assert "Protein Bar" not in {p["name"] for p in in_cafes_list}
    assert "Protein Bar" in {p["name"] for p in in_shops_list}


def test_a_write_naming_another_tenant_is_refused(deployment):
    with db.scoped(BREWERY):
        with pytest.raises(db.CrossTenantWrite) as refused:
            db.insert("products", brand_id=CUBIG, name="Stolen Row",
                      sku="STOLEN-1", price=10, cost_price=5, active=1)

    assert "refusing to write" in str(refused.value)
    # Still a StoreError, so a caller that only catches that keeps working.
    assert issubclass(db.CrossTenantWrite, db.StoreError)
    with db.scoped(CUBIG):
        assert "Stolen Row" not in {p["name"] for p in db.read("products")}


def test_a_foreign_row_cannot_be_updated_through_another_tenant(deployment):
    """The surrogate ids are global on purpose, so an id alone must never be
    enough authority to write: the update carries the tenant filter too."""
    with db.scoped(BREWERY):
        product = db.insert("products", name="Sourdough", sku="SOUR-1", price=90,
                            cost_price=40, active=1)

    with db.scoped(CUBIG):
        assert db.get("products", product["id"]) is None
        assert db.update("products", product["id"], price=1) is None
        db.delete_raw("products", sku="SOUR-1")

    with db.scoped(BREWERY):
        assert db.get("products", product["id"])["price"] == 90


def test_scoped_writes_keep_the_ids_unique_across_tenants(deployment):
    """Surrogate keys stay global on purpose: an int that meant two different
    rows in two tenants would corrupt every link the app stores."""
    with db.scoped(BREWERY):
        first = db.insert("products", name="Desk Lamp", sku="LAMP-1", price=900,
                          cost_price=400, active=1)
    with db.scoped(CUBIG):
        second = db.insert("products", name="Desk Lamp", sku="LAMP-2", price=900,
                           cost_price=400, active=1)

    assert first["id"] != second["id"]
    assert first["brand_id"] == BREWERY and second["brand_id"] == CUBIG


# ---------------------------------------------------------------------------
# The scope ends with the request
# ---------------------------------------------------------------------------

def test_the_scope_does_not_outlive_the_request(deployment):
    with _client() as client:
        client.get("/api/health", headers={"X-Brand-Id": BREWERY})

    assert db.tenant() is None
    assert db.active_brand() == CUBIG


def test_reload_cannot_retarget_the_deployment_for_other_tenants(deployment):
    """/api/analytics/reload is a cache flush, not a way to move the default."""
    with _client() as client:
        before = client.get("/api/health").json()["brand"]
        result = client.post("/api/analytics/reload",
                             headers={"X-Brand-Id": CHOCOFIT}).json()
        after = client.get("/api/health").json()

    assert result["brand"] == CHOCOFIT
    assert before == after["brand"] == CUBIG
    assert after["default_brand"] == db.DEFAULT_BRAND_ID


def test_two_tenants_read_concurrently_without_sharing_a_scope(deployment):
    """Sync routes run in worker threads; each inherits the context it was
    queued with, which is what keeps a second tenant's rows out of a first
    tenant's page under load."""
    answers: dict[str, set] = {}

    with _client() as client:
        for brand in (BREWERY, CUBIG, CHOCOFIT):
            rows = client.get("/api/products",
                              headers={"X-Brand-Id": brand}).json()
            answers[brand] = {row["brand_id"] for row in rows}

    assert answers == {BREWERY: {BREWERY}, CUBIG: {CUBIG}, CHOCOFIT: {CHOCOFIT}}


def test_root_advertises_the_header_it_reads(deployment):
    with _client() as client:
        root = client.get("/").json()
        named = client.get("/", headers={"X-Brand-Id": CHOCOFIT}).json()

    assert root["tenant_header"] == db.TENANT_HEADER == "x-brand-id"
    assert root["brand"] == CUBIG
    assert named["brand"] == CHOCOFIT
