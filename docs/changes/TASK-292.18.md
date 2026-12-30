- Management UI: the Pricing page saves a price override only with an input
  price, and refuses a rate that is no number from 0 up. A rate of 0 shows as
  "0". Each override row shows the list price that it replaces (TASK-292.18).
- Management API: `GET api/models/list-price` gives the price of a model
  without its price override (TASK-292.18).
