class CreateOrders < ActiveRecord::Migration[7.1]
  def change
    enable_extension "pgcrypto"

    create_table :customers, id: :uuid do |t|
      t.string :email, null: false, index: { unique: true }
      t.timestamps
    end

    create_table :orders do |t|
      t.references :customer, null: false, foreign_key: true, type: :uuid
      t.belongs_to :subject, polymorphic: true
      t.decimal :total, precision: 12, scale: 2, null: false, default: 0
      t.string :status, limit: 20
      t.column :note, :text
      t.timestamps
      t.index [:status, :total], name: "orders_by_status"
      t.index :total
    end

    create_table :country_codes, id: false, primary_key: :code do |t|
      t.string :code
    end

    create_join_table :products, :categories
  end
end
