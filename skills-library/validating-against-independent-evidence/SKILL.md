---
name: validating-against-independent-evidence
description: Calibrate and validate an estimator, model or controller against independent ground truth, never by matching the outputs of another system, and state its limits so that they stay few and concrete. Use when you build, tune or claim the accuracy of an estimate or a control rule.
---

# Validating against independent evidence

An **estimator** computes a value that no sensor measures directly, for
example occupancy, heat loss or a forecast. A **controller** chooses an
action from inputs, for example a setpoint. **Ground truth** is an
independent measurement of the thing itself. **Validation** compares the
output with ground truth on data that the fit did not use.

## Never validate by matching another system

Another system (an old automation, another agent, a vendor feature) also
makes estimates or decisions. Its outputs are not ground truth.

- If you tune your output to match it, you copy its errors.
- Agreement with it proves only that you agree. It does not prove that
  either of you is right.
- Use it as one more input, or as a baseline to beat. Do not use it as
  the target of a fit or as the measure of success.

## Find ground truth

Ask: what physical fact would show that the output is right or wrong?

- An estimate of occupancy: door, motion or power events that only a
  person causes, at times that the estimator did not see.
- A model of heat loss: the measured temperature curve after the heating
  stops.
- A forecast: the value that later arrives.
- A controller: the outcome that it controls (comfort, energy, cost),
  measured, not the action that it chose.

If no ground truth exists, say so. Then the output is an assumption, not
a validated result.

## Calibrate and validate

1. **Split the data by time.** Fit on an earlier period. Validate on a
   later period. Do not validate on data that the fit used.
2. **Choose the metric before you look.** For example the mean absolute
   error, or the share of correct decisions. Write it in the plan.
3. **Compare with a simple baseline:** the last value, a fixed rule or the
   mean. A model that does not beat the baseline is not useful.
4. **Check the conditions separately:** day and night, cold and mild,
   weekday and weekend. A good mean can hide a bad condition.
5. **Record the result:** the period, the metric, the value, the baseline
   and the number of samples. Put it in your notes and in the commit
   message.
6. **Validate again** when the inputs, the season or the code change.

## State the limits

A **limit** is a condition where the output is not validated or known to
be wrong. Each limit must be:

- **Concrete:** a condition and a number. "Not validated below -5 °C:
  0 samples." Not "may be less accurate in cold weather."
- **Evidence-based:** it comes from a validation result or from missing
  data, not from a general worry.
- **Retirable:** it names the evidence that would remove it, for example
  "30 nights below -5 °C".

Keep the list of limits short. At most about five for each estimator.

- When you add a limit, check if an old one is now retired. Remove it, and
  record the evidence in one line.
- Merge limits that have the same cause.
- Do not add a limit "to be safe". A limit without evidence is noise. It
  hides the limits that matter.

## Act on the limits

- Inside the validated range, use the output.
- Outside it, use a safe fallback: a fixed rule or the last good value.
  The code checks the condition. Your notes do not.
- A safety limit (for example a frost guard or a maximum temperature) is
  a fixed rule in code. It never depends on an estimate.
