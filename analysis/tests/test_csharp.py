"""C#: ASP.NET Core with Entity Framework Core, Dapper, ADO.NET, MongoDB, Redis and jobs."""

from pathlib import Path

from .helpers import calls, component_names, facts, scan, summary

APP = {
    "Shop.csproj": """
        <Project Sdk="Microsoft.NET.Sdk.Web"><ItemGroup>
          <PackageReference Include="Npgsql.EntityFrameworkCore.PostgreSQL" Version="9.0.1" />
          <PackageReference Include="Dapper" />
          <PackageReference Include="Serilog" Version="4.0.0" />
        </ItemGroup></Project>
    """,
    "Models/Order.cs": """
        using System.ComponentModel.DataAnnotations.Schema;
        namespace Shop.Models;

        public class Order
        {
            public int Id { get; set; }
            [Column("state")] public string Status { get; set; } = "";
            public DateTime? PaidAt { get; init; }
            public Customer Customer { get; set; }
            public List<Line> Lines { get; set; }
            public string Label => "x";
        }

        [Table("customers", Schema = "crm")]
        public class Customer
        {
            public int Id { get; set; }
            public string Email { get; set; }
        }

        public class Payment
        {
            public int PaymentId { get; set; }
        }
    """,
    "Data/ShopContext.cs": """
        using Microsoft.EntityFrameworkCore;
        using Shop.Models;
        namespace Shop.Data;

        public class ShopContext : DbContext
        {
            public DbSet<Order> Orders { get; set; }
            public DbSet<Customer> Customers => Set<Customer>();
            public DbSet<Payment> Payments { get; set; }

            protected override void OnModelCreating(ModelBuilder modelBuilder)
            {
                modelBuilder.Entity<Payment>().ToTable(nameof(Payment), "billing");
            }
        }
    """,
    "Services/OrderService.cs": '''
        using Dapper;
        using Microsoft.EntityFrameworkCore;
        using Shop.Data;
        using Shop.Models;
        using StackExchange.Redis;
        namespace Shop.Services;

        public interface IOrderService { Task Pay(int id); }

        public class OrderService : IOrderService
        {
            private readonly ShopContext _db;
            private readonly IDbConnection _connection;
            private readonly IDatabase _redis;
            private const string Totals = @"SELECT total FROM invoices WHERE id = @id";

            public OrderService(ShopContext db, IDbConnection connection, IDatabase redis)
            {
                _db = db;
            }

            public async Task Pay(int id)
            {
                var order = await _db.Orders.Include(o => o.Lines).FirstAsync(o => o.Id == id);
                _db.Remove(order);
                _db.Customers.Add(new Customer());
                await _db.Payments.Where(p => p.PaymentId == id).ExecuteDeleteAsync();
                await _connection.QueryAsync<decimal>(Totals, new { id });
                await _connection.ExecuteAsync($"UPDATE ledger SET amount = {id}");
                await _db.Database.ExecuteSqlInterpolatedAsync($"DELETE FROM drafts WHERE id = {id}");
                await _redis.StringSetAsync($"order:{id}", "paid");
                await _redis.KeyDeleteAsync("orders:all");
                Audit();
            }

            private void Audit()
            {
                using var command = new NpgsqlCommand("INSERT INTO audit (what) VALUES ('x')", null);
                command.CommandText = """SELECT 1 FROM audit_log""";
            }
        }
    ''',
    "Controllers/OrdersController.cs": """
        using Microsoft.AspNetCore.Mvc;
        using Shop.Services;
        namespace Shop.Controllers;

        [ApiController]
        [Route("api/[controller]")]
        public class OrdersController(IOrderService orders) : ControllerBase
        {
            [HttpPost("{id}/pay")]
            public Task Pay(int id) => orders.Pay(id);

            [HttpGet]
            public string List() => "ok";
        }
    """,
    "Program.cs": """
        using MongoDB.Driver;
        using Shop.Data;
        using Hangfire;

        var app = WebApplication.Create(args);
        var events = new MongoClient("mongodb://localhost").GetDatabase("shop").GetCollection<Event>("events");
        var v1 = app.MapGroup("/v1");
        v1.MapGet("/orders/{id}", async (int id, ShopContext db) =>
            await db.Orders.FindAsync(id));
        app.MapPost("/events", (Event e) => events.InsertOneAsync(e));
        RecurringJob.AddOrUpdate<Cleaner>("clean", c => c.Run(), "0 3 * * *");
        app.Run();
    """,
    "Jobs/Cleaner.cs": """
        using Microsoft.Extensions.Hosting;
        namespace Shop.Jobs;

        public class Cleaner : BackgroundService
        {
            private readonly IMongoCollection<Event> _events;

            public Cleaner(IMongoDatabase database)
            {
                _events = database.GetCollection<Event>("events");
            }

            protected override async Task ExecuteAsync(CancellationToken token)
            {
                await _events.DeleteManyAsync(x => true);
            }

            public void Run() { }
        }
    """,
    "Migrations/20240101_Init.Designer.cs": 'class Init { void X() { ToTable("no"); } }',
    "Migrations/20240101_Init.cs": """
        using Microsoft.EntityFrameworkCore.Migrations;
        namespace Shop.Migrations
        {
            public partial class Init : Migration
            {
                protected override void Up(MigrationBuilder migrationBuilder)
                {
                    migrationBuilder.CreateTable(name: "Orders", columns: table => new { });
                    migrationBuilder.AddColumn<string>(name: "note", schema: "crm", table: "customers");
                    migrationBuilder.Sql("UPDATE legacy SET done = true");
                }
            }
        }
    """,
}


def test_entity_framework(tmp_path: Path) -> None:
    result = scan(tmp_path, APP)
    assert {f.path for f in result.files if f.status.value != "analyzed"} == {
        "Migrations/20240101_Init.Designer.cs"  # generated
    }
    maps = {(f.target.name, f.certainty.value): f.target.fields for f in facts(result, op="maps")}
    assert maps == {
        ("Orders", "inferred"): ["Id", "state", "PaidAt"],
        ("crm.customers", "exact"): ["Id", "Email"],  # not also "Customers"
        ("billing.Payment", "exact"): ["PaymentId"],
    }
    assert component_names(result, "orm_model") == {"Order", "Customer", "Payment"}
    in_pay = {
        (f.target.name, f.operation.value)
        for f in result.facts
        if f.location.symbol == "OrderService.Pay"
    }  # fmt: skip
    assert in_pay == {
        ("Orders", "read"), ("Orders", "delete"), ("crm.customers", "write"),
        ("billing.Payment", "delete"), ("invoices", "read"), ("ledger", "write"),
        ("drafts", "delete"), ("order:*", "write"), ("orders:all", "delete"),
    }  # fmt: skip


def test_sql_mongo_and_migrations(tmp_path: Path) -> None:
    result = scan(tmp_path, APP)
    found = summary(result)
    assert ("audit", "table", "write", "exact") in found
    assert ("audit_log", "table", "read", "exact") in found
    assert ("events", "collection", "write", "exact") in found
    assert ("events", "collection", "delete", "exact") in found
    ddl = {f.target.name for f in facts(result, op="ddl")}
    assert ddl == {"Orders", "crm.customers"}
    assert ("legacy", "table", "write", "exact") in found
    assert component_names(result, "migration") == {"Init"}
    packages = {(d.name, d.version) for d in result.dependencies if d.source == "manifest"}
    assert ("Npgsql.EntityFrameworkCore.PostgreSQL", "9.0.1") in packages
    assert not any(name == "Serilog" for name, _ in packages)


def test_endpoints_jobs_and_calls(tmp_path: Path) -> None:
    result = scan(tmp_path, APP)
    assert component_names(result, "endpoint") == {
        "POST /api/Orders/{id}/pay", "GET /api/Orders", "GET /v1/orders/{id}", "POST /events",
    }  # fmt: skip
    assert component_names(result, "job") == {"Cleaner", "clean"}
    minimal = next(c for c in result.components if c.name == "GET /v1/orders/{id}")
    assert [f.target.name for f in result.facts if f.component_id == minimal.id] == ["Orders"]
    found = calls(result)
    assert ("OrdersController.Pay", "OrderService.Pay") in found  # through the interface
    assert ("OrderService.Pay", "OrderService.Audit") in found
    assert ("clean", "Cleaner.Run") in found


def test_broken_and_unrelated_csharp(tmp_path: Path) -> None:
    result = scan(
        tmp_path,
        {
            "Broken.cs": """
                class Dao {
                    void Ok(SqlConnection c) { c.Execute("DELETE FROM kept WHERE id = 1"); }
                    void Broken( { ]] }
                }
            """,
            "Plain.cs": """
                using StackExchange.Redis;
                class Cart {
                    private List<int> Orders = new();
                    public int Id { get; set; }
                    void Go() {
                        this.Orders.Add(1);
                        Orders.Remove(1);
                        Query("Select an item to continue");
                        var box = new Dictionary<string, string>();
                        box.Add("a", "b");
                        app.SetDefaultCulture(options);
                    }
                }
            """,
        },
    )
    assert next(f for f in result.files if f.path == "Broken.cs").status.value == "parse_errors"
    assert summary(result) == {("kept", "table", "delete", "exact")}
