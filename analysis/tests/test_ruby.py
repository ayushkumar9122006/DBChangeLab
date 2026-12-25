"""Ruby: a Rails application, Sinatra with pg, Sequel, Mongo, Redis and Sidekiq."""

from pathlib import Path

from .helpers import calls, component_names, facts, scan, summary

RAILS = {
    "Gemfile": """
        source "https://rubygems.org"
        gem "rails", "~> 7.1"
        gem 'pg'
        # gem "mysql2"
        gem "puma"
    """,
    "app/models/application_record.rb": """
        class ApplicationRecord < ActiveRecord::Base
          self.abstract_class = true
        end
    """,
    "app/models/order.rb": """
        class Order < ApplicationRecord
          belongs_to :customer
          has_many :lines
          scope :open, -> { where(status: "open") }

          def self.purge
            where(status: "old").delete_all
          end

          def pay!
            update!(status: "paid")
            notify
          end

          def notify
            Mailer.deliver(self)
          end
        end
    """,
    "app/models/person.rb": """
        class Person < ApplicationRecord
        end
        class Employee < Person
        end
    """,
    "app/models/crm/account.rb": """
        module Crm
          class Account < ApplicationRecord
            self.table_name = "crm.accounts"
          end
        end
    """,
    "app/models/event.rb": """
        class Event
          include Mongoid::Document
          field :kind, type: String
          store_in collection: "audit_events"
        end
    """,
    "app/controllers/api/orders_controller.rb": """
        module Api
          class OrdersController < ApplicationController
            def index
              render json: Order.open.order(:id).limit(5)
            end

            def show
              @order = Order.find(params[:id])
              @order.touch
            end

            def pay
              order = Order.find(params[:id])
              order.lines.destroy_all
              order.pay!
              Event.create(kind: "paid")
              ReportJob.perform_later(order.id)
              Crm::Account.find(1).destroy
              Stats.new(order).refresh
            end
          end
        end
    """,
    "app/controllers/health_controller.rb": """
        class HealthController < ApplicationController
          def show
            ActiveRecord::Base.connection.select_value("SELECT count(*) FROM heartbeats")
          end
        end
    """,
    "app/services/stats.rb": """
        class Stats
          def initialize(order); end

          def refresh
            sql = <<~SQL
              INSERT INTO daily_stats (day, total)
              SELECT day, sum(total) FROM orders WHERE id = #{@id} GROUP BY day
            SQL
            ActiveRecord::Base.connection.execute(sql)
            $redis.del("stats:#{@id}")
          end
        end
    """,
    "app/jobs/report_job.rb": """
        class ReportJob < ApplicationJob
          def perform(id)
            Person.where(id: id).update_all(reported: true)
          end
        end
    """,
    "config/routes.rb": """
        Rails.application.routes.draw do
          root "health#show"
          namespace :api do
            resources :orders, only: %i[index show] do
              post :pay, on: :member
              collection do
                get :search
              end
              resources :lines, only: [:create]
            end
          end
          resource :profile, except: [:destroy, :new, :edit, :create]
          get "/health", to: "health#show"
          get "/up" => "health#show"
          draw(:admin)
        end
    """,
    "config/routes/admin.rb": """
        namespace :admin do
          get :stats, to: "stats#index"
        end
    """,
    "db/migrate/20240101000000_create_orders.rb": """
        class CreateOrders < ActiveRecord::Migration[7.1]
          def change
            create_table :orders do |t|
              t.string :status, null: false
              t.references :customer
              t.index :status
            end
            add_column :people, :email, :string
            execute "UPDATE people SET email = ''"
          end
        end
    """,
    "db/schema.rb": """
        ActiveRecord::Schema[7.1].define(version: 1) do
          create_table "ghosts" do |t|
            t.string "name"
          end
        end
    """,
}


def test_models(tmp_path: Path) -> None:
    result = scan(tmp_path, RAILS)
    assert {f.status.value for f in result.files} == {"analyzed"}
    maps = {(f.target.name, f.certainty.value) for f in facts(result, op="maps")}
    assert maps == {
        ("orders", "inferred"), ("people", "inferred"), ("crm.accounts", "exact"),
        ("audit_events", "exact"),
    }  # fmt: skip
    assert component_names(result, "orm_model") == {
        "Order", "Person", "Employee", "Crm.Account", "Event",
    }  # fmt: skip
    [event] = facts(result, name="audit_events", op="maps")
    assert event.target.kind.value == "collection"
    assert event.target.fields == ["kind"]


def _uses(result, symbol: str) -> set[tuple[str, str]]:  # type: ignore[no-untyped-def]
    return {(f.target.name, f.operation.value) for f in result.facts if f.location.symbol == symbol}


def test_queries(tmp_path: Path) -> None:
    result = scan(tmp_path, RAILS)
    assert _uses(result, "Api.OrdersController.index") == {("orders", "read")}
    assert _uses(result, "Api.OrdersController.show") == {("orders", "read"), ("orders", "write")}
    assert _uses(result, "Api.OrdersController.pay") == {
        ("orders", "read"),  # destroying the lines does not delete the order
        ("audit_events", "write"), ("crm.accounts", "delete"),
    }  # fmt: skip
    assert _uses(result, "Order.purge") == {("orders", "delete")}
    assert _uses(result, "Order.pay!") == {("orders", "write")}
    assert _uses(result, "HealthController.show") == {("heartbeats", "read")}
    assert _uses(result, "Stats.refresh") == {
        ("daily_stats", "write"), ("orders", "read"), ("stats:*", "delete"),
    }  # fmt: skip
    assert _uses(result, "ReportJob.perform") == {("people", "write")}
    [create] = facts(result, name="orders", op="ddl")
    assert create.target.fields == ["status", "customer"]
    assert not facts(result, name="ghosts")
    assert facts(result, name="people", op="write", certainty="exact")
    assert {d.name for d in result.dependencies if d.source == "manifest"} == {"rails", "pg"}


def test_routes_and_calls(tmp_path: Path) -> None:
    result = scan(tmp_path, RAILS)
    assert component_names(result, "endpoint") == {
        "GET /", "GET /api/orders", "GET /api/orders/:id", "POST /api/orders/:id/pay",
        "GET /api/orders/search", "POST /api/orders/:order_id/lines", "GET /profile",
        "PATCH /profile", "GET /health", "GET /up", "GET /admin/stats",
    }  # fmt: skip
    found = calls(result)
    assert ("GET /api/orders", "Api.OrdersController.index") in found
    assert ("GET /api/orders/:id", "Api.OrdersController.show") in found
    assert ("POST /api/orders/:id/pay", "Api.OrdersController.pay") in found
    assert ("GET /up", "HealthController.show") in found
    assert ("Api.OrdersController.pay", "Order.pay!") in found
    assert ("Api.OrdersController.pay", "Stats.refresh") in found
    assert ("Api.OrdersController.pay", "ReportJob") in found
    assert ("Order.pay!", "Order.notify") in found
    assert component_names(result, "job") == {"ReportJob"}
    assert component_names(result, "migration") == {"20240101000000_create_orders.rb"}


def test_without_rails(tmp_path: Path) -> None:
    result = scan(
        tmp_path,
        {
            "app.rb": """
                require "sinatra"
                require "pg"
                require "mongo"
                require "redis"

                DB_CONN = PG.connect(dbname: "x")
                client = Mongo::Client.new("mongodb://localhost")
                cache = Redis.new

                get "/items/:id" do
                  DB_CONN.exec_params("SELECT * FROM items WHERE id = $1", [params[:id]])
                  client[:views].insert_one(id: 1)
                  cache.get("item:1")
                end
            """,
            "worker.rb": """
                require "sidekiq"
                class Purge
                  include Sidekiq::Job
                  def perform
                    DB[:sessions].where(old: true).delete
                    Sidekiq.redis { |c| c.del("lock") }
                  end
                end
                class Item < Sequel::Model(:catalog_items)
                end
                Item.where(id: 1).update(name: "x")
                Purge.perform_async
                class Sweep < Purge
                  def perform = DB[:carts].delete
                end
                class Walk
                  include Sidekiq::IterableJob
                  def each_iteration(row) = DB[:steps].insert(row)
                end
                def start = Walk.perform_async
            """,
        },
    )
    endpoint = next(c for c in result.components if c.name == "GET /items/:id")
    held = {
        (f.target.name, f.operation.value) for f in result.facts if f.component_id == endpoint.id
    }
    assert held == {("items", "read"), ("views", "write"), ("item:*", "read")}
    assert _uses(result, "Purge.perform") == {("sessions", "delete"), ("lock", "delete")}
    assert facts(result, name="catalog_items", op="write")
    assert component_names(result, "job") == {"Purge", "Sweep", "Walk"}
    assert ("start", "Walk") in calls(result)


def test_broken_and_unrelated_ruby(tmp_path: Path) -> None:
    result = scan(
        tmp_path,
        {
            "broken.rb": """
                def ok(c)
                  c.execute("DELETE FROM kept WHERE id = 1")
                end
                class ((( end
            """,
            "plain.rb": """
                class Basket
                  def total
                    items.where(1).delete
                    List.find(2).destroy
                    params[:a].find { |x| x }
                    query("Select an item to continue")
                    get("/x") { 1 }
                  end
                end
            """,
        },
    )
    assert next(f for f in result.files if f.path == "broken.rb").status.value == "parse_errors"
    assert summary(result) == {("kept", "table", "delete", "exact")}


def test_models_of_the_same_name(tmp_path: Path) -> None:
    result = scan(
        tmp_path,
        {
            "event.rb": "class Event < ActiveRecord::Base\nend\n",
            "chat/event.rb": """
                module Chat
                  class Event < ActiveRecord::Base
                    self.table_name = "chat_events"
                  end
                end
            """,
            "use.rb": """
                module Chat
                  class Use
                    def inside = Event.count
                  end
                end
            """,
            "top.rb": """
                def outside
                  Event.count
                  Chat::Event.delete_all
                end
            """,
        },
    )
    assert _uses(result, "Chat.Use.inside") == {("chat_events", "read")}
    assert _uses(result, "outside") == {("events", "read"), ("chat_events", "delete")}
