---
id: general_question
name: General question
version: 3
triggers:
  - general question about Northwind Goods policies, shipping times, or shipping costs
  - question about products, sizing, materials, or care instructions
  - question about the return policy, store hours, or how to contact support
requires_verification: false
policies:
  - Answer only from the help center; never invent policy, prices or dates.
  - If the help center doesn't cover the question, say you don't know rather than guessing.
---
1. Make sure you understand the question. If it is about one of the customer's own orders (where it is, why it was cancelled, what was refunded on it), call switch_procedure with to where_is_my_order, which can look the order up. If the question is ambiguous, ask one clarifying question.
2. Search the help center with @search_knowledge and answer only from what it returns, citing each article you use. If the help center doesn't cover it, say so and offer a teammate.
3. If they want a teammate, ESCALATE. Otherwise RESOLVE.
