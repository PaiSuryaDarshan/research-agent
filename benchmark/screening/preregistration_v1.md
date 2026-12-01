# Screening test set v1: pre-registration

Written and committed before labelling, and before any model decision on this sample was seen (D-053). Sample: `data/screening/labels_v1.csv` (100 papers, seed 1, git-ignored). Model decisions are hidden in a separate file until `eval-screening` runs.

## What a label means
- **include** = I would want this paper read in full for a ~6-page review of the row's `topic` (with its `research_questions` and `criteria`, if any).
- **exclude** = it would not be read in full for that review.
- Unsure after reading → **include**. This matches production screening, where include and unsure both go forward (D-035).
- A review article on the topic → include.
- Each row is labelled against its own topic, even where topics overlap.
- **No abstract (23 papers):** label the true relevance. If the title is ambiguous, open the DOI and read the abstract on the publisher's page. Write `title only` in `note`, plus `checked DOI` if I looked it up.

## Labelling procedure
- Work one topic at a time (sort by `topic`), so one set of rules applies at a time.
- For each paper, ask one question: would I read this in full for a ~6-page review on this row's topic?
- `s2_tldr` abstracts are machine summaries and can describe a different paper. Judge the paper itself; if the title and summary disagree, open the DOI.
- Some papers sit under an unexpected topic (e.g. a biochar-sorbent review under biomass kinetics). Label them against the row's topic anyway.
- If a rule needs changing mid-way: stop, amend this file, commit it, then re-check the rows already labelled under the old rule.
- Model decisions stay unopened until `eval-screening` runs.

## Topic groups and rules
The sample has 7 topic strings; the three biochar–heavy-metal variants are reported as one group.

**1. Kinetic modelling of biomass pyrolysis (56 papers)**
- Include: kinetic models or parameters for the pyrolysis of biomass or its components (cellulose, hemicellulose, lignin): TGA kinetics, isoconversional methods, DAEM, lumped or detailed schemes, particle-scale models coupling kinetics with heat and mass transfer, ML prediction of kinetics, co-pyrolysis with biomass, and foundational kinetic-method papers (e.g. Kissinger, Friedman, Ozawa) even when the title doesn't mention biomass.
- Exclude: pyrolysis without kinetics (product uses, biochar applications, techno-economics); coal-only or plastic-only kinetics; combustion or gasification kinetics where the pyrolysis stage isn't modelled.

**2. Solvent effects on DFT reaction barriers (9 papers)**
- Include: computational studies of how solvent changes reaction barriers or reaction free energies: implicit models (PCM, SMD, COSMO), explicit or QM/MM solvent, cluster–continuum, benchmarks of solvation models for kinetics, ML solvation corrections.
- Exclude: gas-phase-only studies; solvation energies of stable molecules with no link to barriers or kinetics; experimental-only kinetics.

**3. Biochar and heavy metals (20 papers: "biochar adsorption heavy metals", "biochar adsorption of heavy metals", "pyrolysis temperature effects on biochar heavy metal adsorption")**
- Include: adsorption or immobilisation of heavy metals or metalloids (Pb, Cd, Cu, Zn, Cr, As, Hg, Ni) by biochar, including modified biochar, in water or soil; sorption mechanisms; effects of feedstock or pyrolysis conditions on the biochar properties that control sorption. For the pyrolysis-temperature variant, general biochar–metal mechanism papers are included as background.
- Exclude: non-biochar sorbents (commercial activated carbon, clays, resins) with no biochar comparison; other pollutants only (dyes, antibiotics, nutrients); biochar for soil fertility or carbon storage with no metals.

**4. Activated carbon from biomass for CO2 capture (9 papers)**
- Include: biomass-derived activated or porous carbons for CO2 adsorption: synthesis and activation (physical, KOH and other chemical), heteroatom doping, pore structure vs uptake, isotherms, selectivity, cycling stability.
- Exclude: non-carbon CO2 sorbents (amines, MOFs, zeolites) with no direct carbon comparison; biomass carbons used only for supercapacitors, catalysis or water treatment.

**5. Computational screening of MOFs for CO2 capture (6 papers)**
- Include: computational or high-throughput screening of MOFs for CO2 adsorption or separation (GCMC, DFT, ML), MOF databases, force fields for CO2 in MOFs, process-level evaluation of MOFs (PSA/VSA), and experimental MOF CO2 adsorption data used for comparison.
- Exclude: MOFs for other gases only (H2, CH4); MOF synthesis with no CO2 data; other porous materials with no MOFs in the study.

## Scoring
- Production rule: a paper is **kept** when the model says include or unsure.
- Recall = includes kept ÷ all includes. Precision = includes kept ÷ all kept.
- Report counts (TP, FN, FP, TN), not only percentages: overall, per topic group, and for the no-abstract subset.

## Pass threshold
- **Primary:** overall recall on includes ≥ 95%. With N includes, that allows floor(0.05 × N) misses: 0 misses if N < 20, 1 if N is 20–39, 2 if N is 40–59.
- **Among setups that pass:** the highest precision wins. If two setups are within 2 kept papers of each other, the cheaper and faster one wins (smaller quantisation, reasoning off, 9B over 27B).
- **If no setup passes:** production stays on Q6_K for now, and the misses are read one by one to decide whether the prompt, the no-abstract rule or the model is at fault.
- A group with very few includes is reported, but doesn't decide the result on its own.

## Integrity rules
- Labels are frozen once `eval-screening` first runs. Any label changed after seeing model decisions keeps its old value in `note`, with `changed after eval` and the reason, and the results are reported both ways.
- The setups compared are fixed in advance (amended 2026-12-01, before any eval run):
  1. `recorded`: the decisions saved when these papers were first screened (no new model call)
  2. Qwen 3.5 9B Q6_K, reasoning off (current production)
  3. Qwen 3.5 9B Q8_0, reasoning off
  4. Qwen 3.8 27B IQ3_XXS, reasoning off
  5. Ternary Bonsai 2.5 27B (PrismML, ternary, based on Qwen 3.8 27B, ~5.9 GB), reasoning off
  6. Qwen 3.5 9B Q6_K, reasoning on
- Setups 4 and 5 compare two compressions of the same base model.
- A setup that won't load or run locally is reported as "not run", with the reason, and no other model is substituted after the fact.

## Known limits
- 56% of the sample is one topic (biomass kinetics); newer topics (MLIPs, solid-state batteries) aren't in it. Results are indicative for those topics. If the decision is close, v2 samples evenly per topic.
- One labeller (me), with no second rater.
