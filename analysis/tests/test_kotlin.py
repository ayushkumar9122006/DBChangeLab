"""Kotlin: Spring with JPA and JDBC, Exposed, Ktor, and calls between files."""

from pathlib import Path

from .helpers import calls, component_names, facts, scan, summary

SPRING = {
    "build.gradle.kts": """
        dependencies {
            implementation("org.postgresql:postgresql:42.7.4")
        }
    """,
    "src/main/kotlin/com/acme/Domain.kt": """
        package com.acme

        import jakarta.persistence.*
        import org.springframework.data.mongodb.core.mapping.Document

        @Entity
        class CustomerOrder(
            @Id val id: Long? = null,
            @Column(name = "state") var status: String,
            @ManyToOne val customer: Customer,
            @OneToMany val lines: List<Line>,
        ) {
            @Transient
            var cached: Int = 0
            var note: String? = null
            val label get() = "order"
        }

        @Entity
        @Table(name = "customers", schema = "crm")
        data class Customer(@Id val id: Long, val emailAddress: String)

        @Document("events")
        class Event(@Id val id: String, val kind: String)
    """,
    "src/main/kotlin/com/acme/OrderRepository.kt": """
        package com.acme

        import org.springframework.data.jpa.repository.*

        interface OrderRepository : JpaRepository<CustomerOrder, Long> {
            fun findByStatus(status: String): List<CustomerOrder>

            @Query(value = "select id from archive.orders where id = ?1", nativeQuery = true)
            fun archived(id: Long): Long
        }
    """,
    "src/main/kotlin/com/acme/service/OrderService.kt": '''
        package com.acme.service

        import com.acme.CustomerOrder
        import com.acme.OrderRepository
        import org.springframework.data.redis.core.StringRedisTemplate
        import org.springframework.jdbc.core.JdbcTemplate
        import org.springframework.stereotype.Service

        const val PAID = "UPDATE invoices SET paid = true WHERE id = ?"

        interface Notifier { fun send(id: Long) }

        class MailNotifier : Notifier {
            override fun send(id: Long) { println(id) }
        }

        @Service
        class OrderService(
            private val orders: OrderRepository,
            private val jdbc: JdbcTemplate,
            private val redis: StringRedisTemplate,
            private val notifier: Notifier,
        ) {
            fun pay(id: Long, table: String) {
                orders.save(orders.findById(id).get())
                jdbc.update(PAID, id)
                jdbc.query("""
                    SELECT i.id, i.total
                    FROM invoices i
                    WHERE i.id = $id
                """.trimIndent())
                jdbc.update("DELETE FROM audit WHERE order_id = ${id}")
                jdbc.execute("TRUNCATE TABLE $table")
                redis.opsForValue().set("order:$id", "paid")
                notifier.send(id)
                log()
            }

            private fun log() = jdbc.update("INSERT INTO log (message) VALUES ('x')")
        }
    ''',
    "src/main/kotlin/com/acme/web/OrderController.kt": """
        package com.acme.web

        import com.acme.service.OrderService
        import org.springframework.web.bind.annotation.*

        @RestController
        @RequestMapping("/orders")
        class OrderController(private val service: OrderService) {
            @PostMapping("/{id}/pay")
            fun pay(@PathVariable id: Long) = service.pay(id, "x")

            @GetMapping
            fun list(): String = "SELECT everything you want"
        }
    """,
}

EXPOSED = {
    "src/Tables.kt": """
        package shop

        import org.jetbrains.exposed.dao.*
        import org.jetbrains.exposed.dao.id.*
        import org.jetbrains.exposed.sql.*

        object Users : LongIdTable("app_users") {
            val name = varchar("full_name", 50)
            val email = varchar("email", 80).nullable().uniqueIndex()
        }

        object CityTable : Table() {
            val id = integer("id")
        }

        class User(id: EntityID<Long>) : LongEntity(id) {
            companion object : LongEntityClass<User>(Users)
            var name by Users.name
        }
    """,
    "src/App.kt": """
        package shop.web

        import io.ktor.server.application.*
        import io.ktor.server.routing.*
        import org.jetbrains.exposed.sql.*
        import shop.CityTable
        import shop.User
        import shop.Users

        fun Application.module() {
            routing {
                route("/users") {
                    get("/{id}") {
                        call.respond(Users.selectAll().where { Users.id eq 1 }.toList())
                    }
                    delete {
                        Users.deleteWhere { Users.id eq 1 }
                    }
                }
                orders()
            }
            SchemaUtils.create(Users, CityTable)
        }

        fun report() {
            (Users innerJoin CityTable).select(Users.name).toList()
            User.find { Users.name eq "x" }
            User.new { name = "y" }
            listOf(1).select { it > 1 }
        }
    """,
    "src/Orders.kt": """
        package shop.web

        import io.ktor.server.routing.Route
        import io.ktor.server.routing.post
        import org.jetbrains.exposed.sql.insert
        import shop.Users

        fun Route.orders() {
            post("/orders") {
                Users.insert { it[name] = "z" }
            }
        }
    """,
}


def test_spring_application(tmp_path: Path) -> None:
    result = scan(tmp_path, SPRING)
    assert {f.status.value for f in result.files} == {"analyzed"}
    [order] = facts(result, name="customer_order", op="maps")
    assert order.target.fields == ["id", "state", "customer_id", "note"]
    [customer] = facts(result, name="crm.customers", op="maps")
    assert customer.target.fields == ["id", "email_address"]
    found = summary(result)
    assert ("events", "collection", "maps", "exact") in found
    assert ("archive.orders", "table", "read", "exact") in found
    assert ("customer_order", "table", "read", "inferred") in found
    assert ("customer_order", "table", "write", "inferred") in found
    assert ("invoices", "table", "write", "exact") in found
    assert ("invoices", "table", "read", "inferred") in found  # "$id" in a plain template
    assert ("audit", "table", "delete", "inferred") in found
    assert ("order:*", "key_pattern", "write", "inferred") in found
    assert ("log", "table", "write", "exact") in found
    assert not any("dbcl_dyn" in name for name, *_ in found)
    assert component_names(result, "endpoint") == {"POST /orders/{id}/pay", "GET /orders"}


def test_spring_calls(tmp_path: Path) -> None:
    found = calls(scan(tmp_path, SPRING))
    assert ("OrderController.pay", "OrderService.pay") in found
    assert ("OrderService.pay", "OrderService.log") in found
    assert ("OrderService.pay", "MailNotifier.send") in found  # the only implementation


def test_exposed_and_ktor(tmp_path: Path) -> None:
    result = scan(tmp_path, EXPOSED)
    [users] = facts(result, name="app_users", op="maps")
    assert users.target.fields == ["full_name", "email"]
    [city] = facts(result, name="City", op="maps")
    assert city.certainty.value == "inferred"
    assert component_names(result, "endpoint") == {
        "GET /users/{id}", "DELETE /users", "POST /orders",
    }  # fmt: skip
    endpoints = {c.id: c.name for c in result.components}
    by_endpoint = {
        (endpoints[f.component_id], f.target.name, f.operation.value)
        for f in result.facts
        if f.component_id and f.operation.value != "maps"
    }
    assert by_endpoint == {
        ("GET /users/{id}", "app_users", "read"),
        ("DELETE /users", "app_users", "delete"),
        ("POST /orders", "app_users", "write"),
    }
    in_report = {
        (f.target.name, f.operation.value)
        for f in result.facts
        if f.location.symbol == "report"
    }  # fmt: skip
    assert in_report == {("app_users", "read"), ("City", "read"), ("app_users", "write")}
    assert {f.target.name for f in facts(result, op="ddl")} == {"app_users", "City"}
    assert ("module", "orders") in calls(result)  # a function of the same package


def test_broken_and_unrelated_kotlin(tmp_path: Path) -> None:
    result = scan(
        tmp_path,
        {
            "Broken.kt": """
                class Dao(val jdbc: JdbcTemplate) {
                    fun ok() { jdbc.update("DELETE FROM kept WHERE id = 1") }
                }
                fun broken( { ]] }
            """,
            "Plain.kt": """
                class Box { fun get(key: String) = key; fun update(x: String) = x }
                fun main() {
                    val box = Box()
                    box.get("not a key")
                    box.update("Update your profile today")
                    listOf(1, 2).find { it == 1 }
                }
            """,
        },
    )
    assert next(f for f in result.files if f.path == "Broken.kt").status.value == "parse_errors"
    assert summary(result) == {("kept", "table", "delete", "exact")}
