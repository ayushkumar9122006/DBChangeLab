class IndexCustomers < ActiveRecord::Migration[7.1]
  disable_ddl_transaction!

  def change
    add_index :customers, :login, algorithm: :concurrently, if_not_exists: true
    remove_index :customers, column: :phone, name: "customers_by_phone", algorithm: :concurrently
  end
end
