# Runs the migrations of a folder with the real Active Record and records the SQL it sends.
#   gem install activerecord pg mysql2
#   DATABASE_URL=postgresql://... ruby capture_rails.rb rails > rails/postgresql.sql
# Use an empty, disposable database.
require "active_record"

ActiveRecord::Base.establish_connection(ENV.fetch("DATABASE_URL"))
ActiveRecord::Migration.verbose = false
puts "-- Active Record #{ActiveRecord::VERSION::STRING}"
ActiveSupport::Notifications.subscribe("sql.active_record") do |*, payload|
  sql = payload[:sql].strip
  next if payload[:name] == "SCHEMA" || sql =~ /\A(BEGIN|COMMIT|SAVEPOINT|RELEASE|SHOW|SELECT|SET)/
  puts sql.chomp(";") + ";"
end
Dir[File.join(ARGV.fetch(0), "*.rb")].sort.each do |file|
  puts "-- file: #{File.basename(file)}"
  require File.expand_path(file)
  File.basename(file, ".rb").sub(/\A\d+_/, "").camelize.constantize.migrate(:up)
end
