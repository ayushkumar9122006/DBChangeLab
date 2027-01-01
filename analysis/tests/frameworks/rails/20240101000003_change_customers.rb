class ChangeCustomers < ActiveRecord::Migration[7.1]
  def change
    change_table :customers do |t|
      t.string :phone
      t.integer :visits, null: false, default: 0
      t.references :manager, type: :uuid
      t.rename :email, :login
      t.index :phone
      t.change_default :phone, from: nil, to: ""
      t.change_null :phone, false
      t.remove :visits, type: :integer
    end
    add_foreign_key :customers, :customers, column: :manager_id, validate: false
    validate_foreign_key :customers, name: "fk_rails_7987ce3a5e"
    remove_foreign_key :orders, :customers
    remove_foreign_key :orders, column: :agent_id, to_table: :customers
    add_check_constraint :orders, "total >= 0", name: "total_not_negative"
    reversible do |dir|
      dir.up { execute "DELETE FROM customers WHERE login = ''" }
      dir.down { execute "TRUNCATE customers" }
    end
    up_only { change_column_default :orders, :total, nil }
    rename_table :country_codes, :countries
    drop_join_table :products, :categories
    remove_reference :orders, :owner, polymorphic: true, index: false
    remove_timestamps :orders
    remove_check_constraint :orders, name: "total_not_negative"
    rename_index :customers, "index_customers_on_phone", "customers_by_phone"
    drop_table :countries, if_exists: true
  end
end
