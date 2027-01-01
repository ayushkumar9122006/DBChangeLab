#!/bin/sh
# Lets the real "dotnet ef" (9.0) write the migrations of efcore/Program.cs and their SQL.
# Needs the .NET 9 SDK and "dotnet tool install -g dotnet-ef --version 9.0.4"; no database.
#   sh capture_efcore.sh
set -e
cd "$(dirname "$0")/efcore"
rm -f [0-9]*_*.cs
work=$(mktemp -d)
cp shop.csproj Program.cs "$work"
out=$PWD/postgresql.sql
cd "$work"
dotnet ef migrations add InitialCreate
export Step=STEP2 # the second version of the model
dotnet ef migrations add ReshapeOrders
echo "-- Entity Framework Core 9.0.4, Npgsql 9.0.4" > "$out"
from=0
for name in InitialCreate ReshapeOrders; do
  file=$(basename Migrations/*"_$name.cs")
  tr -d '\357\273\277' < "Migrations/$file" > "$(dirname "$out")/$file"
  dotnet ef migrations script $from $name -o step.sql
  { echo "-- file: $file"; tr -d '\357\273\277' < step.sql; } >> "$out"
  from=$name
done
