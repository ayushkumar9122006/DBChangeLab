using System;
using Microsoft.EntityFrameworkCore.Migrations;
using Npgsql.EntityFrameworkCore.PostgreSQL.Metadata;

#nullable disable

namespace shop.Migrations
{
    /// <inheritdoc />
    public partial class ReshapeOrders : Migration
    {
        /// <inheritdoc />
        protected override void Up(MigrationBuilder migrationBuilder)
        {
            migrationBuilder.DropForeignKey(
                name: "FK_orders_customers_CustomerId",
                schema: "sales",
                table: "orders");

            migrationBuilder.DropTable(
                name: "coupons");

            migrationBuilder.DropPrimaryKey(
                name: "PK_orders",
                schema: "sales",
                table: "orders");

            migrationBuilder.DropIndex(
                name: "orders_by_status",
                schema: "sales",
                table: "orders");

            migrationBuilder.DropColumn(
                name: "CreatedAt",
                table: "customers");

            migrationBuilder.RenameTable(
                name: "orders",
                schema: "sales",
                newName: "purchase_orders",
                newSchema: "sales");

            migrationBuilder.RenameColumn(
                name: "Note",
                schema: "sales",
                table: "purchase_orders",
                newName: "remark");

            migrationBuilder.RenameIndex(
                name: "IX_orders_CustomerId",
                schema: "sales",
                table: "purchase_orders",
                newName: "IX_purchase_orders_CustomerId");

            migrationBuilder.AddColumn<bool>(
                name: "Active",
                table: "customers",
                type: "boolean",
                nullable: false,
                defaultValue: false);

            migrationBuilder.AddColumn<string>(
                name: "Phone",
                table: "customers",
                type: "text",
                nullable: true);

            migrationBuilder.AlterColumn<string>(
                name: "Status",
                schema: "sales",
                table: "purchase_orders",
                type: "character varying(40)",
                maxLength: 40,
                nullable: false,
                defaultValue: "new",
                oldClrType: typeof(string),
                oldType: "character varying(20)",
                oldMaxLength: 20,
                oldNullable: true);

            migrationBuilder.AlterColumn<int>(
                name: "CustomerId",
                schema: "sales",
                table: "purchase_orders",
                type: "integer",
                nullable: false,
                defaultValue: 0,
                oldClrType: typeof(int),
                oldType: "integer",
                oldNullable: true);

            migrationBuilder.AddColumn<DateTime>(
                name: "PlacedAt",
                schema: "sales",
                table: "purchase_orders",
                type: "timestamp with time zone",
                nullable: false,
                defaultValueSql: "now()");

            migrationBuilder.AddColumn<Guid>(
                name: "Token",
                schema: "sales",
                table: "purchase_orders",
                type: "uuid",
                nullable: false,
                defaultValueSql: "gen_random_uuid()");

            migrationBuilder.AddColumn<decimal>(
                name: "Gross",
                schema: "sales",
                table: "purchase_orders",
                type: "numeric",
                nullable: false,
                computedColumnSql: "\"Total\" * 2",
                stored: true);

            migrationBuilder.AddUniqueConstraint(
                name: "AK_purchase_orders_Token",
                schema: "sales",
                table: "purchase_orders",
                column: "Token");

            migrationBuilder.AddPrimaryKey(
                name: "PK_purchase_orders",
                schema: "sales",
                table: "purchase_orders",
                column: "Id");

            migrationBuilder.CreateIndex(
                name: "orders_by_status",
                schema: "sales",
                table: "purchase_orders",
                column: "Status")
                .Annotation("Npgsql:CreatedConcurrently", true);

            migrationBuilder.AddCheckConstraint(
                name: "CK_total",
                schema: "sales",
                table: "purchase_orders",
                sql: "\"Total\" >= 0");

            migrationBuilder.AddForeignKey(
                name: "FK_purchase_orders_customers_CustomerId",
                schema: "sales",
                table: "purchase_orders",
                column: "CustomerId",
                principalTable: "customers",
                principalColumn: "Id",
                onDelete: ReferentialAction.Cascade);
        }

        /// <inheritdoc />
        protected override void Down(MigrationBuilder migrationBuilder)
        {
            migrationBuilder.DropForeignKey(
                name: "FK_purchase_orders_customers_CustomerId",
                schema: "sales",
                table: "purchase_orders");

            migrationBuilder.DropUniqueConstraint(
                name: "AK_purchase_orders_Token",
                schema: "sales",
                table: "purchase_orders");

            migrationBuilder.DropPrimaryKey(
                name: "PK_purchase_orders",
                schema: "sales",
                table: "purchase_orders");

            migrationBuilder.DropIndex(
                name: "orders_by_status",
                schema: "sales",
                table: "purchase_orders");

            migrationBuilder.DropCheckConstraint(
                name: "CK_total",
                schema: "sales",
                table: "purchase_orders");

            migrationBuilder.DropColumn(
                name: "Gross",
                schema: "sales",
                table: "purchase_orders");

            migrationBuilder.DropColumn(
                name: "Active",
                table: "customers");

            migrationBuilder.DropColumn(
                name: "Phone",
                table: "customers");

            migrationBuilder.DropColumn(
                name: "PlacedAt",
                schema: "sales",
                table: "purchase_orders");

            migrationBuilder.DropColumn(
                name: "Token",
                schema: "sales",
                table: "purchase_orders");

            migrationBuilder.RenameTable(
                name: "purchase_orders",
                schema: "sales",
                newName: "orders",
                newSchema: "sales");

            migrationBuilder.RenameColumn(
                name: "remark",
                schema: "sales",
                table: "orders",
                newName: "Note");

            migrationBuilder.RenameIndex(
                name: "IX_purchase_orders_CustomerId",
                schema: "sales",
                table: "orders",
                newName: "IX_orders_CustomerId");

            migrationBuilder.AddColumn<DateTime>(
                name: "CreatedAt",
                table: "customers",
                type: "timestamp with time zone",
                nullable: false,
                defaultValue: new DateTime(1, 1, 1, 0, 0, 0, 0, DateTimeKind.Unspecified));

            migrationBuilder.AlterColumn<string>(
                name: "Status",
                schema: "sales",
                table: "orders",
                type: "character varying(20)",
                maxLength: 20,
                nullable: true,
                oldClrType: typeof(string),
                oldType: "character varying(40)",
                oldMaxLength: 40,
                oldDefaultValue: "new");

            migrationBuilder.AlterColumn<int>(
                name: "CustomerId",
                schema: "sales",
                table: "orders",
                type: "integer",
                nullable: true,
                oldClrType: typeof(int),
                oldType: "integer");

            migrationBuilder.AddPrimaryKey(
                name: "PK_orders",
                schema: "sales",
                table: "orders",
                column: "Id");

            migrationBuilder.CreateTable(
                name: "coupons",
                columns: table => new
                {
                    Id = table.Column<int>(type: "integer", nullable: false)
                        .Annotation("Npgsql:ValueGenerationStrategy", NpgsqlValueGenerationStrategy.IdentityByDefaultColumn),
                    Code = table.Column<string>(type: "text", nullable: false)
                },
                constraints: table =>
                {
                    table.PrimaryKey("PK_coupons", x => x.Id);
                });

            migrationBuilder.InsertData(
                table: "coupons",
                columns: new[] { "Id", "Code" },
                values: new object[] { 1, "A" });

            migrationBuilder.CreateIndex(
                name: "orders_by_status",
                schema: "sales",
                table: "orders",
                columns: new[] { "Status", "Total" });

            migrationBuilder.AddForeignKey(
                name: "FK_orders_customers_CustomerId",
                schema: "sales",
                table: "orders",
                column: "CustomerId",
                principalTable: "customers",
                principalColumn: "Id");
        }
    }
}
