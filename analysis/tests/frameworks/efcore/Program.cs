using Microsoft.EntityFrameworkCore;
Console.WriteLine("shop");

public class Shop : DbContext
{
    protected override void OnConfiguring(DbContextOptionsBuilder o) => o.UseNpgsql("Host=localhost");
    protected override void OnModelCreating(ModelBuilder b)
    {
        b.HasPostgresExtension("citext");
        b.Entity<Customer>(e =>
        {
            e.ToTable("customers");
            e.HasIndex(x => x.Email).IsUnique();
        });
#if STEP2
        b.Entity<Order>(e =>
        {
            e.ToTable("purchase_orders", "sales");
            e.Property(x => x.Status).HasMaxLength(40).HasDefaultValue("new");
            e.Property(x => x.PlacedAt).HasDefaultValueSql("now()");
            e.Property(x => x.Token).HasDefaultValueSql("gen_random_uuid()");
            e.Property(x => x.Remark).HasColumnName("remark");
            e.Property(x => x.Gross).HasComputedColumnSql("\"Total\" * 2", stored: true);
            e.HasIndex(x => x.Status).HasDatabaseName("orders_by_status").IsCreatedConcurrently();
            e.ToTable(t => t.HasCheckConstraint("CK_total", "\"Total\" >= 0"));
            e.HasAlternateKey(x => x.Token);
        });
#else
        b.Entity<Order>(e =>
        {
            e.ToTable("orders", "sales");
            e.Property(x => x.Status).HasMaxLength(20);
            e.HasIndex(x => new { x.Status, x.Total }).HasDatabaseName("orders_by_status");
        });
        b.Entity<Coupon>(e =>
        {
            e.ToTable("coupons");
            e.HasData(new Coupon { Id = 1, Code = "A" });
        });
#endif
    }
}
public class Customer
{
    public int Id { get; set; }
    public required string Email { get; set; }
#if STEP2
    public bool Active { get; set; }
    public string? Phone { get; set; }
#else
    public DateTime CreatedAt { get; set; }
#endif
}
public class Order
{
    public long Id { get; set; }
    public decimal Total { get; set; }
    public Customer? Customer { get; set; }
#if STEP2
    public int CustomerId { get; set; }
    public required string Status { get; set; }
    public DateTime PlacedAt { get; set; }
    public Guid Token { get; set; }
    public string? Remark { get; set; }
    public decimal Gross { get; set; }
#else
    public int? CustomerId { get; set; }
    public string? Status { get; set; }
    public string? Note { get; set; }
#endif
}
#if !STEP2
public class Coupon
{
    public int Id { get; set; }
    public required string Code { get; set; }
}
#endif
