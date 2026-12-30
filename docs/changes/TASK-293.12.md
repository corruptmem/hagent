- The app compares the spend that OpenRouter reports for each day with the cost that it
  recorded in the same time. When OpenRouter reports more than 1 USD above it, HA shows a repair issue
  with both numbers. The new setting "Spend difference warning" changes this amount, and
  0 turns the check off. The report of an agent and the provider settings show both
  numbers for each day. The app does not compare OpenAI and Anthropic, because they have
  no endpoint for the spend. Update the integration too: the issue needs link
  revision 25.
