import type { UseFormReturn } from "react-hook-form";
import { Field, Input, Textarea } from "../../components/ui";
import type { FormField, FormValues } from "./schemaForm";

const selectClass =
  "w-full rounded-md border border-slate-700 bg-slate-900 px-3 py-2 text-sm text-slate-100 focus:border-sky-500 focus:outline-none";

export function SchemaFields({
  groups,
  form,
  storedSecrets = [],
}: {
  groups: [string, FormField[]][];
  form: UseFormReturn<FormValues>;
  /** Secret fields that already have a stored value (edit mode). */
  storedSecrets?: string[];
}) {
  const errors = form.formState.errors;
  return (
    <>
      {groups.map(([group, fields]) => (
        <fieldset key={group} className="space-y-4">
          <legend className="mb-2 text-xs font-semibold uppercase tracking-wide text-slate-500">
            {group}
          </legend>
          {fields.map((f) => {
            const id = `cfg-${f.name}`;
            const stored = f.secret && storedSecrets.includes(f.name);
            const error = errors[f.name]?.message as string | undefined;
            const hint = stored
              ? "A value is stored and never shown. Leave blank to keep it."
              : f.description;
            const rules = {
              required:
                f.required && !(f.secret && stored) && f.kind !== "boolean"
                  ? `${f.title} is required.`
                  : false,
              ...(f.min !== undefined ? { min: { value: f.min, message: `Minimum ${f.min}.` } } : {}),
              ...(f.max !== undefined ? { max: { value: f.max, message: `Maximum ${f.max}.` } } : {}),
              ...(f.maxLength !== undefined
                ? { maxLength: { value: f.maxLength, message: `At most ${f.maxLength} characters.` } }
                : {}),
            };
            if (f.kind === "boolean") {
              return (
                <label key={f.name} className="flex items-center gap-2 text-sm text-slate-300">
                  <input id={id} type="checkbox" {...form.register(f.name)} />
                  {f.title}
                </label>
              );
            }
            return (
              <Field key={f.name} label={f.title} htmlFor={id} error={error} hint={hint}>
                {f.kind === "enum" ? (
                  <select id={id} className={selectClass} {...form.register(f.name, rules)}>
                    {f.nullable ? <option value="">—</option> : null}
                    {f.options?.map((o) => (
                      <option key={o} value={o}>
                        {o}
                      </option>
                    ))}
                  </select>
                ) : f.kind === "textarea" ? (
                  <Textarea
                    id={id}
                    rows={4}
                    spellCheck={false}
                    autoComplete="off"
                    placeholder={stored ? "••••••••  (stored)" : undefined}
                    {...form.register(f.name, rules)}
                  />
                ) : (
                  <Input
                    id={id}
                    type={f.kind === "password" ? "password" : f.kind === "integer" ? "number" : "text"}
                    autoComplete={f.kind === "password" ? "new-password" : "off"}
                    placeholder={stored ? "••••••••  (stored)" : undefined}
                    {...form.register(f.name, rules)}
                  />
                )}
              </Field>
            );
          })}
        </fieldset>
      ))}
    </>
  );
}
