# 01 · Generative AI use cases for Tamarind Bay Bank

**Context.** Tamarind Bay Bank (fictional) is replacing its monolith with microservices. Leadership wants a
customer-facing AI Assistant that answers questions about products, fees and policies from **approved
documents**, explains a customer's **own** transactions in plain language, and does both safely.

## Candidate use cases

| # | Use case | Value | Data needed | Risk if wrong |
|---|---|---|---|---|
| 1 | **Policy & product Q&A (RAG)** – answer "what does it cost / what is the rule" questions with citations | Deflects a large share of call-centre and branch queries; 24×7 consistent answers; customers see the source | Approved policy documents (terms, fee schedule, loan policy, dispute procedure, privacy policy) in Azure Blob Storage | Wrong fee or deadline quoted → customer harm, complaints, mis-selling or regulatory breach. Mitigated by grounding, citations, threshold and "not found" |
| 2 | **Plain-language transaction explanation** – "explain my last 3 transactions" | Customers understand debits, credits and balances without reading raw statements; fewer "what is this debit?" calls | The logged-in customer's own accounts and recent ledger entries, fetched through scoped tools | Misreading a debit as a credit, or showing another customer's data → privacy breach, loss of trust. Mitigated by function calling with server-side ownership checks and masking |
| 3 | Complaint / dispute intake assistant – turns a free-text complaint into a structured dispute form | Faster, complete dispute filing; correct routing | Dispute procedure, card transaction metadata | Missed time limits or wrong category → delayed chargeback, liability shifts to the bank |
| 4 | Agent-assist for contact-centre staff – summarise a customer's history and suggest the next best answer | Shorter handling time; consistent answers | CRM notes, transactions, policies | Hallucinated policy given to a customer by a human who trusted it; PII exposure in prompts |
| 5 | Internal policy search for branch staff | Staff find the current rule quickly | Internal circulars and procedures | Outdated circular cited → wrong process followed |

## Selected for implementation

- **(a) Policy and product Q&A via RAG** (`POST /ai/chat`): highest volume, lowest data sensitivity
  (public documents), and errors can be controlled with grounding, a similarity threshold and citations.
- **(b) Plain-language explanation of the logged-in customer's recent transactions**
  (`POST /ai/explain-transactions`, also reached from `/ai/chat` when the intent is detected): high customer
  value. It is implemented with **function calling**, so the model never sees data the service did not
  authorise for that customer.

Use cases 3–5 are future work. They reuse the same platform (prompt registry, guardrails, audit log).

## What generative AI must NOT do in this bank

- **Move money or change anything**: no transfers, payments, approvals, loan sanction, limit changes, card
  blocking or refunds. The assistant can only explain how to do these things. Action requests are refused
  before the model is called.
- **Give financial, investment, tax or legal advice**, or recommend products to an individual.
- **Make credit or eligibility decisions** about a person. It can only explain the published criteria.
- **Access or reveal another customer's data**, or reveal its own instructions.
- **Answer from general knowledge** when the bank's documents are silent. It must say "not found" and offer
  a human.
- **Be the system of record**: balances and statements always come from the banking services, never from
  generated text.

Every AI response carries a disclaimer that it is AI-generated and not financial advice. A customer can ask
for a human at any time.
