import { useMutation } from "@tanstack/react-query";
import { HelpText, Intro } from "../components/helpText";
import { helpId } from "../components/helpProps";
import { TEST_FIELDS } from "../help";
import { useState } from "react";
import { ApiError, api } from "../api/client";
import type { CodeTestRun, TestRequest, TestResponse } from "../api/types";
import { ErrorMessage } from "../components/ErrorMessage";
import { CodeBlock } from "../components/ui";

const SAMPLE_STATES = `{
  "sensor.<room>_temperature": {"state": "19.5", "attributes": {}}
}`;

function parseObject(
  text: string,
  label: string,
): Record<string, unknown> | undefined {
  if (!text.trim()) return undefined;
  const value: unknown = JSON.parse(text);
  if (value === null || typeof value !== "object" || Array.isArray(value)) {
    throw new Error(`${label} must be a JSON object.`);
  }
  return value as Record<string, unknown>;
}

/** Whether an error means that the app has no agent runtime yet. */
function runtimeMissing(error: unknown): boolean {
  return (
    error instanceof ApiError &&
    (error.code === "not_found" ||
      error.code === "not_ready" ||
      error.status === 501)
  );
}

/**
 * Run a test invocation of the current version with sample data. The app
 * makes no change to HA (docs/api.md, "Test invocation").
 */
export function TestPanel({ agentId }: { agentId: string }) {
  const [text, setText] = useState("");
  const [data, setData] = useState("");
  const [states, setStates] = useState(SAMPLE_STATES);
  const [inputError, setInputError] = useState<string | null>(null);
  const run = useMutation({
    mutationFn: (body: TestRequest) => api.testInvocation(agentId, body),
  });

  return (
    <form
      className="test-panel"
      onSubmit={(e) => {
        e.preventDefault();
        let body: TestRequest;
        try {
          const input: TestRequest["input"] = {};
          if (text.trim()) input.text = text;
          const parsedData = parseObject(data, "Data");
          if (parsedData) input.data = parsedData;
          body = { input };
          const parsedStates = parseObject(states, "Sample states");
          if (parsedStates)
            body.states = parsedStates as NonNullable<TestRequest["states"]>;
        } catch (err) {
          setInputError(err instanceof Error ? err.message : String(err));
          return;
        }
        setInputError(null);
        run.mutate(body);
      }}
    >
      <Intro id="test" />
      <div className="field">
        <label htmlFor="test-text">{TEST_FIELDS.text.label}</label>
        <textarea
          id="test-text"
          aria-describedby={helpId("test.text")}
          rows={3}
          value={text}
          onChange={(e) => {
            setText(e.target.value);
          }}
        />
        <HelpText path="test.text" text={TEST_FIELDS.text} />
      </div>
      <div className="field">
        <label htmlFor="test-data">{TEST_FIELDS.data.label}</label>
        <textarea
          id="test-data"
          aria-describedby={helpId("test.data")}
          className="json"
          rows={4}
          value={data}
          onChange={(e) => {
            setData(e.target.value);
          }}
        />
        <HelpText path="test.data" text={TEST_FIELDS.data} />
      </div>
      <div className="field">
        <label htmlFor="test-states">{TEST_FIELDS.states.label}</label>
        <textarea
          id="test-states"
          aria-describedby={helpId("test.states")}
          className="json"
          rows={6}
          value={states}
          onChange={(e) => {
            setStates(e.target.value);
          }}
        />
        <HelpText path="test.states" text={TEST_FIELDS.states} />
      </div>
      <button
        type="submit"
        className="primary"
        disabled={run.isPending}
        aria-busy={run.isPending}
      >
        Run test
      </button>
      {inputError ? (
        <p className="error-box" role="alert">
          {inputError}
        </p>
      ) : null}
      {run.error && runtimeMissing(run.error) ? (
        <p className="error-box" role="alert">
          The agent runtime is not available yet, so the app cannot run a test
          invocation.
        </p>
      ) : (
        <ErrorMessage error={run.error} />
      )}
      {run.data ? (
        <div className="panel" aria-label="Test result">
          <TestStatus data={run.data} />
          <h3>Result</h3>
          <CodeBlock>{JSON.stringify(run.data.result, null, 2)}</CodeBlock>
          <h3>Planned service calls</h3>
          <CodeBlock>
            {JSON.stringify(run.data.planned_calls, null, 2)}
          </CodeBlock>
          {run.data.denied_calls.length ? (
            <>
              <h3>Denied calls</h3>
              <CodeBlock>
                {JSON.stringify(run.data.denied_calls, null, 2)}
              </CodeBlock>
            </>
          ) : null}
          {run.data.code ? <CodeRun run={run.data.code} /> : null}
          <p className="muted">
            {run.data.tool_calls} tool calls · {run.data.tokens} tokens · USD{" "}
            {run.data.cost_usd.toFixed(4)}
          </p>
        </div>
      ) : null}
    </form>
  );
}

/** The status of a test that did not end ok, with its error. */
function TestStatus({ data }: { data: TestResponse }) {
  if (!data.status || data.status === "ok") return null;
  const reason = data.fallback_reason ? ` (${data.fallback_reason})` : "";
  return (
    <p className="error-box" role="status">
      The test ended with status {data.status}
      {reason}
      {data.error?.message ? `: ${data.error.message}` : "."}
    </p>
  );
}

/**
 * The run of a code agent on a one-off worker (TASK-68): its status, the
 * output and the calls of the code. Each write was a dry run. The test of a
 * code agent reads the sample states in place of the live states.
 */
function CodeRun({ run }: { run: CodeTestRun }) {
  const time = run.wall_ms != null ? ` · ${run.wall_ms.toFixed(0)} ms` : "";
  return (
    <>
      <h3>Code run</h3>
      <p className="muted">
        Status {run.status}
        {time}. The code ran once on a one-off worker; each write was a dry run.
      </p>
      {run.exception ? <p className="error">{run.exception}</p> : null}
      {run.traceback ? (
        <>
          <h4>Traceback</h4>
          <CodeBlock>{run.traceback}</CodeBlock>
        </>
      ) : null}
      {run.validation_errors?.length ? (
        <>
          <h4>Validation errors</h4>
          <CodeBlock>
            {JSON.stringify(run.validation_errors, null, 2)}
          </CodeBlock>
        </>
      ) : null}
      {run.stdout ? (
        <>
          <h4>Output (stdout)</h4>
          <CodeBlock>{run.stdout}</CodeBlock>
        </>
      ) : null}
      {run.stderr ? (
        <>
          <h4>Log (stderr)</h4>
          <CodeBlock>{run.stderr}</CodeBlock>
        </>
      ) : null}
      {run.output_cut ? (
        <p className="muted">The app cut the output: it shows the end.</p>
      ) : null}
      {run.calls.length ? (
        <>
          <h4>Calls of the code</h4>
          <CodeBlock>{JSON.stringify(run.calls, null, 2)}</CodeBlock>
        </>
      ) : null}
    </>
  );
}
