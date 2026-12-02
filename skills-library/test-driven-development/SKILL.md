---
name: test-driven-development
description: Write the test first, see it fail, then write the minimum code that passes it. Use when you add a feature, fix a bug or change behaviour, before you write the implementation.
license: MIT (see licenses/superpowers-MIT.txt in this library)
---

# Test-driven development

Adapted from the `test-driven-development` skill of
github.com/obra/superpowers (MIT, copyright 2025 Jesse Vincent). Trimmed
for an agent that works alone, in turns.

**Core principle:** if you did not see the test fail, you do not know that
it tests the right thing.

```
NO PRODUCTION CODE WITHOUT A FAILING TEST FIRST
```

Use it for new features, bug fixes, refactors and changes of behaviour.
Exceptions: a throwaway exploration (throw it away, then start with a
test), generated code and plain configuration.

## Red, green, refactor

1. **Red.** Write one minimal test for one behaviour. Give it a clear
   name. Use real code; use a mock only when you cannot avoid it (for
   example, for a network call or a paid model call).
2. **Check red.** Run the test. It must fail, not error, and fail for the
   expected reason: the feature is missing, not a typo. If it passes, it
   tests existing behaviour: fix the test.
3. **Green.** Write the simplest code that passes the test. Add no other
   feature, and do not change other code.
4. **Check green.** Run the test, then the full test suite of the project.
   The output is clean: no errors, no warnings. If the test fails, fix the
   code, not the test. Report every failure of the full run by name, also
   one that you did not cause.
5. **Refactor.** Only when green: remove duplication, improve names,
   extract helpers. Stay green. Add no behaviour.
6. Repeat for the next behaviour.

## Example: a bug fix

Bug: a sensor value of `None` makes the controller crash.

Red:

```python
def test_missing_reading_keeps_last_setpoint():
    controller = Controller(last_setpoint=19.0)
    assert controller.setpoint(reading=None) == 19.0
```

Check red: `TypeError: '<' not supported between 'NoneType' and 'float'`.
The test fails for the expected reason.

Green:

```python
def setpoint(self, reading: float | None) -> float:
    if reading is None:
        return self.last_setpoint
    ...
```

Check green: the test passes, and the full suite passes.

## Good tests

| Quality | Good | Bad |
|---|---|---|
| Minimal | One behaviour. "and" in the name? Split it. | `test_validates_and_saves_and_notifies` |
| Clear | The name states the behaviour | `test_1` |
| Honest | Asserts real output | Asserts that a mock was called |

Before you write a test, name the change of production code that would
make it fail. If no change would make it fail, the test proves nothing.

## Red flags: stop and start again

- Code before the test.
- A new test that passes at once.
- You cannot explain why the test failed.
- "I will add tests later."
- "I already tested it by hand."
- "Too simple to test."

Delete the untested code, and start again with a test.

## When it is hard

| Problem | Do this |
|---|---|
| You do not know how to test it | Write the call that you wish existed. Write the assertion first. |
| The test is complicated | The design is complicated. Simplify the interface. |
| You must mock everything | The code is too coupled. Pass dependencies in. |
| The setup is large | Extract helpers. Still large? Simplify the design. |

Every bug fix starts with a test that reproduces the bug.
