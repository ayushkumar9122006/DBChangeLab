import { useMemo } from "react";
import { useForm } from "react-hook-form";
import { Button, ErrorBanner, Field, Input } from "../../components/ui";
import { errorMessage } from "../../lib/api";
import { ENVIRONMENTS, type Adapter, type ConnectionTest, type EnvironmentClass } from "./hooks";
import { SchemaFields } from "./SchemaFields";
import { fieldsFromSchema, groupFields, initialValues, toPayload, type FormValues } from "./schemaForm";
import { TestResultView } from "./TestResultView";

const selectClass =
  "w-full rounded-md border border-slate-700 bg-slate-900 px-3 py-2 text-sm text-slate-100";

export interface ConnectionFormSubmit {
  name: string;
  environment: EnvironmentClass;
  config: Record<string, unknown>;
  secrets: Record<string, string>;
}

export function ConnectionForm({
  adapter,
  initial,
  storedSecrets,
  allowProduction,
  submitLabel,
  onSubmit,
  onTest,
  submitting,
  submitError,
  testing,
  testResult,
  testError,
}: {
  adapter: Adapter;
  initial?: { name: string; environment: EnvironmentClass; config: Record<string, unknown> };
  storedSecrets?: string[];
  allowProduction: boolean;
  submitLabel: string;
  onSubmit: (values: ConnectionFormSubmit) => void;
  onTest?: (values: ConnectionFormSubmit) => void;
  submitting: boolean;
  submitError: unknown;
  testing?: boolean;
  testResult?: ConnectionTest;
  testError?: unknown;
}) {
  const schema = useMemo(
    () => (adapter.config_schema ?? {}) as Record<string, unknown>,
    [adapter.config_schema],
  );
  const fields = useMemo(() => fieldsFromSchema(schema), [schema]);
  const groups = useMemo(() => groupFields(schema, fields), [schema, fields]);
  const form = useForm<FormValues>({
    defaultValues: {
      __name: initial?.name ?? "",
      __environment: initial?.environment ?? "development",
      ...initialValues(fields, initial?.config),
    },
  });
  const collect = (values: FormValues): ConnectionFormSubmit => ({
    name: String(values.__name).trim(),
    environment: values.__environment as EnvironmentClass,
    ...toPayload(fields, values),
  });

  return (
    <form
      noValidate
      aria-label="Connection settings"
      className="space-y-6"
      onSubmit={form.handleSubmit((v) => onSubmit(collect(v)))}
    >
      {submitError ? <ErrorBanner message={errorMessage(submitError)} /> : null}
      <fieldset className="space-y-4">
        <legend className="mb-2 text-xs font-semibold uppercase tracking-wide text-slate-500">
          General
        </legend>
        <Field label="Name" htmlFor="conn-name" error={form.formState.errors.__name?.message}>
          <Input
            id="conn-name"
            {...form.register("__name", {
              required: "Enter a name.",
              maxLength: { value: 120, message: "At most 120 characters." },
            })}
          />
        </Field>
        <Field
          label="Environment"
          htmlFor="conn-env"
          hint="Production connections can only be managed by admins and are never used for failure experiments."
        >
          <select id="conn-env" className={selectClass} {...form.register("__environment")}>
            {ENVIRONMENTS.map((e) => (
              <option key={e.value} value={e.value} disabled={e.value === "production" && !allowProduction}>
                {e.label}
              </option>
            ))}
          </select>
        </Field>
      </fieldset>
      <SchemaFields groups={groups} form={form} storedSecrets={storedSecrets} />
      <div className="flex flex-wrap gap-2">
        <Button type="submit" disabled={submitting}>
          {submitLabel}
        </Button>
        {onTest ? (
          <Button
            type="button"
            variant="secondary"
            disabled={testing}
            onClick={form.handleSubmit((v) => onTest(collect(v)))}
          >
            {testing ? "Testing…" : "Test connection"}
          </Button>
        ) : null}
      </div>
      {testError ? <ErrorBanner message={errorMessage(testError)} /> : null}
      {testResult ? <TestResultView result={testResult} /> : null}
    </form>
  );
}
