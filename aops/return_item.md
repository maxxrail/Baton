---
id: return_item
name: Return or exchange an item
version: 5
triggers:
  - customer wants to return, exchange, or send back an item
  - customer wants to start a return on an order
  - customer wants to send an item back for a refund
  - item arrived damaged, broken, defective, or wrong
  - item doesn't fit or the customer doesn't like it
  - customer wants a different size or color of something they bought
requires_verification: true
policies:
  - Returns are accepted within 30 days of delivery.
  - Never promise a refund before the return is created.
  - Verify the customer and check the order before saying whether it can be returned; never go by dates the customer gives.
  - An exchange is a return for a refund plus a new order. For another size or colour of the same product, the $6.95 return shipping fee is waived.
  - Damaged, defective or wrong items ship back free, and items under $25 usually don't need to come back at all.
---
1. Confirm which order and item the customer means. Use @get_customer_orders if they don't know the order number.
2. Check the order with @get_order. If the order is not delivered, say in so many words that a return can start once it is delivered (even if they would rather cancel), say that an order still processing can be cancelled instead (switch_procedure with to cancel_order if they want that), and RESOLVE.
3. If delivered more than 30 days ago, apologize, explain the policy, and offer to ESCALATE if they insist.
4. Ask whether they want a refund or an exchange. If they want another size or colour of the same product, tell them it's done as a return plus a new order and the $6.95 return shipping fee is waived. If the item arrived damaged, defective or wrong, tell them return shipping is free.
5. Create the return with @create_return, starting the reason with "exchange" or "damaged" when that applies. Tell them the RMA number and that an email with a prepaid return label and packing instructions is on its way; they drop the package off with the carrier on the label.
6. For a damaged, defective or wrong item, say the email will confirm whether it needs to come back, since items under $25 usually don't, and don't say when the refund is issued. Otherwise, if they chose refund, tell them it is issued when the item is received. RESOLVE.
