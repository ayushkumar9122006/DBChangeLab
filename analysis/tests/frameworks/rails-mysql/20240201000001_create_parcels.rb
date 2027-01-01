class CreateParcels < ActiveRecord::Migration[7.0]
  def change
    create_table :parcels do |t|
      t.string :label
      t.references :depot
    end

    add_column :parcels, :name, :string, null: false, default: ""
    add_column :parcels, :body, :text
    add_column :parcels, :small, :integer, limit: 2
    add_column :parcels, :tiny, :integer, limit: 1
    add_column :parcels, :big, :bigint, unsigned: true
    add_column :parcels, :price, :decimal, precision: 8, scale: 3
    add_column :parcels, :plain, :decimal
    add_column :parcels, :weight, :float
    add_column :parcels, :sent_at, :datetime
    add_column :parcels, :day, :date
    add_column :parcels, :raw, :binary
    add_column :parcels, :extra, :json
    add_column :parcels, :open, :boolean, default: true
    add_index :parcels, :name, algorithm: :inplace
    rename_index :parcels, "index_parcels_on_name", "parcels_by_name"
    remove_index :parcels, name: "parcels_by_name"
    remove_column :parcels, :raw
  end
end
