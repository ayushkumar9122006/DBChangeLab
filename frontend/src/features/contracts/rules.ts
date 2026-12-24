import type { ContractIn } from "./hooks";

export type Rule = ContractIn["rule"];
export type RuleType = Rule["type"];

export const RULE_LABELS: Record<RuleType, string> = {
  not_null: "Required (not null)",
  unique: "Unique",
  range: "Within a range",
  allowed_values: "One of allowed values",
  required_when: "Required when a condition holds",
  reference: "References an existing row",
  compare: "Invariant between two columns",
  metric: "Measure (compare before and after)",
};

export type Fields = Record<string, string>;

const list = (text = "") => text.split(",").map((s) => s.trim()).filter(Boolean);

function value(text = ""): string | number | boolean {
  const t = text.trim();
  if (/^-?\d+(\.\d+)?$/.test(t)) return Number(t);
  if (t === "true" || t === "false") return t === "true";
  return t;
}

/** The rule described by the form fields. The API validates it. */
export function buildRule(type: RuleType, f: Fields): Rule {
  const column = f.column?.trim() ?? "";
  switch (type) {
    case "not_null":
    case "unique":
      return { type, columns: list(f.columns) };
    case "range":
      return {
        type,
        column,
        minimum: f.minimum?.trim() ? (value(f.minimum) as number | string) : null,
        maximum: f.maximum?.trim() ? (value(f.maximum) as number | string) : null,
      };
    case "allowed_values":
      return { type, column, values: list(f.values).map(value) };
    case "required_when":
      return {
        type,
        columns: list(f.columns),
        when: { column, op: "eq", value: value(f.equals) },
      };
    case "reference":
      return { type, columns: list(f.columns), ref_table: f.refTable?.trim() ?? "", ref_columns: list(f.refColumns) };
    case "compare":
      return { type, column, op: (f.op || "ge") as "ge", other: f.other?.trim() ?? "" };
    case "metric":
      return { type, measure: (f.measure || "count") as "count", column: column || null };
  }
}

/** The inputs each rule type asks for: [field, label]. */
export const INPUTS: Record<RuleType, [string, string][]> = {
  not_null: [["columns", "Columns (comma separated)"]],
  unique: [["columns", "Columns (comma separated)"]],
  range: [["column", "Column"], ["minimum", "Minimum"], ["maximum", "Maximum"]],
  allowed_values: [["column", "Column"], ["values", "Allowed values (comma separated)"]],
  required_when: [["column", "When column"], ["equals", "equals"], ["columns", "these are required"]],
  reference: [["columns", "Columns"], ["refTable", "Referenced table"], ["refColumns", "Referenced columns"]],
  compare: [["column", "Column"], ["op", "Operator (eq ne lt le gt ge)"], ["other", "Other column"]],
  metric: [["measure", "Measure (count, count_distinct, sum, min, max)"], ["column", "Column"]],
};
