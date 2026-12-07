# Bug Fixes Report

This report covers five areas that were fixed or improved. Each section says what was wrong, what changed, and what users will notice.

---

## 1. Market research agent

**What was wrong**
- The agent researched its tasks one at a time, so market research was one of the slowest parts of a run.
- When some information was still missing at the end, it searched the web again. The missing pieces usually weren't online, so this extra round took time and found nothing new.
- When several findings came from the same web page, the page was saved once per finding. The evidence list filled up with duplicates.
- The agent was given example searches about unrelated topics. These sometimes crept into its real searches.
- It used an extra AI step to decide which web pages were useful, which added cost and time.

**What changed**
- Tasks now run several at a time, and pages that were already read are reused instead of being downloaded again.
- The agent only searches again for tasks it could not finish. It no longer repeats searches that won't help.
- Each web page is saved once, however many findings use it.
- The example searches are now generic, so no outside topic leaks into real searches.
- The extra page-checking step was removed.

**What you'll notice:** market research finishes faster, uses fewer searches, and shows a cleaner evidence list.

---

## 2. Langfuse health check

Langfuse is the tool we use to monitor the AI calls the app makes.

**What was wrong**
- If Langfuse was turned on in the settings but was down, unreachable, or set up with the wrong keys, the app kept trying to reach it.
- This caused errors, slowdowns, and in some cases failed runs, even though monitoring isn't needed for the app to work.

**What changed**
- When the app starts, it checks once whether Langfuse is reachable and whether its keys are valid.
- If the check fails, the app writes one clear warning and carries on without monitoring.
- No further attempts are made until the app is restarted.

**What you'll notice:** the app works normally whether Langfuse is running or not.

---

## 3. Brief run timer

**What was wrong**
- During a run, the app can stop and ask a person to review what was found before the brief is written.
- The run timer kept counting while it waited for that person. A run that took 10 minutes of work could show as taking hours, depending on how long the review took.

**What changed**
- The timer now pauses while the run is waiting for a review and continues once the review is done.
- The run page shows when a run is paused for review.

**What you'll notice:** run times now show how long the work took, not how long the reviewer took to respond.

---

## 4. Personalized decisions

When a user records a decision on a brief, the app remembers which option they chose and why. Later analyses use this to stress what the user tends to care about, such as speed, cost, or control. The analysis still never tells the user which option to pick.

**What was wrong**
- The app only learned from the option's description. It never asked the user why they chose it, so the most useful signal was missing.
- Negative statements were read the wrong way. "It's not urgent" was counted as caring about speed.
- Some common wordings were missed, such as "low-cost" or "faster".
- Old decisions counted as much as recent ones, so a choice from a year ago weighed as much as one from last week.
- A single loosely related past decision was enough to change a new analysis.
- If something went wrong while reading past decisions, it could interrupt the whole run.

**What changed**
- The Decisions card now has a box that asks why an option was chosen, with quick-pick reasons to save typing. The stated reason counts more than the option's description.
- Negative statements are now recognised and ignored ("not urgent", "never about cost").
- Common word forms and hyphenated words are now understood.
- Older decisions slowly count for less: a decision's weight halves about every six months.
- At least two similar past decisions are needed before the app personalizes an analysis.
- If a brief already focused on a topic, choosing the matching option counts for less. This stops the app from simply repeating its own earlier emphasis back to the user.
- The analysis now stresses up to four of the user's priorities, and the brief names the past decisions it learned from.
- If reading past decisions fails, the run carries on without personalization.
- After a decision is recorded, the brief shows the chosen option in full, the reason given, and its action plan if one exists. The action plan is optional.

**What you'll notice:** personalization reflects what users actually say matters to them, adapts as their choices change, and no longer reacts to one-off or misread decisions.

---

## 5. Brief names

**What was wrong**
- Names were built from a single form field, such as the market. Several analyses about the same country all got the same name, for example "Expansion into UAE", and could only be told apart by their brief number.
- The question the user actually asked was ignored whenever a market or competitors were filled in.

**What changed**
- The app now writes a short name that describes the decision being made, for example "Enter the UAE through a local partner".
- If that can't be done, the name is built from the form and includes what sets the analysis apart, for example "Expansion into UAE · SME clinics" or "Competitors: Careem, Uber · Pricing".
- Names are always unique. If a name is already used, the month is added, then a number if needed, for example "Expansion into UAE · Dec 2026 (2)".
- Running the same analysis again keeps its original name, with the month added.
- Naming happens in the background, so drafting a plan isn't slowed down. The name appears a few seconds later.

**What you'll notice:** the Reports page is easier to scan, and every brief can be told apart by its name.
