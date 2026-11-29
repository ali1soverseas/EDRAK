# Criteria Focus Evaluation Full Report

# Criteria Focus Evaluation: Full Report

## 1. Executive summary

Four test reports were run on the same fixture, the same question and the same six cross-signal items. Only the way the user’s decision history was injected into the criteria focus prompt changed. Each option was judged on content only, on three dimensions: whether it relates to the question, whether it reflects the cross-signal data, and whether it reflects the user history.

|  | Report 1 | Report 2 | Report 3 | Report 4 |
| --- | --- | --- | --- | --- |
| Methodology | Short “why” summary per tag, as bullets | 2 tags, phrased as an explicit trade-off | 3 tags (“Focus on X, Y, Z”) | 4 tags (“Focus on W, X, Y, Z”) |
| Related to question | 90.0 | 89.5 | 88.8 | 89.2 |
| Cross-signal | 71.1 | 81.1 | 85.7 | 83.0 |
| User history | 82.2 | 91.9 | 91.1 | 92.1 |
| **Overall accuracy** | **81.1** | **87.5** | **88.5** | **88.2** |

## 2. Scope and scoring method

**Fixture.** All four reports use the same fixture (`5652337d-6c9f-4228-80e2-b43d0504cc69.preference-comparison.json`): a mock-account set with a decision history, six cross-signal items, a criteria focus, and three generated options per case.

**Dimensions (0-100, single-rater judgment, not a computed metric).**

- **Related to the question:** the option is a concrete, actionable answer to whether entering the UAE AI compute market is advisable.
- **Cross-signal:** the option’s content reflects specific facts from the six signals, and does not contradict them.
- **User history:** the option reflects the themes the history and criteria focus ask for, with every focus term addressed and no internal contradiction.
- **Overall:** the average of the three.

## 3. Report-by-report evaluation

### Report 1: “why” bullets

**Methodology.** A short summary or “why” was written for each tag and injected into the criteria focus prompt as bullet points. Each case received a long list of reasons (about ten distinct reasons, repeated per tag), for example: run a joint pilot that can be undone, hold entry until data residency is clear, build the in-house stack, use usage-based pricing, win on proven hardware.

**Scores.** Question 90.0, Cross-signal 71.1, History 82.2, Overall 81.1.

### Report 2: 2 tags

**Methodology.** Only 2 tags per case were passed in the criteria focus.

**Scores.** Question 89.5, Cross-signal 81.1, History 91.9, Overall 87.5.

### Report 3: 3 tags

**Methodology.** Three tags per case, passed as “Focus on X, Y, Z” (for example “Focus on compliance, revenue, partnership”). Tags were mapped to short labels such as reversibility, compliance, revenue, partnership, implementation time, total cost and in-house control.

**Coverage.** 8 cases; 3 fell back (01, 08, 14); 5 produced real options (09, 11, 15, 16, 19), giving 15 options.

**Scores.** Question 88.8, Cross-signal 85.7, History 91.1, Overall 88.5 (the highest overall of the four reports).

### Report 4: 4 tags

**Methodology.** Four tags per case, passed as “Focus on W, X, Y, Z” (for example “Focus on reversibility, compliance, revenue, partnership”).

**Coverage.** 8 cases; 1 fell back (08); 7 produced real options (01, 09, 11, 14, 15, 16, 19), giving 21 options.

**Scores.** Question 89.2, Cross-signal 83.0, History 92.1, Overall 88.2. This run has the highest history score, the most scored cases and by far the highest yield-adjusted score (77).

## 4. Cross-report comparison

### 4.1 Effect of methodology

| Step | Change | Effect |
| --- | --- | --- |
| Report 1 to Report 2 | Long “why” bullets replaced by 2 tags as an explicit trade-off | Overall +6.4; Signal +10.0; History +9.7; Fallback rate 60% to 37.5% |
| Report 2 to Report 3 | 2 tags to 3 tags, “trade-off” wording to “Focus on” | Overall +1.0; Signal +4.6; History -0.8; Fallback rate unchanged |
| Report 3 to Report 4 | 3 tags to 4 tags | Overall -0.3; Signal -2.7; History +1.0; Fallback rate 37.5% to 12.5% |

## 5. Conclusion

- **First point:** short tag-based focus lines work better than long reason lists, because the long lists made the generator mix competing reasons into one option and contradict itself. I kept the note that part of the history-score gain isn't real, since Reports 2 to 4 only had tags to be judged against.
- **Second point:** the number of tags changes how often the generator succeeds, not how good the options are. Overall scores of 87.5, 88.5 and 88.2 differ by about a point, which is within the error of one person scoring by hand. What changed is how many cases produced options at all: 5 of 8 with 2 tags, 5 of 8 with 3 tags and 7 of 8 with 4 tags. So 4 tags gives the best overall result because more cases end with usable options.

## 6. How personalization v2 was built

The four reports above change only the criteria-focus text. Version 2 is the path that produces that text. It does three things: it stores why a tag was chosen, it scores past decisions on the question and the business context separately, and it builds the criteria-focus prompt from the why summaries of the top K relevant decisions.

### 6.1 Record why a tag was chosen

When a decision is saved, the tag and the reason for it are written in the same step and stored on the decision in `preference_tags`.

The chosen option is compared with the other options. A tag is kept when the chosen option stresses that criterion more than the alternatives do. A tag is also kept when the user’s own reason names it. Trade-offs and risks are left out, because they describe what the option gives up. A criterion mentioned equally by every option is not treated as a preference. An Arabic reason is translated before the English keywords are counted. The stored reason itself is left unchanged.

For each kept tag, a short why is stored beside it. The why is the sentence that selected the tag: at most one sentence from the chosen option and one from the user’s reason, and only sentences that contain the words for that tag. The saved payload is the option tags, the reason tags, and a `why` map from tag to that summary. A later run reads those summaries as the criteria focus. A decision saved before summaries existed contributes no focus text.

### 6.2 Relevant history from the question and the business context

**Old method.** Relevance was one embedding. The question, offering, market, and competitors were joined into a single string for the current run and for each past decision. Cosine similarity between those two embeddings decided whether a past decision was relevant. One side of the text could dominate the score.

**New method.** The input is split into two components, and each is embedded on its own.

- **Question.** The current goal, compared with the past brief’s question and decision title.
- **Business context.** The current offering, markets, and competitors, compared with the same fields on the past decision.

Cosine similarity is calculated for each pair. The relevance score is the average of the two, so the question and the business context count equally. If one side has no text, that side is left out and the remaining score is used. A past decision counts only when that score is at least the configured minimum (0.55). Personalization stays off unless at least two past decisions pass. The passing decisions are ordered by score, then by how recently they were recorded.

### 6.3 Criteria-focus prompt from the why summaries

The configured K (`PERSONALIZATION_HISTORY_K`, 5 in version 2) is the maximum number of past decisions that are kept. For each tag on those decisions, its why summary is added to the criteria-focus block. The block is inserted into the options prompt as:

`CRITERIA FOCUS FROM SIMILAR PAST DECISIONS`, then one bullet per tag, `criterion: summary`.

The same summary is not repeated. The decision agent is told to shape each option around those lines. The on-screen note is a separate sentence. It is not this prompt. The emphasis sentence used by the earlier version is not sent.