---
name: choosing-a-model
description: Choose between a cheap and a strong language model, set the reasoning effort, and decide if a model call in code is worth its cost at all. Use when you configure a model for a job, add a model call to code, or review the cost of model calls.
---

# Choosing a model

A **model call** sends a prompt to a language model and costs money and
time for each call. A **cheap model** is small and fast, with a low price
per token. A **strong model** is larger and slower, with a higher price,
and does better on hard reasoning. **Reasoning effort** is how much the
model thinks before it answers. More effort costs more tokens and more
time.

Model names and prices change often. Do not write a model name into a
rule. Choose by class (cheap or strong) and look up the current names in
the configuration that your app gives you.

## First: is a model call worth it?

Use code, not a model, when a rule or a fitted model can give the answer.
Code is free, fast, testable and gives the same answer each time.

A model call is worth it for:

- unstructured inputs: free text, a message from a person;
- a fuzzy choice where a fixed rule gives bad results;
- a rare case that the rules do not cover;
- a short summary or message for a person.

A model call is not worth it:

- in each cycle of a frequent run: the cost and the delay add up;
- for a value that you can compute or fit from history;
- for a safety limit: that is always a fixed rule in code.

## Cheap or strong

Start with the cheap model. Move up only on evidence.

Use a **cheap model** for:

- classification into a few classes;
- extraction of fields from text;
- a yes or no question with clear criteria;
- a short summary of given facts.

Use a **strong model** for:

- reasoning with several steps or a plan;
- code that must be correct;
- a review or a check of other work;
- a rare decision with a high cost of error.

## Reasoning effort

- **Low** effort for clear, short tasks: classification, extraction, a
  summary.
- **Medium** for most tasks that need some reasoning.
- **High** only for hard problems where an error costs more than the
  tokens: design, a difficult bug, a verification.

High effort on an easy task costs more and is often not better.

## Check the choice

1. Collect 10 to 30 real inputs with known correct answers.
2. Run the cheap model on them. Count the errors.
3. If the errors are too many, try a better prompt first. Then a higher
   effort. Then the strong model.
4. Record the result: model class, effort, error count, cost per call.
5. Check again when the inputs change or the provider changes the model.

## Keep the cost down

- Give the model the smallest input that is enough.
- Set a limit on the output length.
- Ask several related questions in one call, not one call each.
- Cache an answer when the same inputs come again, with a time limit.
- Rate-limit the calls, for example at most one call for each item in 15
  minutes.
- Log why each call happened, with its inputs and its answer.
- Always have a fallback in code for when the call fails or is refused.

For the mechanics of model calls in your app (functions, budgets,
allowed models), see the app skills.
