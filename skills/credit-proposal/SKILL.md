---
name: credit-proposal
description: Draft a credit proposal / credit appraisal memo for a borrower from its financials, bank statements and past notes.
metadata:
  kiwi.renderer: docx
  kiwi.triggers: credit proposal, credit note, credit appraisal, loan proposal, credit memo, cam
---

Write a credit proposal (credit appraisal memo) for the borrower named in the request.

Structure the sections as: Borrower profile; Facility requested (type, amount, tenor, purpose, security);
Financial analysis (revenue, EBITDA, PAT, net worth, debt, DSCR, current ratio, TOL/TNW, with trends);
Banking conduct and repayment track record; Industry and business risk; Key risks and mitigants;
Terms and covenants proposed.

Rules:
- key_figures: every value must be copied from the sources, with the source number in `source` (e.g. "[2]").
- Never estimate, round or compute a figure that is not in the sources. Write "[to confirm]" instead.
- The recommendation states the decision the analyst is proposing and the conditions, in plain words.
- Formal banking English. No slang.
