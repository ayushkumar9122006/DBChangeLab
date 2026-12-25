"""Go: a small service over several packages, GORM, MongoDB, Redis and HTTP routers."""

from pathlib import Path

from .helpers import component_names, facts, scan, summary

SERVICE = {
    "go.mod": """
        module github.com/acme/shop

        require (
            github.com/lib/pq v1.10.9
            github.com/unrelated/thing v1.0.0
        )
    """,
    "main.go": """
        package main

        import (
            "net/http"

            "github.com/acme/shop/internal/store"
        )

        type server struct { store *store.Store }

        func main() {
            s := &server{store: store.New(nil)}
            mux := http.NewServeMux()
            mux.HandleFunc("GET /orders", s.list)
            mux.HandleFunc("/health", func(w http.ResponseWriter, r *http.Request) {})
        }

        func (s *server) list(w http.ResponseWriter, r *http.Request) {
            s.store.Orders(r.Context(), "x")
        }
    """,
    "internal/store/store.go": """
        package store

        import (
            "context"
            "database/sql"
            "fmt"

            _ "github.com/lib/pq"
        )

        const topOrders = `SELECT id, total FROM orders ORDER BY total DESC LIMIT $1`

        type Store struct { db *sql.DB }

        func New(db *sql.DB) *Store { return &Store{db: db} }

        func (s *Store) Orders(ctx context.Context, table string) error {
            _, err := s.db.QueryContext(ctx, topOrders, 5)
            s.db.ExecContext(ctx, "DELETE FROM "+"carts WHERE id = $1", 1)
            s.db.QueryRow(fmt.Sprintf("SELECT 1 FROM %s", table))
            q := "SELECT 1 FROM ignored"
            q = table
            s.db.Query(q)
            return record(ctx, s)
        }
    """,
    "internal/store/audit.go": """
        package store

        import "context"

        func record(ctx context.Context, s *Store) error {
            _, err := s.db.ExecContext(ctx, "INSERT INTO audit (what) VALUES ($1)", "x")
            return err
        }
    """,
}


def test_service_across_packages(tmp_path: Path) -> None:
    result = scan(tmp_path, SERVICE)
    assert all(f.status.value == "analyzed" for f in result.files), result.diagnostics
    got = summary(result)
    assert ("orders", "table", "read", "exact") in got
    assert ("carts", "table", "delete", "exact") in got
    assert ("audit", "table", "write", "exact") in got
    assert ("(dynamic table name)", "table", "unknown", "uncertain") in got
    assert not facts(result, name="ignored")
    order = facts(result, name="orders")[0]
    assert order.target.engine == "postgresql" and order.target.fields == ["id", "total"]
    assert order.location.symbol == "Store.Orders"
    assert component_names(result, "endpoint") == {"GET /orders", "ANY /health"}
    calls = {(c.caller.symbol, c.callee.path, c.callee.symbol) for c in result.calls}
    assert ("server.list", "internal/store/store.go", "Store.Orders") in calls
    assert ("Store.Orders", "internal/store/audit.go", "record") in calls
    endpoint = next(c for c in result.components if c.name == "GET /orders")
    linked = [c for c in result.calls if c.caller.component_id == endpoint.id]
    assert [c.callee.symbol for c in linked] == ["Store.Orders"]
    assert [(d.name, d.version) for d in result.dependencies if d.source == "manifest"] == [
        ("github.com/lib/pq", "v1.10.9")
    ]


def test_gorm(tmp_path: Path) -> None:
    result = scan(
        tmp_path,
        {
            "models/models.go": """
                package models
                import "gorm.io/gorm"
                type Category struct { gorm.Model; Name string; Items []Item }
                type Item struct {
                    ID uint `gorm:"primaryKey"`
                    CategoryID uint
                    SKU string `gorm:"column:sku_code"`
                    Hidden string `gorm:"-"`
                }
                func (Item) TableName() string { return "stock_items" }
                type NotAModel struct { Name string }
            """,
            "repo.go": """
                package app
                import ( "example.com/app/models"; "gorm.io/gorm" )
                func run(db *gorm.DB, item *models.Item, id int) {
                    var all []models.Category
                    db.Where("name = ?", "x").Order("id").Find(&all)
                    db.Create(item)
                    db.Model(&models.Item{}).Where("id = ?", id).Update("sku_code", "y")
                    db.Delete(&models.Item{}, id)
                    db.Table("legacy").Count(nil)
                    db.Raw("SELECT * FROM reports").Scan(&all)
                }
            """,
        },
    )
    got = summary(result)
    assert ("categories", "table", "maps", "inferred") in got
    assert ("stock_items", "table", "maps", "exact") in got
    assert facts(result, name="stock_items", op="maps")[0].target.fields == [
        "id", "category_id", "sku_code",
    ]  # fmt: skip
    assert component_names(result, "orm_model") == {"Category", "Item"}
    assert facts(result, name="categories", op="read")
    assert {f.operation.value for f in facts(result, name="stock_items")} == {
        "maps", "write", "delete",
    }  # fmt: skip
    assert ("legacy", "table", "read", "exact") in got
    assert ("reports", "table", "read", "exact") in got


def test_gin_mongo_redis_and_jobs(tmp_path: Path) -> None:
    result = scan(
        tmp_path,
        {
            "app.go": """
                package app
                import (
                    "context"
                    "github.com/gin-gonic/gin"
                    "github.com/redis/go-redis/v9"
                    "github.com/robfig/cron/v3"
                    "go.mongodb.org/mongo-driver/v2/mongo"
                )
                type api struct { cache *redis.Client; events *mongo.Collection }

                func routes(a *api, r *gin.Engine, c *cron.Cron, db *mongo.Database) {
                    v1 := r.Group("/api").Group("v1")
                    v1.GET("/users/:id", a.user)
                    r.POST("/login", login)
                    c.AddFunc("@daily", cleanup)
                    coll := db.Collection("sessions")
                    coll.DeleteMany(context.TODO(), nil)
                    db.Collection("events").InsertOne(context.TODO(), nil)
                }
                func (a *api) user(c *gin.Context) {
                    a.cache.Get(c, "user:"+c.Param("id"))
                    a.cache.Set(c, "users:last", 1, 0)
                }
                func cleanup() { rdb := redis.NewClient(nil); rdb.Del(nil, "tmp") }
            """,
            "login.go": "package app\n\nfunc login() {}\n",
        },
    )
    got = summary(result)
    assert component_names(result, "endpoint") == {"GET /api/v1/users/:id", "POST /login"}
    assert component_names(result, "job") == {"cleanup"}
    assert ("sessions", "collection", "delete", "exact") in got
    assert ("events", "collection", "write", "exact") in got
    assert ("user:*", "key_pattern", "read", "inferred") in got
    assert ("users:last", "key_pattern", "write", "exact") in got
    assert ("tmp", "key_pattern", "delete", "exact") in got
    endpoint = next(c for c in result.components if c.name == "GET /api/v1/users/:id")
    assert {f.component_id for f in facts(result, kind="key_pattern", op="read")} == {endpoint.id}
    login = next(c for c in result.components if c.name == "POST /login")
    assert any(
        c.caller.component_id == login.id and c.callee.symbol == "login" for c in result.calls
    )


def test_router_groups_and_methods(tmp_path: Path) -> None:
    result = scan(
        tmp_path,
        {
            "a.go": """
                package a
                import "github.com/gorilla/mux"
                func f(r *mux.Router) {
                    api := r.PathPrefix("/api").Subrouter()
                    api.HandleFunc("/x", h).Methods("GET", "POST")
                }
                func h() {}
            """,
            "b.go": """
                package a
                import "github.com/go-chi/chi/v5"
                func g(r chi.Router, m map[string]string) { r.Get("/y", h); m.Get("not a path", 1) }
            """,
        },
    )
    assert component_names(result, "endpoint") == {"GET,POST /api/x", "GET /y"}
