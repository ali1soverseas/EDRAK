# EDRAK: Weekly Technical Progress Report

**Period:** week ending 2026-12-07
**Author:** Hana Shamel

## 1. Objectives this week

1. **Personalized decisions, final version.** Bring the final version of the personalized decisions feature into the main version of the product. When a user records a decision, EDRAK remembers what they chose and why. Later analyses then stress what that user tends to care about, without ever telling them which option to pick.
2. **Bug fixes.** Fix the problems found in the market research agent, the Langfuse connection, the run timer and the brief names.

## 2. Status

| Objective | Status |
|---|---|
| Personalized decisions | Done. Integrated into the main version of the product and tested with two demo accounts. |
| Market research agent | Fixed. |
| Langfuse health check | Fixed. |
| Brief run timer | Fixed. |
| Brief names | Fixed. Names are now descriptive and unique. |
| Testing | 88 backend automated tests pass, and the frontend passes a full type check (section 6). |

## 3. Personalized decisions

### 3.1 Integration

- The feature was built on its own separate branch. Only this feature was carried over into the main version of the product, so none of that branch's other, unfinished work came with it.
- The step that writes the options now examines every option against each priority the user cares about. Options that do poorly on those priorities are still presented as strong choices, and the brief never ranks the options or recommends one.

### 3.2 What was wrong

- The app only learned from the option's description. It never asked the user why they chose it, so the most useful signal was missing.
- Negative statements were read the wrong way. "It's not urgent" was counted as caring about speed.
- Some common wordings were missed, such as "low-cost" or "faster".
- Old decisions counted as much as recent ones, so a choice from a year ago weighed as much as one from last week.
- If something went wrong while reading past decisions, it could interrupt the whole run.

### 3.3 What changed

- The Decisions card now has a box that asks why an option was chosen, with quick-pick reasons to save typing. The stated reason counts more than the option's description.
- Negative statements are now recognised and ignored ("not urgent", "never about cost").
- Common word forms and hyphenated words are now understood.
- Older decisions slowly count for less: a decision's weight halves about every six months.
- If reading past decisions fails, the run carries on without personalization.
- After a decision is recorded, the brief shows the chosen option in full, the reason given, and its action plan if one exists. The action plan is optional.

### 3.4 Demo accounts for testing

- Two demo accounts were set up with the same company, the same uploaded documents and the same five past market-entry briefs. The only difference is the option each account chose.
- One account leans toward speed, partnerships, cost and low risk. The other leans toward in-house control and scale.
- Running the same new question in both accounts lets the team check that each account's brief stresses that account's own priorities.

## 4. Bug fixes

### 4.1 Market research agent

**What was wrong**
- The agent researched its tasks one at a time, so market research was one of the slowest parts of a run.
- When some information was still missing at the end, it searched the web again. The missing pieces usually weren't online, so this extra round took time and found nothing new.
- When several findings came from the same web page, the page was saved once per finding. The evidence list filled up with duplicates.
- The agent was given example searches about unrelated topics. These sometimes crept into its real searches.

**What changed**
- Tasks now run several at a time, and pages that were already read are reused instead of being downloaded again.
- The agent only searches again for tasks it could not finish. It no longer repeats searches that won't help.
- Each web page is saved once, however many findings use it.
- The example searches are now generic, so no outside topic leaks into real searches.

### 4.2 Langfuse health check

**What was wrong**
- If Langfuse was turned on in the settings but was down, unreachable, or set up with the wrong keys, the app kept trying to reach it.
- This caused errors, slowdowns, and in some cases failed runs, even though monitoring isn't needed for the app to work.

**What changed**
- When the app starts, it checks once whether Langfuse is reachable and whether its keys are valid.
- If the check fails, the app writes one clear warning and carries on without monitoring.
- No further attempts are made until the app is restarted.

### 4.3 Brief run timer

**What was wrong**
- During a run, the app can stop and ask a person to review what was found before the brief is written.
- The run timer kept counting while it waited for that person. A run that took 10 minutes of work could show as taking hours, depending on how long the review took.

**What changed**
- The timer now pauses while the run is waiting for a review and continues once the review is done.
- The run page shows when a run is paused for review.

### 4.4 Brief names

**What was wrong**
- Names were built from a single form field, such as the market. Several analyses about the same country all got the same name, for example "Expansion into UAE", and could only be told apart by their brief number.
- The question the user actually asked was ignored whenever a market or competitors were filled in.

**What changed**
- The app now writes a short name that describes the decision being made, for example "Enter the UAE through a local partner".
- If that can't be done, the name is built from the form and includes what sets the analysis apart, for example "Expansion into UAE · SME clinics" or "Competitors: Careem, Uber · Pricing".
- Names are always unique. If a name is already used, the month is added, then a number if needed, for example "Expansion into UAE · Dec 2026 (2)".
- Running the same analysis again keeps its original name, with the month added.
- Naming happens in the background, so drafting a plan isn't slowed down. The name appears a few seconds later.

## 5. Challenges and solutions

| Challenge | Solution |
|---|---|
| The personalization branch also held other work that was not ready to ship. | Carried over only the personalization feature, and added the options rule it needs to the main version. |
| The main branch and the newer unified version had no shared history, so they could not be merged in the usual way. | Updated the main branch with one extra commit that makes it match the unified version, keeping its history intact. |
| Asking the AI model for a brief name took up to 20 seconds, which would have slowed down drafting a plan. | The plan is shown at once with a name built from the form. The AI's name replaces it in the background before the run starts. |
| Uploaded documents sometimes failed to be indexed at random, and a run could quietly lose its internal evidence. | Found that two parts of the app opening the document search store at the same moment would clash. The whole app now shares one connection to it. |

## 6. Tests

The automated tests below were run on 2026-12-07 against the final version and passed.

| Area | Tests passed |
|---|---|
| Personalized decisions: reading reasons, scoring, ageing of old decisions | 20 |
| Options, action plans and recorded decisions | 13 |
| Brief names: building, uniqueness, background naming | 9 |
| Market research agent | 23 |
| Langfuse health check and tracking | 18 |
| Review pause and run timer | 3 |
| Document search store under parallel use | 2 |
| **Backend total** | **88** |

The frontend also passes a full type check with no errors.

## 7. Next steps

- Gather feedback from users testing the two demo accounts, and adjust which priorities the analysis stresses.
- Decide whether personalization should learn from each user separately or from the whole workspace.
- Load the updated options prompt into Langfuse's prompt management.
