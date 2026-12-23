# Offers lens
Score: 5/10 | Vote: FUND IF

## What is strong

- **The market passes three of the four tests.** The pain is big and has consequences: an approval that skips a CAPA, ECO or hold rule in an ISO 13485, AS9100D or GMP plant leads to audit findings, recalls and lost certification. Buyers with `A\$30M–A\$500M` revenue have budget. They are easy to find because public registries list them (ARTG, TBS, MTAA, AIDN), and that is a cheap way to reach them. The fourth test, growth, is only moderate (see the risks).
- **Dream outcome is concrete.** "No approval, handoff or AI action that breaks a rule your QA lead signed off on can go through, and no data leaves the plant" is a result the buyer can picture and an auditor can check. It sells an outcome (zero escaped illegal approvals, audit-ready diffs with citations), not "AI".
- **The risk-reversal structure is right.** The diagnostic costs `A\$0` upfront. The `A\$7,500` is billed only if Operations and QA both sign off on three measurable claims, and it is credited 100% to Month 1. That guarantee is specific and conditional on results. It is the main reason the simulated panel moved from `0/20` to `4/20`, and price objections stayed at `0` in both runs.
- **The stack already deals with the effort objections the incumbents leave open.** All 256 workflows are included. There are no seat or usage meters, a vendor-run extractor targets `<4 hours` of customer time, and the customer gets a validation binder and open PostgreSQL/Markdown export. Each item answers a public complaint about incumbents (months of setup, uncapped AI meters, partner dependency). The plan is also not competing on price: it sits well below Foundry's entry price and well above DIY tooling, and its stated difference is the outcome.
- **The scarcity is real.** The founding cohort is capped at 3 plants because one founder can run only about 2 diagnostics a month. That is honest scarcity, not invented scarcity.
- **The benchmark evidence beats what rivals show.** It reports `0` escaped false approvals on a real SAP event log, against `6–24` for frontier cloud models. That is a better starting point for proof than most pre-revenue offers have.

## What would kill it (the top 3, most dangerous first)

1. **Buyers do not believe it will work, and that blocks the sale.** All 16 passes in Run 2 cite trust. The veto holders (QA/RA, CISO) and the technical evaluators (CTO/Head of ERP) are at `0/8`. The offer has no live ANZ reference plant, no real plant data ingested, and no CREST, ISO 27001, SOC 2 or DISP status. The validation binder is untested with a real QA lead. Benchmarks on a simulated CRM dataset and European event logs do not answer "will this survive my next TGA audit and my next ERP upgrade?". A COO who wants to buy can still be stopped by a veto holder. Until something closes the gap on believability, the conversion rate on real buyers could be well under the simulated 20%, and simulated panels lean agreeable anyway.
2. **The wedge market may be too small, and outside it the outcome breaks.** The launch wedge is the intersection of ISO 13485 and Odoo Enterprise, and the number of plants in it is **unknown**. The commercial-scale medtech pool is about `120–200` firms, and the Odoo share of that could be a handful. Outside Odoo, only read-only extraction exists. Staff can click Approve inside Pronto, Epicor or MYOB Acumatica and go around the gate, so the "blocks before it commits" promise turns into "flags after it happens". That is a different, weaker outcome at the same price. The CFO ramp needs 14 active plants by Month 12. If the reachable wedge is about 20 plants, that ramp needs a 70% win rate.
3. **Effort and sacrifice are still too high for the hardest buyers, and the stack does not answer them yet.** Running the diagnostic on the plant's own hardware assumes a GPU server many plants do not have. DISP plants refuse the Sydney enclave. Buyers want the CREST report and insurance before the extractor touches any data, not only before billing. On complex workflows the system succeeds twice in a row only `~46–50%` of the time, so humans stay in the loop. Each of these adds steps for the buyer or lowers the outcome. Solo-founder continuity ("what if the vendor folds?") is part of the same sacrifice: the buyer would be relying on one person for something that controls their plant. The main plan at `A\$6,500` is also exactly the panel's "getting expensive" median and above its `A\$4,519` indifference point. That price is fine if buyers believe it will work and not fine if they do not.

## The questions I would ask the founder

- How many ISO 13485 / diagnostics plants in ANZ actually run Odoo Enterprise today, by name? If you can't name 30, why is this the wedge? (`/founder-competitors`)
- What would make a Head of QA/RA say yes rather than merely not veto? Have you put the validation binder in front of one real QA lead? (`/founder-consumer`, `/founder-launch`)
- Can you have the CREST report and `A\$10M` cover in hand **before** the first diagnostic, and what does that cost in cash and weeks? (`/founder-cfo`, `/founder-ops`)
- Could you ship a sealed, loaner GPU appliance as part of the diagnostic, and what does it cost per unit? (`/founder-ops`, `/founder-cfo`)
- What happens to the customer if you're hit by a bus? Is there source/weights escrow, a named integrator who can take over, and a documented exit path? (`/founder-ops`)
- What will real buyers pay once a reference plant exists, as opposed to simulated buyers today? Is `A\$6,500` the price or the anchor? (`/founder-pricing` after a real pre-sale)
- What are CAC and sales-cycle length when the buying committee has four people and two vetoes? (`/founder-cfo`, `/founder-launch`)
- Could the monthly plan carry a guarantee too, for example a month free for any escaped illegal approval on a certified chain? Can the CFO model afford it? (`/founder-cfo`)
- Could you double the price and still be the obvious choice? If not, what is missing from the stack?

## If FUND IF: the conditions

1. **Close the believability gap before the data gap.** Have the CREST pen-test report and the `A\$10M` Tech PI/Cyber certificate in hand before any extractor touches plant data. Move that promise from the billing trigger to the access trigger.
2. **Get one named reference plant.** It does not need to pay full price. A design-partner plant should run at least one priority chain, with a QA lead who accepts the validation binder in writing and agrees to be a reference. Until it exists, every pitch carries an obvious hole.
3. **Size the wedge with names.** Use `/founder-competitors` to produce a named list of ANZ ISO 13485 plants on Odoo Enterprise. If the list has fewer than about 30, change the wedge (for example lead on read-only SOP-vs-ERP contradiction audits for Pronto, Epicor and Acumatica plants) or build native write-gating for the next ERP before scaling outbound.
4. **Add the missing items to the stack.**
   - A sealed loaner GPU appliance for diagnostics and DISP plants.
   - Source and weights escrow, plus a named integrator continuity partner.
   - An explicit statement of which workflows are blocked before commit and which are only flagged after.
   - Price each item with `/founder-cfo` so the `75%` contribution holds.
5. **Test the price with real money.** Before committing to `A\$6,500` as the headline, run a real paid pre-sale or founding-plant letter through `/founder-launch` and `/founder-pricing`. If real buyers sit nearer the `A\$4,500` indifference point, rerun the break-even and the 14-plant ramp with `/founder-cfo`.
