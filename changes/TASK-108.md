- Code agents: required outputs (TASK-108). An output table in
  `agent.toml` takes `required = true`, or a list of invocation kinds
  (`event`, `schedule`, `call`, `peer`, `input`) as a source filter. After
  each valid result, the app checks that the invocation wrote each
  required output: a value in `outputs` (`None`, which HA shows as
  unknown, counts; an unchanged value keeps the current state) or an `output.set` call. A miss keeps the status
  `ok`, records the failure `missing_output` with the fingerprint
  `missing_output:<keys>:<kind>`, and wakes the agent as an `error`
  reason, merged and rate-limited like other code failures. Shadow
  invocations get the same check. Test invocations and `code.test_invoke`
  report `missing_outputs` and a `warning`, and add nothing to the wake.
  An invalid `required` value makes `agent.toml` invalid, and the last
  valid version stays. A migration rebuilds `code_invocations` for the new
  failure value.
