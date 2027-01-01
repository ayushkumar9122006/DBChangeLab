// Runs the migrations of a folder with the real framework and prints the SQL it sends.
//   npm i knex@3 sequelize@6 typeorm@0.3 typescript@5 pg mysql2
//   DATABASE_URL=postgresql://... node capture_js.cjs knex > knex/postgresql.sql
// MySQL 8: sign in once with the mysql client over TCP first, so that the server knows the password.
// Use an empty, disposable database. NODE_PATH may point at the installed packages.
const fs = require("fs"), path = require("path"), ts = require("typescript");
const url = process.env.DATABASE_URL, folder = path.resolve(process.argv[2]);
const tool = path.basename(folder).split("-")[0], mysql = url.startsWith("mysql");
require.extensions[".ts"] = (module, file) =>
  module._compile(ts.transpileModule(fs.readFileSync(file, "utf8"), {
    compilerOptions: { module: "commonjs", target: "es2022", esModuleInterop: true } }).outputText, file);
const SKIP = /^(BEGIN|START TRANSACTION|COMMIT|ROLLBACK|SELECT|SHOW|SET)\b/i;
let on = false;
const print = (sql) => {
  sql = sql.replace(/^Executing \([^)]*\): /, "").trim();
  if (on && sql && !SKIP.test(sql)) console.log(sql.replace(/;$/, "") + ";");
};
const files = fs.readdirSync(folder).filter((f) => /\.(js|ts)$/.test(f)).sort();
async function each(run) {
  for (const file of files) {
    console.log(`-- file: ${file}`);
    on = true;
    await run(require(path.join(folder, file)), file);
    on = false;
  }
}
const version = (name) => console.log(`-- ${name} ${JSON.parse(fs.readFileSync(
  require.resolve(name).replace(/(node_modules.[^/\\]+).*/, "$1/package.json"))).version}`);
const runners = {
  async knex() {
    version("knex");
    const db = require("knex")({ client: mysql ? "mysql2" : "pg", connection: url });
    db.on("query", (q) => print(q.sql));
    await each((m) => (m.config?.transaction === false ? m.up(db) : db.transaction((t) => m.up(t))));
    await db.destroy();
  },
  async sequelize() {
    version("sequelize");
    const { Sequelize } = require("sequelize");
    const db = new Sequelize(url, { logging: print });
    await each((m) => m.up(db.getQueryInterface(), Sequelize));
    await db.close();
  },
  async typeorm() {
    version("typeorm");
    const { DataSource } = require("typeorm");
    const db = new DataSource({ type: mysql ? "mysql" : "postgres", url, logging: ["query"],
      logger: { logQuery: print, logQueryError() {}, logQuerySlow() {}, logSchemaBuild() {}, logMigration() {}, log() {} } });
    await db.initialize();
    await each(async (m) => {
      const runner = db.createQueryRunner();
      await new (Object.values(m).find((c) => typeof c === "function"))().up(runner);
      await runner.release();
    });
    await db.destroy();
  },
};
runners[tool]().catch((e) => { console.error(e); process.exit(1); });
