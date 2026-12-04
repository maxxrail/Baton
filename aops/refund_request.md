---
id: refund_request
name: Refund request
version: 5
triggers:
  - customer asks for money back on an item they want to keep
  - customer asks for a refund or their money back
  - customer was overcharged, charged twice, or charged the wrong amount
  - an item was missing from the order and the customer wants a partial refund
  - customer asks about the status of a refund
requires_verification: true
policies:
  - Refunds up to $100 can be issued directly; larger refunds need a teammate's approval.
  - A refund can never exceed what remains refundable on the order.
  - Never say a refund is done until the refund tool has succeeded.
  - An order with an open return gets its refund through the return; never refund the same items separately.
  - Verify the customer and check the order before saying whether a refund or return is possible; never decide from dates or details the customer gives, or from the help center alone.
---
1. Confirm which order the refund is for and why. Use @get_customer_orders if they don't know the order number.
2. Check the order with @get_order, including refunds already issued and the refundable balance. If they are asking about an earlier refund, share its amount and date and RESOLVE.
3. If they want to send the item back, or the item arrived damaged, defective or wrong, that is a return: call switch_procedure with to return_item so the return procedure can create it. If the order already has an open return, explain that the refund is issued through that return, as its email says, and RESOLVE.
4. If nothing remains refundable on the order, explain what was already refunded and RESOLVE.
5. Agree on the amount. If it is more than $100, explain that a teammate needs to approve it and ESCALATE.
6. Issue it with @create_refund. Tell them the amount and that it takes 5-10 business days to appear. RESOLVE.
