# dbchangelab-analysis

Static analysis of application source code for DBChangeLab: which parts of an application
(endpoints, background jobs, ORM models, data-access functions) touch which database objects
(tables, collections, key patterns), with source-location evidence and an explicit certainty
for every finding.

- Parsers: tree-sitter for Python, JavaScript and TypeScript (error-tolerant), sqlglot for SQL.
- Detectors: one per framework or driver family; see `docs/source-analysis.md` for the
  supported list and what each one does **not** cover.
- No database access and no network access: the package analyses a directory on disk.

```python
from dbchangelab_analysis import scan_directory

result = scan_directory("/path/to/checkout")
for fact in result.facts:
    print(fact.certainty, fact.operation, fact.target.name, fact.location.path, fact.location.line)
```
