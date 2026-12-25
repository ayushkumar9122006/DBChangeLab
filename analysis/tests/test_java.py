"""Java: a small Spring application, plain JDBC, MyBatis, MongoDB and Redis."""

from pathlib import Path

from .helpers import component_names, facts, scan, summary

SPRING = {
    "pom.xml": """
        <project><dependencies>
          <dependency><groupId>org.postgresql</groupId><artifactId>postgresql</artifactId>
            <version>42.7.4</version></dependency>
          <dependency><groupId>x</groupId><artifactId>unrelated</artifactId></dependency>
        </dependencies></project>
    """,
    "src/main/java/com/acme/domain/CustomerOrder.java": """
        package com.acme.domain;
        import jakarta.persistence.*;

        @Entity
        public class CustomerOrder {
            @Id private Long id;
            @Column(name = "state") private String status;
            @ManyToOne private Customer customer;
            @OneToMany private java.util.List<Line> lines;
            private static final int LIMIT = 5;
        }
    """,
    "src/main/java/com/acme/domain/Customer.java": """
        package com.acme.domain;
        import jakarta.persistence.*;
        @Entity @Table(name = "customers", schema = "crm")
        public class Customer { @Id Long id; String emailAddress; }
    """,
    "src/main/java/com/acme/data/OrderRepository.java": """
        package com.acme.data;
        import com.acme.domain.CustomerOrder;
        import org.springframework.data.jpa.repository.*;
        public interface OrderRepository extends JpaRepository<CustomerOrder, Long> {
            java.util.List<CustomerOrder> findByStatus(String status);
            @Query("select o, COUNT(o) from CustomerOrder o join Customer c on c.id = o.customer.id")
            java.util.List<CustomerOrder> joined();
            @Query(value = "select id from archive.orders where id = ?1", nativeQuery = true)
            Long archived(Long id);
        }
    """,
    "src/main/java/com/acme/service/OrderService.java": """
        package com.acme.service;
        import com.acme.data.OrderRepository;
        import com.acme.domain.CustomerOrder;
        import org.springframework.jdbc.core.JdbcTemplate;
        import org.springframework.data.redis.core.StringRedisTemplate;
        import jakarta.persistence.EntityManager;
        public class OrderService {
            private final OrderRepository orders;
            private final JdbcTemplate jdbc;
            private final StringRedisTemplate redis;
            private EntityManager em;
            private static final String TOP = \"\"\"
                SELECT id, total
                FROM invoices ORDER BY total DESC
                \"\"\";

            public void place(CustomerOrder order, String table) {
                orders.save(order);
                jdbc.query(TOP, rs -> {});
                jdbc.update("UPDATE stock SET qty = qty - 1 " + "WHERE sku = ?", 1);
                jdbc.query("SELECT * FROM " + table, rs -> {});
                redis.opsForValue().set("order:" + order.getId(), "x");
                redis.delete("orders:latest");
                em.find(CustomerOrder.class, 1L);
                em.createQuery("delete from Customer c where c.id = 1").executeUpdate();
                audit();
            }
            private void audit() { jdbc.execute(String.format("INSERT INTO audit_%s VALUES (1)", "x")); }
        }
    """,
    "src/main/java/com/acme/web/OrderController.java": """
        package com.acme.web;
        import com.acme.service.OrderService;
        import org.springframework.web.bind.annotation.*;
        import org.springframework.scheduling.annotation.Scheduled;
        @RestController
        @RequestMapping("/api/orders")
        public class OrderController {
            private final OrderService service;
            @PostMapping
            public void create() { service.place(null, null); }
            @GetMapping("/{id}")
            public String one(@PathVariable Long id) { return "Select from the menu"; }
            @Scheduled(cron = "0 0 * * * *")
            public void nightly() { service.place(null, null); }
        }
    """,
}


def test_spring_application(tmp_path: Path) -> None:
    result = scan(tmp_path, SPRING)
    assert all(f.status.value == "analyzed" for f in result.files), result.diagnostics
    got = summary(result)
    assert ("customer_order", "table", "maps", "inferred") in got
    assert ("crm.customers", "table", "maps", "exact") in got
    mapped = facts(result, name="customer_order", op="maps")[0]
    assert mapped.target.fields == ["id", "state", "customer_id"]
    # Repository methods, JPQL and the entity manager resolve through the entity.
    reads = {f.location.symbol for f in facts(result, name="customer_order", op="read")}
    assert reads >= {"OrderRepository.findByStatus", "OrderRepository.joined", "OrderService.place"}
    assert facts(result, name="customer_order", op="write")[0].location.symbol == (
        "OrderService.place"
    )
    assert facts(result, name="crm.customers", op="delete")
    assert facts(result, name="archive.orders", op="read", certainty="exact")
    assert facts(result, name="invoices", op="read", certainty="exact")
    assert facts(result, name="stock", op="write", certainty="exact")
    assert ("(dynamic table name)", "table", "unknown", "uncertain") in got
    assert ("order:*", "key_pattern", "write", "inferred") in got
    assert ("orders:latest", "key_pattern", "delete", "exact") in got
    assert component_names(result, "endpoint") == {"POST /api/orders", "GET /api/orders/{id}"}
    assert component_names(result, "job") == {"OrderController.nightly"}
    calls = {(c.caller.symbol, c.callee.symbol) for c in result.calls}
    assert ("OrderController.create", "OrderService.place") in calls
    assert ("OrderService.place", "OrderService.audit") in calls
    dependency = next(d for d in result.dependencies if d.name == "postgresql")
    assert (dependency.ecosystem, dependency.version, dependency.source) == (
        "maven", "42.7.4", "manifest",
    )  # fmt: skip


def test_jdbc_mybatis_mongo_and_jedis(tmp_path: Path) -> None:
    result = scan(
        tmp_path,
        {
            "Dao.java": """
                import java.sql.*;
                import redis.clients.jedis.*;
                import com.mongodb.client.*;
                import org.bson.Document;
                class Dao {
                    void run(MongoDatabase db, JedisPool pool, String name) throws Exception {
                        Connection c = DriverManager.getConnection("jdbc:postgresql://h/db?password=x");
                        String sql = "SELECT id FROM users WHERE id = ?";
                        try (PreparedStatement ps = c.prepareStatement(sql)) { ps.executeQuery(); }
                        String changing = "SELECT 1 FROM a";
                        changing = name;
                        c.prepareStatement(changing);
                        MongoCollection<Document> events = db.getCollection("events");
                        events.insertOne(new Document());
                        db.getCollection("events").find();
                        db.getCollection(name).deleteMany(null);
                        try (Jedis jedis = pool.getResource()) { jedis.hgetAll("user:" + name + ":p"); }
                    }
                }
            """,
            "UserMapper.java": """
                import org.apache.ibatis.annotations.*;
                interface UserMapper {
                    @Select({"SELECT id, email", "FROM accounts WHERE id = #{id}"}) Object one(long id);
                    @Delete("DELETE FROM ${table}") void clear(String table);
                }
            """,
            "Event.java": """
                import org.springframework.data.mongodb.core.*;
                import org.springframework.data.mongodb.core.mapping.Document;
                @Document(collection = "audit_events") class Event {}
                class Store {
                    MongoTemplate mongo;
                    void go(Event e) { mongo.save(e); mongo.find(q(), Event.class); }
                    Object q() { return null; }
                }
            """,
        },
    )
    got = summary(result)
    assert ("users", "table", "read", "exact") in got
    assert not facts(result, name="a")  # the variable was reassigned
    assert ("events", "collection", "write", "exact") in got
    assert ("events", "collection", "read", "exact") in got
    assert ("(dynamic collection name)", "collection", "delete", "uncertain") in got
    assert ("user:*:p", "key_pattern", "read", "inferred") in got
    assert ("accounts", "table", "read", "exact") in got
    assert facts(result, name="accounts")[0].target.fields == ["id", "email"]
    assert facts(result, name="(dynamic table name)", path="UserMapper.java")
    assert {o for n, _, o, _ in got if n == "audit_events"} == {"maps", "write", "read"}
    assert component_names(result, "connection") == {"postgresql"}
    assert "password=x" not in result.model_dump_json()


def test_broken_java_is_reported_and_still_analysed(tmp_path: Path) -> None:
    result = scan(
        tmp_path,
        {"X.java": 'class X { void a(Q q) { q.query("SELECT a FROM t"); } void b( { }'},
    )
    assert result.files[0].status.value == "parse_errors"
    assert facts(result, name="t", op="read")


def test_the_same_method_names_without_sql_are_ignored(tmp_path: Path) -> None:
    result = scan(
        tmp_path,
        {
            "Cart.java": """
                class Cart {
                    Repo r; Map<String, String> map;
                    void a() { r.update("select a colour"); map.get("user:1"); r.find(Order.class); }
                }
            """
        },
    )
    assert result.facts == []
