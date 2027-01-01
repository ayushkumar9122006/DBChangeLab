class ChangeOrders < ActiveRecord::Migration[7.1]
  OLD_INDEX = "orders_by_status"

  def up
    add_column :orders, :currency, :string, limit: 3, null: false, default: "EUR"
    add_column :orders, :weight, :float
    add_column :orders, :placed_at, :datetime
    add_column :orders, :flags, :integer, limit: 8, default: 0
    add_column :orders, :token, :uuid, default: -> { "gen_random_uuid()" }
    add_column :orders, "tags", :string, array: true
    add_column :orders, :paid, :boolean, default: false, null: false
    add_reference :orders, :coupon, index: false
    add_reference :orders, :agent, foreign_key: { to_table: :customers }, type: :uuid
    add_reference :orders, :owner, polymorphic: true, null: false, default: 1
    rename_column :orders, :note, :remark
    change_column :orders, :status, :string, limit: 40, null: false, default: "new"
    change_column :orders, :flags, :text, using: "flags::text"
    change_column_null :orders, :weight, false, 0
    change_column_null :orders, :currency, true
    change_column_default :orders, :currency, from: "EUR", to: nil
    change_column_default :orders, :remark, "none"
    remove_index :orders, name: OLD_INDEX
    remove_index :orders, :total
    add_index :orders, %i[status total], unique: true
    add_index :orders, "lower(remark)", name: "orders_by_remark"
    remove_column :orders, :placed_at
    remove_columns :orders, :paid, :tags, type: :string
    execute <<~SQL
      UPDATE orders SET remark = '' WHERE remark IS NULL;
    SQL
  end

  def down
    drop_table :orders
  end
end
